package main

import (
	"bytes"
	_ "embed"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"sync"
	"unicode"
)

// app-catalog.json is the shared app catalog, a copy of
// bootc-migrate/catalog/apps.json that catalog_sync.py keeps in step (SPEC
// §4.3). It is the one place that maps a Windows program to its Flathub
// counterpart. The engine embeds it to offer those apps on the install form;
// the deployer and payload/migration/wootc-detect-apps read the same file.
// `windowsDisplayName` entries are lowercase words or phrases that an
// Uninstall-key DisplayName holds as whole words; the longest match wins.
//
//go:embed data/app-catalog.json
var appCatalogJSON []byte

// appsHandoffRemote is the Flatpak remote the deployer installs from.
const (
	appsHandoffRemote    = "flathub"
	appsHandoffRemoteURL = "https://dl.flathub.org/repo/flathub.flatpakrepo"
	// maxFlatpakSelection bounds a plan's app list. The catalog holds far
	// fewer apps; the bound only stops an oversized plan before any lookup.
	maxFlatpakSelection = 64
	// edgeAppID is the catalog entry for Microsoft Edge. The catalog maps it
	// to Chrome for the Mac, the package report and wootc-detect-apps, but
	// each Windows 11 PC lists Edge, so the installer never offers it.
	edgeAppID = "edge"
)

// appCatalog is the part of the shared app catalog that the engine reads.
// The fields of the other readers are named so that the parser still refuses
// a key it does not know.
type appCatalog struct {
	Version       int               `json:"version"`
	ListedAnswers []appCatalogEntry `json:"listedAnswers"`
	Applications  []appCatalogEntry `json:"applications"`
}

// appCatalogEntry is one application (with a Flatpak) or one listed answer
// (web version or no equivalent, without a Flatpak).
type appCatalogEntry struct {
	ID    string `json:"id"`
	Name  string `json:"name"`
	Note  string `json:"note"`
	Match struct {
		WindowsDisplayName []string `json:"windowsDisplayName"`
		RPM                []string `json:"rpm"`
		Deb                []string `json:"deb"`
		Pacman             []string `json:"pacman"`
		APK                []string `json:"apk"`
		MacOSBundleID      []string `json:"macosBundleId"`
	} `json:"match"`
	// Applications only.
	Relation    string `json:"relation"`
	Flatpak     string `json:"flatpak"`
	Portability string `json:"portability"`
	// Listed answers only.
	Kind string `json:"kind"`
	URL  string `json:"url"`
}

// DetectedApp is one Windows program the engine found in the Uninstall
// registry keys that has a Flatpak in app-catalog.json. Name is the Linux
// app that gets installed; DisplayName is the Windows program it replaces.
type DetectedApp struct {
	Flatpak     string `json:"flatpak"`
	Name        string `json:"name"`
	DisplayName string `json:"displayName"`
}

// AppsHandoff is <storage root>\wootc\install\apps.json: the Flatpaks the
// person kept checked, for the deployer to install into the target.
type AppsHandoff struct {
	SchemaVersion int      `json:"schemaVersion"`
	Remote        string   `json:"remote"`
	RemoteURL     string   `json:"remoteUrl"`
	Flatpaks      []string `json:"flatpaks"`
}

var flatpakIDPattern = regexp.MustCompile(`^[A-Za-z][A-Za-z0-9_-]*(\.[A-Za-z0-9_-]+){2,}$`)

// parseAppCatalog refuses a catalog the detection could misread: an unknown
// key or version, an empty or duplicate ID, a Flatpak ID that is not one, a
// missing name, or an alias that can never match a lowercased DisplayName.
// An application may have no Windows alias (Chromium has none).
func parseAppCatalog(data []byte) (appCatalog, error) {
	var catalog appCatalog
	decoder := json.NewDecoder(bytes.NewReader(data))
	decoder.DisallowUnknownFields()
	if err := decoder.Decode(&catalog); err != nil {
		return appCatalog{}, fmt.Errorf("app-catalog.json: %w", err)
	}
	if decoder.More() {
		return appCatalog{}, fmt.Errorf("app-catalog.json: data after the catalog")
	}
	if catalog.Version != 1 || len(catalog.Applications) == 0 {
		return appCatalog{}, fmt.Errorf("app-catalog.json: unsupported version or no applications")
	}
	ids := map[string]bool{}
	check := func(entry appCatalogEntry, listed bool) error {
		if entry.ID == "" || ids[entry.ID] || strings.TrimSpace(entry.Name) == "" || strings.ContainsFunc(entry.Name, unicode.IsControl) {
			return fmt.Errorf("app-catalog.json: invalid entry %q", entry.ID)
		}
		if listed == (entry.Flatpak != "") || (!listed && !flatpakIDPattern.MatchString(entry.Flatpak)) {
			return fmt.Errorf("app-catalog.json: invalid entry %q", entry.ID)
		}
		ids[entry.ID] = true
		for _, alias := range entry.Match.WindowsDisplayName {
			if strings.TrimSpace(alias) == "" || alias != strings.ToLower(alias) {
				return fmt.Errorf("app-catalog.json: invalid windowsDisplayName %q for %q", alias, entry.ID)
			}
		}
		return nil
	}
	for _, entry := range catalog.Applications {
		if err := check(entry, false); err != nil {
			return appCatalog{}, err
		}
	}
	for _, entry := range catalog.ListedAnswers {
		if err := check(entry, true); err != nil {
			return appCatalog{}, err
		}
	}
	return catalog, nil
}

