package main

import (
	"encoding/json"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/tuna-os/media-writer/helper/internal/bootables/bootablestest"
	"github.com/tuna-os/media-writer/helper/internal/buildreq"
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
	customRegistry = func(string) string { return srv.URL }
	customChecker = func() (*imagesig.Checker, error) { return ca.Checker(), nil }
	t.Cleanup(func() { customRegistry, customChecker = savedReg, savedChecker })
	return ca, reg, d
}

// fakeKeyServer serves files as raw.githubusercontent.com would.
func fakeKeyServer(t *testing.T, files map[string][]byte) {
	t.Helper()
	srv := httptest.NewServer(&imagesigtest.KeyServer{Files: files})
	t.Cleanup(srv.Close)
	saved := customKeyBase
	customKeyBase = srv.URL
	t.Cleanup(func() { customKeyBase = saved })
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

	if e["installer"] != true {
		t.Fatalf("installer flag: %v", e)
	}
	if e["method"] != "keyless" || e["branch"] != "main" || e["keyUrl"] != nil {
		t.Fatalf("signed, signer fields: %v", e)
	}

	code, evs = call(t, "check-image", "--image", customRef, "--signed-by", "someone/else")
	if e := last(evs); code != protocol.ExitFailure || e["kind"] != "signature" || e["reason"] != "other-signer" || e["signedBy"] != "someone/else" {
		t.Fatalf("wrong signer: %d %v", code, evs)
	}
	code, evs = call(t, "check-image", "--image", customRef, "--signed-by", imagesigtest.Repo+"@testing")
	if e := last(evs); code != protocol.ExitFailure || e["kind"] != "signature" || e["reason"] != "other-signer" || e["branch"] != "testing" {
		t.Fatalf("signer on another branch: %d %v", code, evs)
	}

	code, evs = call(t, "check-image", "--image", "ghcr.io/"+imagesigtest.Repo+":missing", "--signed-by", imagesigtest.Repo)
	if e := last(evs); code == 0 || e["kind"] == "signature" {
		t.Fatalf("missing tag: %d %v", code, evs)
	}
}

