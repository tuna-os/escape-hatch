// Package catalog loads the three website catalog documents
// (catalog-snapshot.json, builder-config.json, guided-catalog.json) from
// iso.tunaos.org or the copies embedded at build time, and derives the
// protocol's `catalog` event the way app/public's guided picker does.
package catalog

import (
	"context"
	"embed"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"regexp"
	"sort"
	"strings"
	"time"
)

// Refresh the embedded fallback copies from ../iso-builder/app/public, then
// regenerate the BuildRequest parity fixtures from app.js against those exact
// copies (order matters: the fixtures must be computed from the documents
// embedded here).
//go:generate go run ./gen ../../../iso-builder/app/public embedded
//go:generate node ../buildreq/testdata/gen-fixtures.cjs

//go:embed embedded/catalog-snapshot.json embedded/builder-config.json embedded/guided-catalog.json
var embedded embed.FS

// DefaultBaseURL is where the website serves the catalog documents.
const DefaultBaseURL = "https://iso.tunaos.org"

// Files are the documents fetched from the base URL, in this order.
var Files = []string{"catalog-snapshot.json", "builder-config.json", "guided-catalog.json"}

// SupportedPlatforms are the platforms the pinned engine accepts
// (tacklebox purefs.ParsePlatform). Others are not offered.
var SupportedPlatforms = map[string]bool{"linux/amd64": true, "linux/amd64/v2": true, "linux/arm64": true}

// Snapshot is CatalogSnapshot v1 (only the fields the helper reads).
type Snapshot struct {
	SchemaVersion  int     `json:"schemaVersion"`
	Kind           string  `json:"kind"`
	SnapshotDigest string  `json:"snapshotDigest"`
	GeneratedAt    string  `json:"generatedAt"`
	Targets        []Entry `json:"targets"`
}

// Entry is one CatalogSnapshot target.
type Entry struct {
	TargetKey    string `json:"targetKey"`
	Availability struct {
		Available bool `json:"available"`
	} `json:"availability"`
	Facts struct {
		CompressedSize int64 `json:"compressedSize"`
	} `json:"facts"`
	Publication struct {
		Ref string `json:"ref"`
	} `json:"publication"`
	Target struct {
		Variant       string `json:"variant"`
		Flavor        string `json:"flavor"`
		Platform      string `json:"platform"`
		CPUBaseline   string `json:"cpuBaseline"`
		HardwareScope string `json:"hardwareScope"`
	} `json:"target"`
	ResolvedInputs map[string]any `json:"resolvedInputs"`
	Qualification  map[string]any `json:"qualification"`
	// Installer is the entry's pinned prepared installer image, when the
	// catalog carries one. It is raw JSON: InstallerForEntry validates it,
	// so a malformed pin reads as no pin instead of failing the catalog.
	Installer json.RawMessage `json:"installer,omitempty"`
	// Offer says whether the apps offer the target. Nil in an older snapshot.
	Offer *struct {
		App *Offer `json:"app"`
	} `json:"offer,omitempty"`
}

// Installer is a pinned prepared installer image for the entry's cell: the
// exact image CI qualified, by digest (iso-builder write-medium.js
// installerForEntry). The apps fetch it with `medium` instead of building
// an ISO for the target.
type Installer struct {
	Ref            string `json:"ref"`
	ManifestDigest string `json:"manifestDigest"`
	SHA256         string `json:"sha256"`
	SizeBytes      int64  `json:"sizeBytes"`
	ReceiptDigest  string `json:"receiptDigest"`
	CosignIdentity string `json:"cosignIdentity"`
}

var ociRefRE = regexp.MustCompile(`^[a-z0-9.-]+(?::[0-9]{1,5})?\/[a-z0-9]+(?:[._-][a-z0-9]+)*(?:\/[a-z0-9]+(?:[._-][a-z0-9]+)*)*(?::[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}|@sha256:[0-9a-f]{64})$`)

// InstallerForEntry validates the entry's installer pin the way iso-builder
// write-medium.js installerForEntry does. A missing or malformed pin
// returns nil: no installer medium for this cell, never a guessed
// reference.
func InstallerForEntry(e *Entry) *Installer {
	if e == nil || len(e.Installer) == 0 {
		return nil
	}
	var in Installer
	if err := json.Unmarshal(e.Installer, &in); err != nil {
		return nil
	}
	if !ociRefRE.MatchString(in.Ref) ||
		!digestRE.MatchString(in.ManifestDigest) ||
		!digestRE.MatchString(in.SHA256) ||
		in.SizeBytes <= 0 ||
		!digestRE.MatchString(in.ReceiptDigest) ||
		strings.TrimSpace(in.CosignIdentity) == "" {
		return nil
	}
	in.CosignIdentity = strings.TrimSpace(in.CosignIdentity)
	return &in
}

