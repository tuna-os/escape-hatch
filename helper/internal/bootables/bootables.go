// Package bootables reads one listing of the Bootables catalog
// (tuna-os/bootables), so that a link from a Bootables page can open Escape
// Hatch on that listing (tuna-os/escape-hatch#226).
//
// A link names a listing, OWNER/ID, never an image or a signer. The helper
// downloads the catalog from a fixed address and accepts it only with a
// Sigstore bundle that the publish workflow of tuna-os/bootables made on
// main. The catalog then names the image, the digest that Bootables checked,
// and the signer that the helper must find on that image. The helper checks
// the image signature itself afterwards (internal/imagesig), so the catalog
// decides only which signer to expect.
package bootables

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"regexp"
	"slices"
	"strings"
	"time"
	"unicode"
	"unicode/utf8"

	"github.com/sigstore/sigstore-go/pkg/bundle"
	"github.com/sigstore/sigstore-go/pkg/fulcio/certificate"
	"github.com/sigstore/sigstore-go/pkg/root"
	"github.com/sigstore/sigstore-go/pkg/verify"

	"github.com/tuna-os/media-writer/helper/internal/imagesig"
)

// The catalog and its bundle. The addresses are fixed here: a link never
// names them. GitHub Pages serves them; bootables.org is behind a proxy
// that refuses some clients that are not browsers.
const (
	CatalogURL = "https://tuna-os.github.io/bootables/v1/catalog.json"
	BundleURL  = CatalogURL + ".sigstore.json"
)

// The run that must have signed the catalog: publish.yml of
// tuna-os/bootables on main.
const (
	Repository = "https://github.com/tuna-os/bootables"
	Ref        = "refs/heads/main"
	Identity   = Repository + "/.github/workflows/publish.yml@" + Ref
)

// SchemaVersion is the catalog version this helper reads.
const SchemaVersion = 1

const (
	maxCatalogBytes = 16 << 20
	maxBundleBytes  = 1 << 20
	maxNameRunes    = 60
)

// A listing is images/OWNER/ID/image.yml in tuna-os/bootables. OWNER is a
// GitHub owner name. ID is the pattern of `id` in schema/image.schema.json.
var (
	ownerRE  = regexp.MustCompile(`^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})$`)
	idRE     = regexp.MustCompile(`^[a-z0-9][a-z0-9-]{1,62}$`)
	digestRE = regexp.MustCompile(`^sha256:[0-9a-f]{64}$`)
)

// Listing names one catalog entry.
type Listing struct{ Owner, ID string }

func (l Listing) String() string {
	if l.Owner == "" { // a system that is not a bootc image (systems.go)
		return l.ID
	}
	return l.Owner + "/" + l.ID
}

// ParseListing reads OWNER/ID. Anything else is refused: there is no
// prefix, no URL and no other separator.
func ParseListing(s string) (Listing, error) {
	owner, id, ok := strings.Cut(s, "/")
	if !ok || !ownerRE.MatchString(owner) || strings.Contains(owner, "--") || !idRE.MatchString(id) {
		return Listing{}, fmt.Errorf("%q is not a Bootables listing such as owner/name", s)
	}
	return Listing{Owner: owner, ID: id}, nil
}

// Entry is a listing that the catalog offers for Escape Hatch.
type Entry struct {
	Listing Listing
	// Name and Variant are the listing's display name, with control
	// characters removed and cut to a short length.
	Name, Variant string
	// Desktop is an id such as "kde", "none" for a server or base image, and
	// "" when the listing does not say.
	Desktop string
	// Image is HOST/OWNER/NAME:TAG, the tag that the installed system
	// follows for its updates.
	Image string
	// Digest is the manifest that Bootables checked, which the helper
	// builds.
	Digest string
	// Signer must have signed the image. The helper checks that again.
	Signer imagesig.Signer
}

// DisplayName is "Name" or "Name Variant".
func (e *Entry) DisplayName() string {
	if e.Variant == "" {
		return e.Name
	}
	return e.Name + " " + e.Variant
}

