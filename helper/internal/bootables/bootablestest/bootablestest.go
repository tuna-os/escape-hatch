// Package bootablestest builds Bootables catalogs, as tuna-os/bootables
// publishes them, and signs them with a local test CA. Only tests import it.
package bootablestest

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"github.com/tuna-os/media-writer/helper/internal/bootables"
	"github.com/tuna-os/media-writer/helper/internal/imagesig"
	"github.com/tuna-os/media-writer/helper/internal/imagesig/imagesigtest"
)

// PublishCert is a run of publish.yml of tuna-os/bootables on main: the
// only signer of the catalog that the helper accepts.
func PublishCert() imagesigtest.Cert {
	return imagesigtest.Cert{
		Identity:  bootables.Identity,
		Issuer:    imagesig.Issuer,
		Source:    bootables.Repository,
		SourceRef: bootables.Ref,
	}
}

// Entry is one listing of catalog.json that passed its check, with
// escapeHatch.signer and escapeHatch.imageRef as tuna-os/bootables#31
// writes them. signer is {"keyless": ...} or {"key": ..., "keySha256": ...}.
func Entry(owner, id, image, tag, digest string, signer map[string]any) map[string]any {
	if signer != nil {
		args := []string{}
		if k, ok := signer["keyless"].(string); ok {
			args = append(args, "--signed-by", k)
		}
		if k, ok := signer["key"].(string); ok {
			args = append(args, "--signed-by-key", k, "--key-sha256", signer["keySha256"].(string))
		}
		signer["args"] = args
	}
	return map[string]any{
		"id": id, "owner": owner, "name": "Test OS", "variant": "GNOME", "image": image, "tag": tag,
		"architectures": []string{"amd64", "arm64"}, "hidden": false, "stale": false,
		"check": map[string]any{"ok": true, "digest": digest, "problems": []string{}},
		"escapeHatch": map[string]any{
			"available": false, "signedBy": nil, "imageRef": image + "@" + digest, "signer": signer,
			"download": "https://example.invalid/download", "link": nil,
		},
	}
}

// Catalog is catalog.json with these entries.
func Catalog(t testing.TB, entries ...map[string]any) []byte {
	t.Helper()
	b, err := json.Marshal(map[string]any{"schemaVersion": bootables.SchemaVersion, "generatedAt": "2026-12-14", "families": []any{}, "entries": entries})
	if err != nil {
		t.Fatal(err)
	}
	return b
}

// System is one system of catalog.json that is not a bootc image, with its
// installer in these parts and a checksum file beside them.
func System(id string, parts ...string) map[string]any {
	dir := parts[0][:strings.LastIndex(parts[0], "/")+1]
	return map[string]any{
		"id": id, "name": "Test System", "summary": "A system for tests.", "desktop": "gnome", "base": "Debian",
		"architectures": []string{"amd64"}, "screenshots": []any{},
		"installer": map[string]any{
			"name": strings.TrimSuffix(parts[0][len(dir):], ".part01"), "urls": parts,
			"sha256Url": dir + "sums", "sha256": nil, "bytes": 5_000_000_000, "note": nil,
		},
	}
}

// SystemCatalog is catalog.json with these systems and no images.
func SystemCatalog(t testing.TB, systems ...map[string]any) []byte {
	t.Helper()
	b, err := json.Marshal(map[string]any{"schemaVersion": bootables.SchemaVersion, "entries": []any{}, "systems": systems})
	if err != nil {
		t.Fatal(err)
	}
	return b
}

// Site serves a catalog and its bundle as GitHub Pages does. Change
// Catalog and Bundle between requests to serve other files.
type Site struct {
	Catalog, Bundle []byte
	// UserAgents records the User-Agent of every request.
	UserAgents []string
	srv        *httptest.Server
}

// NewSite starts the server; it stops when the test ends.
func NewSite(t testing.TB, catalog, bundle []byte) *Site {
	t.Helper()
	s := &Site{Catalog: catalog, Bundle: bundle}
	s.srv = httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		s.UserAgents = append(s.UserAgents, r.UserAgent())
		switch r.URL.Path {
		case "/v1/catalog.json":
			_, _ = w.Write(s.Catalog)
		case "/v1/catalog.json.sigstore.json":
			_, _ = w.Write(s.Bundle)
		default:
			http.NotFound(w, r)
		}
	}))
	t.Cleanup(s.srv.Close)
	return s
}

// Fetcher reads this site.
func (s *Site) Fetcher(userAgent string) bootables.Fetcher {
	return bootables.Fetcher{
		CatalogURL: s.srv.URL + "/v1/catalog.json", BundleURL: s.srv.URL + "/v1/catalog.json.sigstore.json",
		UserAgent: userAgent, HTTP: s.srv.Client(),
	}
}

// Sign returns a bundle for catalog made by the run cert names.
func Sign(t testing.TB, ca *imagesigtest.CA, cert imagesigtest.Cert, catalog []byte) []byte {
	t.Helper()
	return ca.MessageBundle(t, cert, imagesigtest.Digest(catalog))
}