// BuilderConfig is builder configuration v2 (only the fields the helper reads).
type BuilderConfig struct {
	SchemaVersion int `json:"schema_version"`
	Desktops      []struct {
		ID              string   `json:"id"`
		DefaultFlatpaks []string `json:"default_flatpaks"`
	} `json:"desktops"`
	Output struct {
		FilenamePrefix string `json:"filename_prefix"`
		VolumeLabel    string `json:"volume_label"`
	} `json:"output"`
	DefaultSelection struct {
		Kind   string `json:"kind"`
		LeafID string `json:"leaf_id"`
	} `json:"default_selection"`
	Selection struct {
		Facets []struct {
			ID     string `json:"id"`
			Label  string `json:"label"`
			Values []struct {
				ID          string `json:"id"`
				Label       string `json:"label"`
				Description string `json:"description"`
			} `json:"values"`
		} `json:"facets"`
	} `json:"selection"`
}

// Leaf is one guided-catalog entry.
type Leaf struct {
	ID     string `json:"id"`
	Source struct {
		Kind      string `json:"kind"`
		TargetKey string `json:"targetKey"`
	} `json:"source"`
	Facets map[string][]string `json:"facets"`
}

// Guided is GuidedCatalog v1 (only the fields the helper reads).
type Guided struct {
	SchemaVersion  int    `json:"schemaVersion"`
	Kind           string `json:"kind"`
	SnapshotDigest string `json:"snapshotDigest"`
	Leaves         []Leaf `json:"leaves"`
	// WithheldLeaves are the targets that are never offered. They are apart
	// from Leaves so that an app from before this field, which offers every
	// leaf, does not offer them.
	WithheldLeaves []Leaf `json:"withheldLeaves"`
}

// Desktop, Base and Target are the protocol `catalog` event entries.
type Desktop struct {
	ID          string `json:"id"`
	Label       string `json:"label"`
	Description string `json:"description"`
}

type Base struct {
	ID    string `json:"id"`
	Label string `json:"label"`
}

type Target struct {
	ID               string `json:"id"`
	Base             string `json:"base"`
	Desktop          string `json:"desktop"`
	Platform         string `json:"platform"`
	Edition          string `json:"edition"`
	Hardware         string `json:"hardware"`
	Image            string `json:"image"`
	CompressedSize   int64  `json:"compressedSize"`
	BrowserQualified bool   `json:"browserQualified"`
	// Installer is the target's pinned prepared installer image, when the
	// catalog carries one. The apps fetch it with `medium` instead of
	// building an ISO for the target. Absent when there is no pin.
	Installer *Installer `json:"installer,omitempty"`
	// Tested is "passed" or "untested"; absent when the catalog does not say.
	// The apps label an untested target "Not tested".
	Tested string `json:"tested,omitempty"`
	// TestNote is the reason, as a sentence for the person.
	TestNote string `json:"testNote,omitempty"`
	// Variant names what sets the target apart from the standard image for a
	// 64-bit PC, e.g. "NVIDIA". Absent for that image.
	Variant string `json:"variant,omitempty"`
}

// Withheld is a target the apps never offer, so that a link to it can say why.
type Withheld struct {
	ID   string `json:"id"`
	Note string `json:"note"`
}

// Unoffered is an image of the snapshot that no target installs.
type Unoffered struct {
	Image    string `json:"image"`
	Platform string `json:"platform"`
}

// Event is the protocol `catalog` event.
type Event struct {
	Event          string `json:"event"`
	SnapshotDigest string `json:"snapshotDigest"`
	// GeneratedAt is when the images and test results were last read.
	GeneratedAt   string     `json:"generatedAt,omitempty"`
	DefaultTarget string     `json:"defaultTarget"`
	Desktops      []Desktop  `json:"desktops"`
	Bases         []Base     `json:"bases"`
	Targets       []Target   `json:"targets"`
	Withheld      []Withheld `json:"withheld,omitempty"`
	// Unoffered lists the images that `build --bootables` and `--image`
	// refuse as TunaOS images although no target installs them.
	Unoffered []Unoffered `json:"unoffered,omitempty"`
}

// Catalog is the parsed, cross-checked document set.
type Catalog struct {
	Snapshot Snapshot
	Config   BuilderConfig
	Guided   Guided
	// Embedded reports the documents came from the build-time copies.
	Embedded bool
	entries  map[string]*Entry
}

