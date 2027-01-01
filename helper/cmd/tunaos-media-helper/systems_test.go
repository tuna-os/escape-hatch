package main

import (
	"bytes"
	"crypto/sha256"
	"encoding/hex"
	"fmt"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"testing"

	"github.com/tuna-os/media-writer/helper/internal/bootables"
	"github.com/tuna-os/media-writer/helper/internal/bootables/bootablestest"
	"github.com/tuna-os/media-writer/helper/internal/protocol"
)

func TestSystems(t *testing.T) {
	image := make([]byte, 4096)
	image[510], image[511] = 0x55, 0xaa
	sum := sha256.Sum256(image)
	srv := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == "/sums" {
			_, _ = w.Write([]byte(hex.EncodeToString(sum[:]) + "  acme.iso\n"))
			return
		}
		_, _ = w.Write(image)
	}))
	defer srv.Close()
	savedHTTP := installerHTTP
	installerHTTP = srv.Client
	defer func() { installerHTTP = savedHTTP }()

	ca, _, _ := fakeCustomRegistry(t)
	cat := bootablestest.SystemCatalog(t, bootablestest.System("acme-os", srv.URL+"/acme.iso"))
	site := bootablestest.NewSite(t, cat, bootablestest.Sign(t, ca, bootablestest.PublishCert(), cat))
	saved := bootablesFetcher
	bootablesFetcher = func() bootables.Fetcher { return site.Fetcher("tunaos-media-helper/test") }
	defer func() { bootablesFetcher = saved }()

	code, evs := call(t, "systems")
	if items, _ := last(evs)["systems"].([]any); code != 0 || len(items) != 1 || items[0].(map[string]any)["id"] != "acme-os" {
		t.Fatalf("systems: %d %v", code, evs)
	}
	code, evs = call(t, "system", "--id", "acme-os")
	if code != 0 || last(evs)["event"] != "system" || last(evs)["name"] != "Test System" || last(evs)["file"] != "acme.iso" {
		t.Fatalf("system: %d %v", code, evs)
	}
	out := filepath.Join(t.TempDir(), "acme.iso")
	code, evs = call(t, "system", "--id", "acme-os", "--out", out)
	if d := last(evs); code != 0 || d["event"] != "done" || d["path"] != out || d["verified"] != true {
		t.Fatalf("download: %d %v", code, evs)
	}
	if got, _ := os.ReadFile(out); !bytes.Equal(got, image) {
		t.Fatal("the file differs")
	}

	for _, args := range [][]string{{"--id", "other-os"}, {"--id", "../acme-os"}, {}} {
		code, evs = call(t, append([]string{"system"}, args...)...)
		if e := last(evs); code != protocol.ExitUsage || e["kind"] != "usage" || eventNamed(evs, "system") != nil {
			t.Errorf("%q: %d %v", args, code, evs)
		}
	}

	// A catalog that Bootables did not sign: nothing from it is used.
	site.Catalog = bootablestest.SystemCatalog(t, bootablestest.System("acme-os", srv.URL+"/other.iso"))
	for _, args := range [][]string{{"systems"}, {"system", "--id", "acme-os", "--out", out + "2"}} {
		code, evs = call(t, args...)
		if e := last(evs); code != protocol.ExitFailure || e["kind"] != "signature" || len(evs) != 1 {
			t.Errorf("%q: %d %v", args, code, evs)
		}
	}
}

func TestListings(t *testing.T) {
	ca, _, _ := fakeCustomRegistry(t)
	digest := "sha256:" + hex.EncodeToString(make([]byte, 32))
	cat := bootablestest.Catalog(t, bootablestest.Entry("ublue-os", "bazzite", "ghcr.io/ublue-os/bazzite", "stable", digest,
		map[string]any{"keyless": "ublue-os/bazzite"}))
	site := bootablestest.NewSite(t, cat, bootablestest.Sign(t, ca, bootablestest.PublishCert(), cat))
	saved := bootablesFetcher
	bootablesFetcher = func() bootables.Fetcher { return site.Fetcher("tunaos-media-helper/test") }
	defer func() { bootablesFetcher = saved }()

	code, evs := call(t, "listings")
	if items, _ := last(evs)["listings"].([]any); code != 0 || len(items) != 1 || items[0].(map[string]any)["listing"] != "ublue-os/bazzite" {
		t.Fatalf("listings: %d %v", code, evs)
	}
	// A listing with only an ARM build needs --all-platforms.
	arm := bootablestest.Entry("razorfin", "arm", "ghcr.io/razorfin/arm", "stable", digest,
		map[string]any{"keyless": "razorfin/arm"})
	arm["architectures"] = []string{"arm64"}
	both := bootablestest.Catalog(t, arm)
	site.Catalog, site.Bundle = both, bootablestest.Sign(t, ca, bootablestest.PublishCert(), both)
	code, evs = call(t, "listings")
	if items, _ := last(evs)["listings"].([]any); code != 0 || len(items) != 0 {
		t.Errorf("ARM only, no flag: %d %v", code, evs)
	}
	code, evs = call(t, "listings", "--all-platforms")
	items, _ := last(evs)["listings"].([]any)
	if code != 0 || len(items) != 1 || fmt.Sprint(items[0].(map[string]any)["architectures"]) != "[arm64]" {
		t.Errorf("ARM only, --all-platforms: %d %v", code, evs)
	}
	// A catalog that Bootables did not sign: nothing from it is used.
	site.Catalog = append(cat, ' ')
	code, evs = call(t, "listings")
	if e := last(evs); code != protocol.ExitFailure || e["kind"] != "signature" || len(evs) != 1 {
		t.Errorf("unsigned: %d %v", code, evs)
	}
}