// embeddedAppCatalog is the parsed embedded catalog. A broken catalog is a
// build defect; detection then reports no apps and plans name none.
var embeddedAppCatalog = sync.OnceValues(func() (appCatalog, error) { return parseAppCatalog(appCatalogJSON) })

// detectAppsFromDisplayNames maps Uninstall-key DisplayNames to Flatpaks,
// once per Flatpak, in the order the names were read. The longest alias that
// a name holds as a whole word decides, across the applications and the
// listed answers; the first entry wins a tie. A listed answer has no Flatpak,
// and Edge is never offered, so a name that they win yields no app.
func detectAppsFromDisplayNames(catalog appCatalog, displayNames []string) []DetectedApp {
	detected := []DetectedApp{}
	seen := map[string]bool{}
	for _, displayName := range displayNames {
		displayName = strings.TrimSpace(displayName)
		lower := strings.ToLower(displayName)
		if lower == "" {
			continue
		}
		var best *appCatalogEntry
		bestLength := 0
		for _, entries := range [][]appCatalogEntry{catalog.Applications, catalog.ListedAnswers} {
			for index := range entries {
				for _, alias := range entries[index].Match.WindowsDisplayName {
					if len(alias) > bestLength && containsWord(lower, alias) {
						best, bestLength = &entries[index], len(alias)
					}
				}
			}
		}
		if best == nil || best.Flatpak == "" || best.ID == edgeAppID || seen[best.Flatpak] {
			continue
		}
		seen[best.Flatpak] = true
		detected = append(detected, DetectedApp{Flatpak: best.Flatpak, Name: best.Name, DisplayName: displayName})
	}
	return detected
}

// containsWord reports whether word is in s with no ASCII letter or digit
// directly before or after it, so "teams" is not in "teamspeak".
func containsWord(s, word string) bool {
	for start := 0; start+len(word) <= len(s); start++ {
		at := strings.Index(s[start:], word)
		if at < 0 {
			return false
		}
		start += at
		end := start + len(word)
		if (start == 0 || !isASCIIAlnum(s[start-1])) && (end == len(s) || !isASCIIAlnum(s[end])) {
			return true
		}
	}
	return false
}

func isASCIIAlnum(b byte) bool {
	return (b >= 'a' && b <= 'z') || (b >= 'A' && b <= 'Z') || (b >= '0' && b <= '9')
}

// detectInstalledApps reads this computer's Uninstall keys and maps them.
func detectInstalledApps() []DetectedApp {
	catalog, err := embeddedAppCatalog()
	if err != nil {
		fmt.Fprintf(os.Stderr, "[wootc] app detection skipped: %v\n", err)
		return []DetectedApp{}
	}
	return detectAppsFromDisplayNames(catalog, uninstallDisplayNames())
}

// GetDetectedApps is detectInstalledApps for the Wails launchpad's Apps box.
func (a *App) GetDetectedApps() []DetectedApp {
	return detectInstalledApps()
}

// validateFlatpakSelectionShape refuses a list no detection could produce:
// too long, a value that is not a Flatpak ID, or an ID named twice.
func validateFlatpakSelectionShape(selected []string) error {
	if len(selected) > maxFlatpakSelection {
		return fmt.Errorf("the app list names %d apps; at most %d are allowed", len(selected), maxFlatpakSelection)
	}
	seen := map[string]bool{}
	for _, id := range selected {
		if !flatpakIDPattern.MatchString(id) {
			return fmt.Errorf("the app list names something that is not a Flatpak ID")
		}
		if seen[id] {
			return fmt.Errorf("the app list names %s more than once", id)
		}
		seen[id] = true
	}
	return nil
}

// validateFlatpakSelection accepts only Flatpaks the engine detected on this
// computer, each once. An empty selection is valid: the person unchecked
// every app, or none was detected.
func validateFlatpakSelection(selected []string, detected []DetectedApp) error {
	if err := validateFlatpakSelectionShape(selected); err != nil {
		return err
	}
	offered := map[string]bool{}
	for _, app := range detected {
		offered[app.Flatpak] = true
	}
	for _, id := range selected {
		if !offered[id] {
			return fmt.Errorf("the app %s was not detected on this computer, so it cannot be installed", id)
		}
	}
	return nil
}

// writeAppsHandoff writes <root>\install\apps.json. It is written on every
// install, with an empty list when the person kept no app, so the deployer
// can tell "none chosen" from "an installer that predates this file".
func writeAppsHandoff(root string, flatpaks []string) error {
	handoff := AppsHandoff{SchemaVersion: 1, Remote: appsHandoffRemote, RemoteURL: appsHandoffRemoteURL, Flatpaks: append([]string{}, flatpaks...)}
	dir := filepath.Join(root, "install")
	if err := os.MkdirAll(dir, 0o755); err != nil {
		return fmt.Errorf("mkdir %s: %w", dir, err)
	}
	return marshalJSONToFile(filepath.Join(dir, "apps.json"), handoff)
}