// Reasons a listing is refused.
const (
	ReasonUnknown     = "unknown"      // no such listing
	ReasonHidden      = "hidden"       // Bootables hides it: its check has failed for a long time
	ReasonCheckFailed = "check-failed" // its latest check did not pass
	ReasonNoAMD64     = "no-amd64"     // it has no amd64 image
	ReasonNoARM64     = "no-arm64"     // it has no arm64 image
	ReasonNotOffered  = "not-offered"  // the catalog names no signer or image that the helper takes
)

// RefusedError is a listing that the helper does not open.
type RefusedError struct {
	Listing Listing
	Reason  string
	Err     error
}

func (e *RefusedError) Error() string {
	if e.Err != nil {
		return fmt.Sprintf("bootables listing %s: %s: %v", e.Listing, e.Reason, e.Err)
	}
	return fmt.Sprintf("bootables listing %s: %s", e.Listing, e.Reason)
}

func (e *RefusedError) Unwrap() error { return e.Err }

// FetchError is a catalog or bundle that could not be downloaded.
type FetchError struct{ Err error }

func (e *FetchError) Error() string { return e.Err.Error() }
func (e *FetchError) Unwrap() error { return e.Err }

// CatalogError is a catalog that does not verify, or that the helper cannot
// read after it verified.
type CatalogError struct{ Err error }

func (e *CatalogError) Error() string { return "bootables catalog: " + e.Err.Error() }
func (e *CatalogError) Unwrap() error { return e.Err }

// SetupError is a fault in the helper's own verifier, not in the catalog.
type SetupError struct{ Err error }

func (e *SetupError) Error() string { return e.Err.Error() }
func (e *SetupError) Unwrap() error { return e.Err }

// Fetcher downloads the catalog and its bundle.
type Fetcher struct {
	// CatalogURL and BundleURL default to the constants of this package.
	// Only tests change them.
	CatalogURL, BundleURL string
	UserAgent             string
	// HTTP defaults to a client with a time limit that follows redirects to
	// https addresses only.
	HTTP *http.Client
}

// Fetch returns the catalog and its bundle, unverified.
func (f Fetcher) Fetch(ctx context.Context) (catalog, bundleJSON []byte, err error) {
	catalogURL, bundleURL := f.CatalogURL, f.BundleURL
	if catalogURL == "" {
		catalogURL = CatalogURL
	}
	if bundleURL == "" {
		bundleURL = BundleURL
	}
	hc := f.HTTP
	if hc == nil {
		hc = &http.Client{Timeout: 2 * time.Minute, CheckRedirect: httpsOnly}
	}
	if catalog, err = f.get(ctx, hc, catalogURL, maxCatalogBytes); err != nil {
		return nil, nil, err
	}
	if bundleJSON, err = f.get(ctx, hc, bundleURL, maxBundleBytes); err != nil {
		return nil, nil, err
	}
	return catalog, bundleJSON, nil
}

func httpsOnly(req *http.Request, via []*http.Request) error {
	if len(via) >= 5 {
		return errors.New("too many redirects")
	}
	if req.URL.Scheme != "https" {
		return fmt.Errorf("redirect to %s is not https", req.URL.Redacted())
	}
	return nil
}

func (f Fetcher) get(ctx context.Context, hc *http.Client, url string, limit int64) ([]byte, error) {
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, url, nil)
	if err != nil {
		return nil, &FetchError{err}
	}
	if f.UserAgent != "" {
		req.Header.Set("User-Agent", f.UserAgent)
	}
	resp, err := hc.Do(req)
	if err != nil {
		return nil, &FetchError{err}
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return nil, &FetchError{fmt.Errorf("%s: HTTP %d", url, resp.StatusCode)}
	}
	b, err := io.ReadAll(io.LimitReader(resp.Body, limit+1))
	if err != nil {
		return nil, &FetchError{fmt.Errorf("%s: %w", url, err)}
	}
	if int64(len(b)) > limit {
		return nil, &CatalogError{fmt.Errorf("%s is larger than %d bytes", url, limit)}
	}
	return b, nil
}

