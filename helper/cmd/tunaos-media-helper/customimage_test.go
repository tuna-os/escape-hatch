package main

import (
	"encoding/json"
	"net/http/httptest"
	"os"
	"path/filepath"
	"testing"

	"github.com/tuna-os/media-writer/helper/internal/imagesig"
	"github.com/tuna-os/media-writer/helper/internal/imagesig/imagesigtest"
	"github.com/tuna-os/media-writer/helper/internal/protocol"
)

// fakeCustomRegistry points the custom image check at a fake ghcr.io with
// one amd64 image under :latest, trusted through a local test CA.
func fakeCustomRegistry(t *testing.T) (*imagesigtest.CA, *imagesigtest.Registry, string) {
	t.Helper()
	ca := imagesigtest.NewCA(t)
	reg := imagesigtest.NewRegistry()
	d := reg.PushImage("latest")
	srv := httptest.NewServer(reg)
	t.Cleanup(srv.Close)
	savedReg, savedChecker := customRegistry, customChecker
	customRegistry = srv.URL
	customChecker = func() (*imagesig.Checker, error) { return ca.Checker(), nil }
	t.Cleanup(func() { customRegistry, customChecker = savedReg, savedChecker })
	return ca, reg, d
}

const customRef = "ghcr.io/" + imagesigtest.Repo + ":latest"

func TestCheckImage(t *testing.T) {
	ca, reg, d := fakeCustomRegistry(t)

	code, evs := call(t, "check-image", "--image", customRef, "--signed-by", imagesigtest.Repo)
	if e := last(evs); code != protocol.ExitFailure || e["kind"] != "signature" || e["reason"] != "unsigned" {
		t.Fatalf("unsigned: %d %v", code, evs)
	}

	reg.Attach(d, ca.Signature(t, imagesigtest.GoodCert(), d))
	code, evs = call(t, "check-image", "--image", customRef, "--signed-by", imagesigtest.Repo)
	e := last(evs)
	if code != 0 || e["event"] != "signature" || e["signedBy"] != imagesigtest.Repo ||
		e["signedByUrl"] != "https://github.com/"+imagesigtest.Repo || e["platformDigest"] != d || e["signedDigest"] != d {
		t.Fatalf("signed: %d %v", code, evs)
	}

	code, evs = call(t, "check-image", "--image", customRef, "--signed-by", "someone/else")
	if e := last(evs); code != protocol.ExitFailure || e["kind"] != "signature" || e["reason"] != "other-signer" || e["signedBy"] != "someone/else" {
		t.Fatalf("wrong signer: %d %v", code, evs)
	}

	code, evs = call(t, "check-image", "--image", "ghcr.io/"+imagesigtest.Repo+":missing", "--signed-by", imagesigtest.Repo)
	if e := last(evs); code == 0 || e["kind"] == "signature" {
		t.Fatalf("missing tag: %d %v", code, evs)
	}
}

// A fault in the helper's own check is an engine error, not a wrong signer.
func TestCheckImageSetupFault(t *testing.T) {
	ca, reg, d := fakeCustomRegistry(t)
	reg.Attach(d, ca.Signature(t, imagesigtest.GoodCert(), d))
	for name, checker := range map[string]func() (*imagesig.Checker, error){
		"no trust root":     func() (*imagesig.Checker, error) { return &imagesig.Checker{}, nil },
		"broken trust root": func() (*imagesig.Checker, error) { return imagesig.NewChecker([]byte("{")) },
	} {
		customChecker = checker
		code, evs := call(t, "check-image", "--image", customRef, "--signed-by", imagesigtest.Repo)
		if e := last(evs); code != protocol.ExitFailure || e["kind"] != "engine" {
			t.Errorf("%s: %d %v", name, code, evs)
		}
	}
}

func TestCustomImageUsageErrors(t *testing.T) {
	for _, args := range [][]string{
		{"check-image"},
		{"check-image", "--image", customRef},
		{"check-image", "--signed-by", "a/b"},
		{"check-image", "--image", "docker.io/library/fedora:43", "--signed-by", "a/b"},
		{"check-image", "--image", customRef, "--signed-by", "not a repo"},
		{"build", "--image", customRef, "--out", "x.iso"},
		{"build", "--signed-by", "a/b", "--target", "x", "--out", "x.iso"},
		{"build", "--image", customRef, "--signed-by", "a/b", "--target", "x", "--out", "x.iso"},
		{"build", "--image", customRef, "--signed-by", "a/b"},
	} {
		code, evs := call(t, args...)
		e := last(evs)
		if code != protocol.ExitUsage || e["event"] != "error" || e["kind"] != "usage" {
			t.Errorf("%v: exit %d events %v", args, code, evs)
		}
	}
}

func TestBuildCustomImagePinsTheCheckedDigest(t *testing.T) {
	seen := fakeEngine(t)
	ca, reg, d := fakeCustomRegistry(t)
	dir := t.TempDir()
	out := filepath.Join(dir, "custom.iso")

	// Unsigned: refused before the engine runs.
	code, evs := call(t, "build", "--image", customRef, "--signed-by", imagesigtest.Repo, "--out", out, "--workdir", dir, "--base-url", offline)
	if e := last(evs); code != protocol.ExitFailure || e["kind"] != "signature" {
		t.Fatalf("unsigned: %d %v", code, evs)
	}
	if _, err := os.Stat(seen); !os.IsNotExist(err) {
		t.Fatal("an unsigned image reached the engine")
	}

	reg.Attach(d, ca.Signature(t, imagesigtest.GoodCert(), d))
	code, evs = call(t, "build", "--image", customRef, "--signed-by", imagesigtest.Repo, "--out", out, "--workdir", dir, "--base-url", offline)
	if code != 0 || last(evs)["event"] != "done" {
		t.Fatalf("signed: %d %v", code, evs)
	}
	var sawSignature, sawNotice bool
	for _, e := range evs {
		sawSignature = sawSignature || (e["event"] == "signature" && e["signedBy"] == imagesigtest.Repo)
		sawNotice = sawNotice || (e["event"] == "log" && e["level"] == "info")
	}
	if !sawSignature || !sawNotice {
		t.Fatalf("no signature event or notice: %v", evs)
	}
	var req struct {
		CustomImage    bool   `json:"customImage"`
		Image          string `json:"image"`
		Registry       string `json:"registry"`
		ResolvedInputs struct {
			PlatformManifestDigest string `json:"platformManifestDigest"`
			IndexDigest            string `json:"indexDigest"`
		} `json:"resolvedInputs"`
		Target  any `json:"target"`
		Options struct {
			Flatpaks []string `json:"flatpaks"`
		} `json:"options"`
	}
	b, _ := os.ReadFile(seen)
	if err := json.Unmarshal(b, &req); err != nil {
		t.Fatal(err)
	}
	if !req.CustomImage || req.Image != customRef || req.Registry != "https://ghcr.io" || req.Target != nil ||
		req.ResolvedInputs.PlatformManifestDigest != d || req.ResolvedInputs.IndexDigest != "" || len(req.Options.Flatpaks) != 0 {
		t.Fatalf("engine got %s", b)
	}
}