// Without a signer flag, the repository with the image's own name must have
// signed it: the default is a check, never a way around one.
func TestCustomImageDefaultSigner(t *testing.T) {
	seen := fakeEngine(t)
	ca, reg, d := fakeCustomRegistry(t)
	dir := t.TempDir()
	build := []string{"build", "--image", customRef, "--out", filepath.Join(dir, "custom.iso"), "--workdir", dir, "--base-url", offline}
	refused := func(reason string) {
		t.Helper()
		for _, args := range [][]string{{"check-image", "--image", customRef}, build} {
			code, evs := call(t, args...)
			if e := last(evs); code != protocol.ExitFailure || e["kind"] != "signature" || e["reason"] != reason || e["signedBy"] != imagesigtest.Repo {
				t.Fatalf("%s, want %s: %d %v", args[0], reason, code, evs)
			}
		}
		if _, err := os.Stat(seen); !os.IsNotExist(err) {
			t.Fatalf("an image refused as %s reached the engine", reason)
		}
	}

	refused("unsigned")
	reg.Attach(d, ca.Signature(t, imagesigtest.CertFor("someone/else"), d))
	refused("other-signer")

	reg.Attach(d, ca.Signature(t, imagesigtest.GoodCert(), d))
	code, evs := call(t, "check-image", "--image", customRef)
	if e := last(evs); code != 0 || e["event"] != "signature" || e["signedBy"] != imagesigtest.Repo || e["branch"] != "main" || e["platformDigest"] != d {
		t.Fatalf("signed: %d %v", code, evs)
	}
	if code, evs = call(t, build...); code != 0 || last(evs)["event"] != "done" {
		t.Fatalf("signed build: %d %v", code, evs)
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
		{"check-image", "--signed-by", "a/b"},
		// Only ghcr.io/owner/name has a default signer.
		{"check-image", "--image", "quay.io/" + imagesigtest.Repo + ":latest"},
		{"check-image", "--image", "ghcr.io/" + imagesigtest.Repo + "/nested:latest"},
		{"build", "--image", "quay.io/" + imagesigtest.Repo + ":latest", "--out", "x.iso"},
		{"check-image", "--image", "docker.io/library/fedora:43", "--signed-by", "a/b"},
		{"check-image", "--image", customRef, "--signed-by", "not a repo"},
		{"build", "--signed-by", "a/b", "--target", "x", "--out", "x.iso"},
		{"build", "--image", customRef, "--signed-by", "a/b", "--target", "x", "--out", "x.iso"},
		{"build", "--image", customRef, "--signed-by", "a/b"},
		{"check-image", "--image", customRef, "--signed-by", "a/b@x/y"},
		{"check-image", "--image", customRef, "--signed-by-key", "a/b@main:cosign.pub"},
		{"check-image", "--image", customRef, "--key-sha256", strings.Repeat("a", 64)},
		{"check-image", "--image", customRef, "--signed-by-key", "a/b:cosign.pub", "--key-sha256", strings.Repeat("a", 64)},
		{"check-image", "--image", customRef, "--signed-by-key", "a/b@main:../cosign.pub", "--key-sha256", strings.Repeat("a", 64)},
		{"check-image", "--image", customRef, "--signed-by-key", "a/b@main:cosign.pub", "--key-sha256", "abc"},
		{"check-image", "--image", customRef, "--signed-by", "a/b", "--signed-by-key", "a/b@main:cosign.pub", "--key-sha256", strings.Repeat("a", 64)},
		{"check-image", "--image", "docker.io/a/b:latest", "--signed-by-key", "a/b@main:cosign.pub", "--key-sha256", strings.Repeat("a", 64)},
		{"build", "--target", "x", "--signed-by-key", "a/b@main:cosign.pub", "--key-sha256", strings.Repeat("a", 64), "--out", "x.iso"},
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
	req := readStick(t, seen)
	if req.Image != customRef || req.ResolvedInputs.PlatformManifestDigest != d || req.ResolvedInputs.IndexDigest != "" {
		t.Fatalf("request %+v", req)
	}
}

const keyFile = "/" + imagesigtest.Repo + "/refs/heads/main/cosign.pub"

func TestCheckImageKeySigned(t *testing.T) {
	_, reg, d := fakeCustomRegistry(t)
	key := imagesigtest.NewKeyPair(t)
	fakeKeyServer(t, map[string][]byte{keyFile: key.PEM(t)})
	spec := imagesigtest.Repo + "@main:cosign.pub"
	check := func(spec, sum string) (int, map[string]any) {
		code, evs := call(t, "check-image", "--image", customRef, "--signed-by-key", spec, "--key-sha256", sum)
		return code, last(evs)
	}

	code, e := check(spec, key.SHA256(t))
	if code != protocol.ExitFailure || e["kind"] != "signature" || e["reason"] != "unsigned" || e["method"] != "key" {
		t.Fatalf("unsigned: %d %v", code, e)
	}

	payload := imagesigtest.Payload("ghcr.io/"+imagesigtest.Repo, d)
	reg.AttachClassic(d, payload, key.Sign(t, payload))
	code, e = check(spec, strings.ToUpper(key.SHA256(t)))
	if code != 0 || e["event"] != "signature" || e["signedBy"] != imagesigtest.Repo || e["method"] != "key" || e["branch"] != "main" ||
		e["keyPath"] != "cosign.pub" || e["keySha256"] != key.SHA256(t) || e["platformDigest"] != d || e["signedDigest"] != d ||
		e["keyUrl"] != "https://raw.githubusercontent.com"+keyFile || e["signedByUrl"] != "https://github.com/"+imagesigtest.Repo {
		t.Fatalf("signed: %d %v", code, e)
	}

	other := imagesigtest.NewKeyPair(t)
	code, e = check(spec, other.SHA256(t))
	if code != protocol.ExitFailure || e["kind"] != "signature" || e["reason"] != "key-changed" || e["keyPath"] != "cosign.pub" {
		t.Fatalf("wrong key hash: %d %v", code, e)
	}
	code, e = check(imagesigtest.Repo+"@live:cosign.pub", key.SHA256(t))
	if code != protocol.ExitFailure || e["kind"] != "signature" || e["reason"] != "no-key" || e["branch"] != "live" {
		t.Fatalf("no key on the branch: %d %v", code, e)
	}
}

func TestBuildKeySignedQuayImage(t *testing.T) {
	seen := fakeEngine(t)
	_, reg, _ := fakeCustomRegistry(t)
	reg.Challenge = "quay.io"
	d := reg.PushImage("stable")
	key := imagesigtest.NewKeyPair(t)
	fakeKeyServer(t, map[string][]byte{keyFile: key.PEM(t)})
	ref := "quay.io/" + imagesigtest.Repo + ":stable"
	// Signed for the same repository on ghcr.io: refused on quay.io.
	ghcr := imagesigtest.Payload("ghcr.io/"+imagesigtest.Repo, d)
	reg.AttachClassic(d, ghcr, key.Sign(t, ghcr))
	dir := t.TempDir()
	out := filepath.Join(dir, "custom.iso")
	args := []string{"build", "--image", ref, "--signed-by-key", imagesigtest.Repo + "@main:cosign.pub", "--key-sha256", key.SHA256(t),
		"--out", out, "--workdir", dir, "--base-url", offline}
	code, evs := call(t, args...)
	if e := last(evs); code != protocol.ExitFailure || e["kind"] != "signature" || e["reason"] != "other-signer" {
		t.Fatalf("payload for ghcr.io: %d %v", code, evs)
	}
	if _, err := os.Stat(seen); !os.IsNotExist(err) {
		t.Fatal("an image that failed the check reached the engine")
	}

	quay := imagesigtest.Payload("quay.io/"+imagesigtest.Repo, d)
	reg.AttachClassic(d, quay, key.Sign(t, quay))
	code, evs = call(t, args...)
	if code != 0 || last(evs)["event"] != "done" {
		t.Fatalf("signed: %d %v", code, evs)
	}
	var sawSignature bool
	for _, e := range evs {
		sawSignature = sawSignature || (e["event"] == "signature" && e["method"] == "key" && e["image"] == ref)
	}
	if !sawSignature {
		t.Fatalf("no signature event: %v", evs)
	}
	if req := readStick(t, seen); req.Image != ref || req.ResolvedInputs.PlatformManifestDigest != d {
		t.Fatalf("request %+v", req)
	}
}

// stickRequest is what the engine got for a custom image's stick: the image
// itself, with the TunaOS installer to add to it.
type stickRequest struct {
	CustomImage    bool                   `json:"customImage"`
	Image          string                 `json:"image"`
	InstallerKit   *buildreq.InstallerKit `json:"installerKit"`
	ResolvedInputs struct {
		PlatformManifestDigest string `json:"platformManifestDigest"`
		IndexDigest            string `json:"indexDigest"`
	} `json:"resolvedInputs"`
	Options struct {
		Flatpaks []string `json:"flatpaks"`
	} `json:"options"`
}

// readStick reads the request the fake engine saw, and checks that the stick
// starts the custom image and takes the installer from the TunaOS catalog.
func readStick(t *testing.T, seen string) stickRequest {
	t.Helper()
	req := readRequest(t, seen)
	if !req.CustomImage || req.InstallerKit == nil || !strings.HasPrefix(req.InstallerKit.Source, "tuna-os/") ||
		req.InstallerKit.OverlayDigest == "" || req.InstallerKit.BaseDigest == "" || len(req.Options.Flatpaks) != 0 {
		t.Fatalf("engine got %+v", req)
	}
	return req
}

func readRequest(t *testing.T, seen string) stickRequest {
	t.Helper()
	b, err := os.ReadFile(seen)
	if err != nil {
		t.Fatal(err)
	}
	var req stickRequest
	if err := json.Unmarshal(b, &req); err != nil {
		t.Fatal(err)
	}
	return req
}

// A system with no desktop has nothing to try from the stick: the stick
// starts the TunaOS installer and carries the image.
func TestServerListingGetsTheTunaOSInstaller(t *testing.T) {
	seen := fakeEngine(t)
	ca, reg, d := fakeCustomRegistry(t)
	reg.Attach(d, ca.Signature(t, imagesigtest.GoodCert(), d))
	entry := bootablestest.Entry(listingOwner, listingID, listingImage, "latest", d, keyless(imagesigtest.Repo))
	entry["desktop"] = "none"
	fakeBootables(t, ca, entry)

	dir := t.TempDir()
	code, evs := call(t, "build", "--bootables", listingSpec, "--out", filepath.Join(dir, "x.iso"), "--workdir", dir, "--base-url", offline)
	if code != 0 || last(evs)["event"] != "done" {
		t.Fatalf("%d %v", code, evs)
	}
	b, err := os.ReadFile(seen)
	if err != nil {
		t.Fatal(err)
	}
	var req struct {
		CustomImage  bool              `json:"customImage"`
		Image        string            `json:"image"`
		InstallerKit any               `json:"installerKit"`
		Payload      *buildreq.Payload `json:"payload"`
	}
	if err := json.Unmarshal(b, &req); err != nil {
		t.Fatal(err)
	}
	if req.CustomImage || req.InstallerKit != nil || !strings.Contains(req.Image, "tuna-os/") || req.Payload == nil || req.Payload.PlatformManifestDigest != d {
		t.Fatalf("engine got %s", b)
	}
}