// Verify checks that bundleJSON signs catalog, and that a run of
// publish.yml of tuna-os/bootables on main made it. It needs a transparency
// log entry unless opts says otherwise (tests).
func Verify(catalog, bundleJSON []byte, trusted root.TrustedMaterial, opts []verify.VerifierOption) error {
	if trusted == nil {
		return &SetupError{errors.New("the catalog check needs a Sigstore trust root")}
	}
	if opts == nil {
		opts = []verify.VerifierOption{verify.WithTransparencyLog(1), verify.WithObserverTimestamps(1)}
	}
	v, err := verify.NewVerifier(trusted, opts...)
	if err != nil {
		return &SetupError{fmt.Errorf("catalog verifier: %w", err)}
	}
	var b bundle.Bundle
	if err := b.UnmarshalJSON(bundleJSON); err != nil {
		return &CatalogError{fmt.Errorf("signature bundle: %w", err)}
	}
	id := verify.CertificateIdentity{
		SubjectAlternativeName: verify.SubjectAlternativeNameMatcher{SubjectAlternativeName: Identity},
		Issuer:                 verify.IssuerMatcher{Issuer: imagesig.Issuer},
		Extensions:             certificate.Extensions{SourceRepositoryURI: Repository, SourceRepositoryRef: Ref},
	}
	if _, err := v.Verify(&b, verify.NewPolicy(verify.WithArtifact(bytes.NewReader(catalog)), verify.WithCertificateIdentity(id))); err != nil {
		return &CatalogError{fmt.Errorf("signature: %w", err)}
	}
	return nil
}

// rawCatalog is the part of catalog.json that the helper reads.
type rawCatalog struct {
	SchemaVersion int        `json:"schemaVersion"`
	Entries       []rawEntry `json:"entries"`
	// Families is the order that the site shows projects in.
	Families []struct {
		ID string `json:"id"`
	} `json:"families"`
}

type rawEntry struct {
	ID            string   `json:"id"`
	Owner         string   `json:"owner"`
	Name          string   `json:"name"`
	Variant       string   `json:"variant"`
	Image         string   `json:"image"`
	Tag           string   `json:"tag"`
	Architectures []string `json:"architectures"`
	Hidden        bool     `json:"hidden"`
	// What a list shows (listings.go).
	Summary      string `json:"summary"`
	VariantNote  string `json:"variantNote"`
	Desktop      string `json:"desktop"`
	DesktopName  string `json:"desktopName"`
	Base         string `json:"base"`
	Experimental bool   `json:"experimental"`
	Recommended  bool   `json:"recommended"`
	Logo         string `json:"logo"`
	LogoDark     string `json:"logoDark"`
	Color        string `json:"color"`
	Family       struct {
		ID      string `json:"id"`
		Name    string `json:"name"`
		Summary string `json:"summary"`
	} `json:"family"`
	Check *struct {
		OK bool `json:"ok"`
	} `json:"check"`
	EscapeHatch *struct {
		ImageRef string     `json:"imageRef"`
		Signer   *rawSigner `json:"signer"`
	} `json:"escapeHatch"`
}

// rawSigner is escapeHatch.signer. Its `args` are not read: the helper
// makes its own signer from these fields, with its own parsers.
type rawSigner struct {
	Keyless   string `json:"keyless"`
	Key       string `json:"key"`
	KeySHA256 string `json:"keySha256"`
}

// Find returns the listing from a catalog that Verify accepted. The listing
// must have a build for arch, "amd64" or "arm64".
func Find(catalog []byte, l Listing, arch string) (*Entry, error) {
	c, err := parseCatalog(catalog)
	if err != nil {
		return nil, err
	}
	var match *rawEntry
	for i := range c.Entries {
		e := &c.Entries[i]
		if e.Owner != l.Owner || e.ID != l.ID {
			continue
		}
		if match != nil {
			return nil, &RefusedError{l, ReasonUnknown, errors.New("the catalog lists it twice")}
		}
		match = e
	}
	if match == nil {
		return nil, &RefusedError{l, ReasonUnknown, nil}
	}
	return match.entry(l, arch)
}