// Parse decodes and cross-checks the three documents.
func Parse(snapshot, config, guided []byte) (*Catalog, error) {
	c := &Catalog{}
	if err := json.Unmarshal(snapshot, &c.Snapshot); err != nil {
		return nil, fmt.Errorf("catalog-snapshot.json: %w", err)
	}
	if err := json.Unmarshal(config, &c.Config); err != nil {
		return nil, fmt.Errorf("builder-config.json: %w", err)
	}
	if err := json.Unmarshal(guided, &c.Guided); err != nil {
		return nil, fmt.Errorf("guided-catalog.json: %w", err)
	}
	if c.Snapshot.SchemaVersion != 1 || c.Snapshot.Kind != "catalog-snapshot" || !digestRE.MatchString(c.Snapshot.SnapshotDigest) {
		return nil, fmt.Errorf("catalog-snapshot.json: unsupported document")
	}
	if c.Config.SchemaVersion != 2 {
		return nil, fmt.Errorf("builder-config.json: unsupported schema_version %d", c.Config.SchemaVersion)
	}
	if c.Guided.SchemaVersion != 1 || c.Guided.Kind != "guided-image-catalog" {
		return nil, fmt.Errorf("guided-catalog.json: unsupported document")
	}
	if c.Guided.SnapshotDigest != c.Snapshot.SnapshotDigest {
		return nil, fmt.Errorf("guided-catalog.json does not bind catalog-snapshot.json (%s != %s)", c.Guided.SnapshotDigest, c.Snapshot.SnapshotDigest)
	}
	c.entries = make(map[string]*Entry, len(c.Snapshot.Targets))
	for i := range c.Snapshot.Targets {
		e := &c.Snapshot.Targets[i]
		if _, dup := c.entries[e.TargetKey]; dup {
			return nil, fmt.Errorf("catalog-snapshot.json: duplicate targetKey %s", e.TargetKey)
		}
		c.entries[e.TargetKey] = e
	}
	return c, nil
}

// Embedded returns the catalog compiled into the helper.
func EmbeddedCatalog() (*Catalog, error) {
	var docs [3][]byte
	for i, name := range Files {
		b, err := embedded.ReadFile("embedded/" + name)
		if err != nil {
			return nil, err
		}
		docs[i] = b
	}
	c, err := Parse(docs[0], docs[1], docs[2])
	if err != nil {
		return nil, fmt.Errorf("embedded catalog: %w", err)
	}
	c.Embedded = true
	return c, nil
}

// maxDocument bounds each fetched document.
const maxDocument = 64 << 20

// Fetch downloads the three documents from baseURL.
func Fetch(ctx context.Context, client *http.Client, baseURL string) (*Catalog, error) {
	baseURL = strings.TrimRight(baseURL, "/")
	var docs [3][]byte
	for i, name := range Files {
		req, err := http.NewRequestWithContext(ctx, http.MethodGet, baseURL+"/"+name, nil)
		if err != nil {
			return nil, err
		}
		resp, err := client.Do(req)
		if err != nil {
			return nil, err
		}
		b, err := io.ReadAll(io.LimitReader(resp.Body, maxDocument+1))
		resp.Body.Close()
		if err != nil {
			return nil, fmt.Errorf("%s: %w", name, err)
		}
		if resp.StatusCode != http.StatusOK {
			return nil, fmt.Errorf("%s: HTTP %d", name, resp.StatusCode)
		}
		if len(b) > maxDocument {
			return nil, fmt.Errorf("%s: larger than %d bytes", name, maxDocument)
		}
		docs[i] = b
	}
	return Parse(docs[0], docs[1], docs[2])
}

// Load fetches from baseURL and falls back to the embedded copy. warn
// receives the reason when the fallback is used.
func Load(ctx context.Context, baseURL string, warn func(format string, args ...any)) (*Catalog, error) {
	if baseURL == "" {
		baseURL = DefaultBaseURL
	}
	fctx, cancel := context.WithTimeout(ctx, 30*time.Second)
	defer cancel()
	c, err := Fetch(fctx, &http.Client{}, baseURL)
	if err == nil {
		return c, nil
	}
	if ctx.Err() != nil {
		return nil, ctx.Err()
	}
	c, eerr := EmbeddedCatalog()
	if eerr != nil {
		return nil, eerr
	}
	warn("Could not download the latest image list from %s (%v); using the list built into this app.", baseURL, err)
	return c, nil
}

// Entry returns the snapshot entry for a targetKey.
func (c *Catalog) Entry(key string) (*Entry, bool) {
	e, ok := c.entries[key]
	return e, ok
}

