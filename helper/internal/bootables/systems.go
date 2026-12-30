package bootables

import (
	"encoding/json"
	"errors"
	"fmt"
	"net/url"
	"regexp"
	"slices"
	"strings"
)

// Systems of the Bootables catalog that are not bootc images: `systems` in
// catalog.json, such as Ubuntu Core Desktop or Vanilla OS. There is no image
// to build an installer from and no image signature. The catalog names the
// project's own USB installer and the project's checksum of it.

const (
	maxInstallerParts = 6
	maxTextRunes      = 200
)

var (
	sha256RE   = regexp.MustCompile(`^[0-9a-f]{64}$`)
	fileNameRE = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9._+-]{0,199}$`)
)

// System is one of those systems, with an installer.
type System struct {
	ID, Name, Summary, Desktop, Base string
	// Experimental: the project itself calls it a preview.
	Experimental bool
	// Note is what to know before starting from the stick; may be "".
	Note string
	// From is where the installer comes from, as a person would write it:
	// "downloads.shani.dev" or "github.com/canonical/ubuntu-core-desktop".
	From string
	// File is the installer's file name.
	File string
	// URLs are the parts of the file, in order. All are https.
	URLs []string
	// Bytes is about how large the file is; 0 = the catalog does not say.
	Bytes int64
	// SHA256 is the checksum of the whole file, when the signed catalog
	// names one version of it. Otherwise it is "", and the project's own
	// checksum file at SHA256URL says it.
	SHA256, SHA256URL string
	// Logo and LogoDark (for dark backgrounds) are the project's own, or "".
	Logo, LogoDark string
}

// ParseSystemID reads the id of a system. There is no owner, prefix or URL.
func ParseSystemID(s string) (string, error) {
	if !idRE.MatchString(s) {
		return "", fmt.Errorf("%q is not the id of a system such as vanilla-os", s)
	}
	return s, nil
}

type rawSystem struct {
	ID            string   `json:"id"`
	Name          string   `json:"name"`
	Summary       string   `json:"summary"`
	Desktop       string   `json:"desktop"`
	Base          string   `json:"base"`
	Architectures []string `json:"architectures"`
	Experimental  bool     `json:"experimental"`
	Logo          string   `json:"logo"`
	LogoDark      string   `json:"logoDark"`
	Installer     *struct {
		Name      string   `json:"name"`
		URLs      []string `json:"urls"`
		SHA256URL string   `json:"sha256Url"`
		SHA256    string   `json:"sha256"`
		Bytes     int64    `json:"bytes"`
		Note      string   `json:"note"`
	} `json:"installer"`
}

// Systems returns the systems with an installer that this helper takes, in
// the order of a catalog that Verify accepted. The others are left out.
func Systems(catalog []byte) ([]System, error) {
	raw, err := parseSystems(catalog)
	if err != nil {
		return nil, err
	}
	list := []System{}
	for _, r := range raw {
		if s, err := r.system(); err == nil {
			list = append(list, *s)
		}
	}
	return list, nil
}

// FindSystem returns one system from a catalog that Verify accepted.
func FindSystem(catalog []byte, id string) (*System, error) {
	raw, err := parseSystems(catalog)
	if err != nil {
		return nil, err
	}
	i := slices.IndexFunc(raw, func(r rawSystem) bool { return r.ID == id })
	if i < 0 {
		return nil, &RefusedError{Listing{ID: id}, ReasonUnknown, nil}
	}
	if slices.ContainsFunc(raw[i+1:], func(r rawSystem) bool { return r.ID == id }) {
		return nil, &RefusedError{Listing{ID: id}, ReasonUnknown, errors.New("the catalog lists it twice")}
	}
	s, err := raw[i].system()
	if err != nil {
		return nil, &RefusedError{Listing{ID: id}, ReasonNotOffered, err}
	}
	return s, nil
}

func parseSystems(catalog []byte) ([]rawSystem, error) {
	var c struct {
		SchemaVersion int         `json:"schemaVersion"`
		Systems       []rawSystem `json:"systems"`
	}
	if err := json.Unmarshal(catalog, &c); err != nil {
		return nil, &CatalogError{err}
	}
	if c.SchemaVersion != SchemaVersion {
		return nil, &CatalogError{fmt.Errorf("schema version %d, not %d", c.SchemaVersion, SchemaVersion)}
	}
	return c.Systems, nil
}

func (r rawSystem) system() (*System, error) {
	in := r.Installer
	switch {
	case !idRE.MatchString(r.ID):
		return nil, fmt.Errorf("bad id %q", r.ID)
	case in == nil:
		return nil, errors.New("the catalog names no installer")
	case !slices.Contains(r.Architectures, "amd64"):
		return nil, errors.New("no amd64 installer")
	case !fileNameRE.MatchString(in.Name):
		return nil, fmt.Errorf("bad installer name %q", in.Name)
	case len(in.URLs) == 0 || len(in.URLs) > maxInstallerParts:
		return nil, fmt.Errorf("%d installer parts", len(in.URLs))
	case in.SHA256 != "" && !sha256RE.MatchString(in.SHA256):
		return nil, fmt.Errorf("bad checksum %q", in.SHA256)
	}
	var from string
	for _, link := range append(slices.Clone(in.URLs), in.SHA256URL) {
		u, err := url.Parse(link)
		if err != nil || u.Scheme != "https" || u.Host == "" || u.User != nil {
			return nil, fmt.Errorf("%q is not an https address", link)
		}
		switch place := placeOf(u); {
		case from == "":
			from = place
		case place != from:
			return nil, fmt.Errorf("the installer comes from both %s and %s", from, place)
		}
	}
	name := cleanText(r.Name)
	if name == "" {
		name = r.ID
	}
	return &System{
		ID: r.ID, Name: name, Summary: cleanLine(r.Summary), Desktop: cleanText(r.Desktop), Base: cleanText(r.Base),
		Experimental: r.Experimental, Note: cleanLine(in.Note), From: from, File: in.Name, URLs: in.URLs,
		Bytes: max(in.Bytes, 0), SHA256: in.SHA256, SHA256URL: in.SHA256URL,
		Logo: safeLogo(r.Logo), LogoDark: safeLogo(r.LogoDark),
	}, nil
}

// placeOf names who serves an address. Everyone's files are on github.com,
// so there the repository says who.
func placeOf(u *url.URL) string {
	if parts := strings.Split(strings.Trim(u.Path, "/"), "/"); u.Host == "github.com" && len(parts) > 2 {
		return u.Host + "/" + parts[0] + "/" + parts[1]
	}
	return u.Host
}