func parseCatalog(catalog []byte) (*rawCatalog, error) {
	var c rawCatalog
	if err := json.Unmarshal(catalog, &c); err != nil {
		return nil, &CatalogError{err}
	}
	if c.SchemaVersion != SchemaVersion {
		return nil, &CatalogError{fmt.Errorf("schema version %d, not %d", c.SchemaVersion, SchemaVersion)}
	}
	return &c, nil
}

// entry checks that the catalog offers this listing for Escape Hatch, with a
// build for arch.
func (match *rawEntry) entry(l Listing, arch string) (*Entry, error) {
	refuse := func(reason string, err error) (*Entry, error) { return nil, &RefusedError{l, reason, err} }
	switch {
	case match.Hidden:
		return refuse(ReasonHidden, nil)
	case match.Check == nil || !match.Check.OK:
		return refuse(ReasonCheckFailed, nil)
	case !slices.Contains(match.Architectures, arch):
		return refuse("no-"+arch, nil)
	case match.EscapeHatch == nil || match.EscapeHatch.Signer == nil:
		return refuse(ReasonNotOffered, errors.New("the catalog names no signer"))
	}
	signer, err := parseSigner(match.EscapeHatch.Signer)
	if err != nil {
		return refuse(ReasonNotOffered, err)
	}
	image := match.Image + ":" + match.Tag
	if _, _, _, err := imagesig.ParseRef(image); err != nil {
		return refuse(ReasonNotOffered, err)
	}
	digest, ok := strings.CutPrefix(match.EscapeHatch.ImageRef, match.Image+"@")
	if !ok || !digestRE.MatchString(digest) {
		return refuse(ReasonNotOffered, fmt.Errorf("image reference %q is not %s@sha256:<digest>", match.EscapeHatch.ImageRef, match.Image))
	}
	name := cleanText(match.Name)
	if name == "" {
		name = l.ID
	}
	return &Entry{Listing: l, Name: name, Variant: cleanText(match.Variant), Desktop: cleanText(match.Desktop), Image: image, Digest: digest, Signer: signer}, nil
}

// parseSigner reads exactly one of keyless, or key with keySha256.
func parseSigner(s *rawSigner) (imagesig.Signer, error) {
	switch {
	case s.Keyless != "" && (s.Key != "" || s.KeySHA256 != ""):
		return imagesig.Signer{}, errors.New("the signer is both keyless and a key")
	case s.Keyless != "":
		// The catalog writes OWNER/REPO[@BRANCH] only; ParseSigner also
		// takes a github.com prefix, which the catalog never writes.
		if strings.Contains(s.Keyless, ":") || strings.HasPrefix(s.Keyless, "github.com/") {
			return imagesig.Signer{}, fmt.Errorf("keyless signer %q is not owner/repository[@branch]", s.Keyless)
		}
		return imagesig.ParseSigner(s.Keyless)
	case s.Key != "" && s.KeySHA256 != "":
		return imagesig.ParseKeySigner(s.Key, s.KeySHA256)
	}
	return imagesig.Signer{}, errors.New("the signer names neither a keyless signer nor a key with its SHA-256")
}

// cleanText drops control and format characters (bidirectional overrides
// among them) and cuts the text short, so that a name from the catalog is
// shown as plain text.
func cleanText(s string) string { return clean(s, maxNameRunes) }

// cleanLine is cleanText for a sentence.
func cleanLine(s string) string { return clean(s, maxTextRunes) }

func clean(s string, limit int) string {
	if !utf8.ValidString(s) {
		s = strings.ToValidUTF8(s, "")
	}
	var b strings.Builder
	n := 0
	for _, r := range s {
		if unicode.IsControl(r) || unicode.Is(unicode.Cf, r) {
			continue
		}
		if n == limit {
			break
		}
		b.WriteRune(r)
		n++
	}
	return strings.TrimSpace(b.String())
}