// DefaultFlatpaks is builder-config's default_flatpaks for desktop, filtered
// and de-duplicated like TboxFlatpakDefaults.suggestions with no inspection.
func (c *Catalog) DefaultFlatpaks(desktop string) []string {
	out := []string{}
	seen := map[string]bool{}
	for _, d := range c.Config.Desktops {
		if d.ID != desktop {
			continue
		}
		for _, id := range d.DefaultFlatpaks {
			if ValidFlatpakID(id) && !seen[id] {
				seen[id] = true
				out = append(out, id)
			}
		}
	}
	return out
}

var appIDRE = regexp.MustCompile(`^(?:[A-Za-z_][A-Za-z0-9_]*\.){2,}[A-Za-z_-][A-Za-z0-9_-]*$`)

// ValidFlatpakID mirrors builder-config.js validFlatpakId.
func ValidFlatpakID(id string) bool { return len(id) <= 255 && appIDRE.MatchString(id) }

func (c *Catalog) facet(id string) (order map[string]int, labels map[string]Desktop) {
	order, labels = map[string]int{}, map[string]Desktop{}
	for _, f := range c.Config.Selection.Facets {
		if f.ID != id {
			continue
		}
		for i, v := range f.Values {
			order[v.ID] = i
			labels[v.ID] = Desktop{ID: v.ID, Label: v.Label, Description: v.Description}
		}
	}
	return order, labels
}

// pinnedDesktops are the desktops the old ISO builder does not configure but
// a pinned installer image can carry, in picker order after the configured
// ones. A desktop builder-config.json configures uses its words instead.
var pinnedDesktops = []Desktop{
	{ID: "tuna", Label: "Tuna Desktop", Description: "The TunaOS desktop, laid out like GNOME."},
	{ID: "pantheon", Label: "Pantheon", Description: "The elementary OS desktop, with a dock and an app menu."},
}

// Model derives the protocol `catalog` event: selectable (available) target
// leaves whose desktop is a configured desktop facet value and whose platform
// the engine supports; desktops and bases in builder-config facet order. A
// pinnedDesktops leaf is selectable too when it has a pinned installer image:
// that image is fetched, not built, so it needs no builder configuration.
// The siblings the snapshot does not list follow, on bases after the
// configured ones. A target whose test failed is not among the targets but in
// Withheld; an untested one is marked.
func (c *Catalog) Model() Event {
	facets := map[string]map[string]int{}
	var desktopLabels, baseLabels map[string]Desktop
	for _, id := range []string{"desktop", "base", "edition", "hardware", "platform"} {
		order, labels := c.facet(id)
		facets[id] = order
		switch id {
		case "desktop":
			desktopLabels = labels
		case "base":
			baseLabels = labels
		}
	}
	pinnedOnly := map[string]bool{}
	for _, d := range pinnedDesktops {
		if _, ok := facets["desktop"][d.ID]; !ok {
			facets["desktop"][d.ID] = len(facets["desktop"])
			pinnedOnly[d.ID] = true
		}
	}
	siblingBases := []Base{}
	for _, s := range siblings {
		if _, ok := facets["base"][s.base.ID]; !ok {
			facets["base"][s.base.ID] = len(facets["base"])
			siblingBases = append(siblingBases, s.base)
		}
	}
	rank := func(facet, v string) int {
		if i, ok := facets[facet][v]; ok {
			return i
		}
		return len(facets[facet])
	}
	first := func(m map[string][]string, k string) string {
		if v := m[k]; len(v) > 0 {
			return v[0]
		}
		return ""
	}
	ev := Event{Event: "catalog", SnapshotDigest: c.Snapshot.SnapshotDigest, GeneratedAt: c.Snapshot.GeneratedAt, Desktops: []Desktop{}, Bases: []Base{}, Targets: []Target{}}
	for _, leaf := range append(append([]Leaf{}, c.Guided.Leaves...), c.Guided.WithheldLeaves...) {
		if leaf.Source.Kind != "target" || leaf.ID != leaf.Source.TargetKey {
			continue
		}
		e, ok := c.entries[leaf.Source.TargetKey]
		if !ok || !e.Availability.Available || !SupportedPlatforms[e.Target.Platform] {
			continue
		}
		desktop := first(leaf.Facets, "desktop")
		if _, ok := facets["desktop"][desktop]; !ok {
			continue // base images ("none") and unknown desktops
		}
		installer := InstallerForEntry(e)
		if pinnedOnly[desktop] {
			// Without a configured base the picker would show the desktop
			// with nothing to select under it.
			if _, ok := facets["base"][e.Target.Variant]; !ok || installer == nil {
				continue
			}
		}
		t := Target{
			ID:               leaf.ID,
			Base:             e.Target.Variant,
			Desktop:          desktop,
			Platform:         e.Target.Platform,
			Edition:          first(leaf.Facets, "edition"),
			Hardware:         first(leaf.Facets, "hardware"),
			Image:            e.Publication.Ref,
			CompressedSize:   e.Facts.CompressedSize,
			BrowserQualified: Qualification(e).Status == "qualified",
			Installer:        installer,
		}
		t.Variant = c.variant(t.Edition, t.Hardware, t.Platform)
		if offer, ok := offerOf(e); ok {
			if offer.State == withheld {
				ev.Withheld = append(ev.Withheld, Withheld{ID: t.ID, Note: offer.Note(t.Platform)})
				continue
			}
			t.Tested, t.TestNote = offer.judge(e, installer != nil)
		}
		ev.Targets = append(ev.Targets, t)
	}
	for _, s := range siblings {
		if _, listed := c.entries[s.target.ID]; !listed {
			ev.Targets = append(ev.Targets, s.target)
		}
	}
	sort.SliceStable(ev.Targets, func(i, j int) bool {
		a, b := ev.Targets[i], ev.Targets[j]
		for _, k := range [][3]string{{"desktop", a.Desktop, b.Desktop}, {"base", a.Base, b.Base}, {"edition", a.Edition, b.Edition}, {"hardware", a.Hardware, b.Hardware}, {"platform", a.Platform, b.Platform}} {
			if ra, rb := rank(k[0], k[1]), rank(k[0], k[2]); ra != rb {
				return ra < rb
			}
		}
		return a.ID < b.ID
	})
	named := map[Unoffered]bool{}
	for _, t := range ev.Targets {
		named[Unoffered{t.Image, t.Platform}] = true
	}
	for _, e := range c.Snapshot.Targets {
		u := Unoffered{e.Publication.Ref, e.Target.Platform}
		base := e.Target.Flavor == "base" || strings.HasPrefix(e.Target.Flavor, "base-")
		if u.Image != "" && SupportedPlatforms[u.Platform] && !base && !named[u] {
			named[u] = true
			ev.Unoffered = append(ev.Unoffered, u)
		}
	}
	seenD, seenB := map[string]bool{}, map[string]bool{}
	for _, t := range ev.Targets {
		seenD[t.Desktop], seenB[t.Base] = true, true
	}
	for _, f := range c.Config.Selection.Facets {
		for _, v := range f.Values {
			switch {
			case f.ID == "desktop" && seenD[v.ID]:
				ev.Desktops = append(ev.Desktops, desktopLabels[v.ID])
			case f.ID == "base" && seenB[v.ID]:
				ev.Bases = append(ev.Bases, Base{ID: v.ID, Label: baseLabels[v.ID].Label})
			}
		}
	}
	for _, d := range pinnedDesktops {
		if pinnedOnly[d.ID] && seenD[d.ID] {
			ev.Desktops = append(ev.Desktops, d)
		}
	}
	for _, b := range siblingBases {
		if seenB[b.ID] {
			ev.Bases = append(ev.Bases, b)
		}
	}
	// The configured default, else its desktop on another base, else the first
	// standard image: never an untested one while a tested one is there. A
	// sibling does not count.
	def := strings.SplitN(c.Config.DefaultSelection.LeafID, ":", 3)
	best := 0
	for _, t := range ev.Targets {
		score := 1
		if _, listed := c.entries[t.ID]; !listed {
			continue // a sibling is an extra, never what the app opens on
		}
		if t.Tested != untested {
			score += 16
		}
		if c.Config.DefaultSelection.Kind == "leaf" && t.ID == c.Config.DefaultSelection.LeafID {
			score += 8
		}
		if t.Variant == "" {
			score += 4
		}
		if len(def) == 3 && t.Desktop == def[1] {
			score += 2
		}
		if score > best {
			best, ev.DefaultTarget = score, t.ID
		}
	}
	return ev
}

// Lookup returns the selectable model target with id.
func (c *Catalog) Lookup(id string) (Target, bool) {
	for _, t := range c.Model().Targets {
		if t.ID == id {
			return t, true
		}
	}
	return Target{}, false
}

// WithheldNote returns why the apps never offer the target with id.
func (c *Catalog) WithheldNote(id string) (string, bool) {
	for _, w := range c.Model().Withheld {
		if w.ID == id {
			return w.Note, true
		}
	}
	return "", false
}
