package main

import (
	"encoding/json"
	"os"
	"path/filepath"
	"testing"

	"github.com/tuna-os/media-writer/helper/internal/bootables/bootablestest"
	"github.com/tuna-os/media-writer/helper/internal/imagesig/imagesigtest"
	"github.com/tuna-os/media-writer/helper/internal/protocol"
	"github.com/tuna-os/media-writer/helper/internal/registry"
)

// armDigest is the arm64 manifest of the index that PushIndex stored.
func armDigest(t *testing.T, reg *imagesigtest.Registry, index string) string {
	t.Helper()
	var m registry.Manifest
	if err := json.Unmarshal(reg.Manifests[index], &m); err != nil {
		t.Fatal(err)
	}
	return registry.PickPlatform(m.Manifests, "linux/arm64").Digest
}

// builtFor checks what the engine got: the manifest digest and --platform.
func builtFor(t *testing.T, seen, digest, platform string) {
	t.Helper()
	var req struct {
		ResolvedInputs struct {
			PlatformManifestDigest string `json:"platformManifestDigest"`
		} `json:"resolvedInputs"`
	}
	b, _ := os.ReadFile(seen)
	if err := json.Unmarshal(b, &req); err != nil {
		t.Fatal(err)
	}
	got, _ := os.ReadFile(seen + ".platform")
	if req.ResolvedInputs.PlatformManifestDigest != digest || string(got) != platform {
		t.Fatalf("engine got --platform %q, want %q; request %s", got, platform, b)
	}
}

func TestPlatformPicksThatBuild(t *testing.T) {
	seen := fakeEngine(t)
	ca, reg, _ := fakeCustomRegistry(t)
	index, amd64 := reg.PushIndex("latest")
	arm64 := armDigest(t, reg, index)
	reg.Attach(index, ca.Signature(t, imagesigtest.GoodCert(), index))
	fakeBootables(t, ca, bootablestest.Entry(listingOwner, listingID, listingImage, "latest", index, keyless(imagesigtest.Repo)))

	for _, source := range [][]string{{"--bootables", listingSpec}, {"--image", customRef}} {
		// Without --platform the engine gets no --platform either.
		for _, c := range []struct{ platform, digest string }{{"", amd64}, {"linux/amd64", amd64}, {"linux/arm64", arm64}} {
			args := source
			if c.platform != "" {
				args = append([]string{"--platform", c.platform}, source...)
			}
			code, evs := call(t, append([]string{"check-image"}, args...)...)
			if s := last(evs); code != 0 || s["platformDigest"] != c.digest || s["signedDigest"] != index {
				t.Fatalf("check-image %v: %d %v", args, code, evs)
			}
			dir := t.TempDir()
			code, evs = call(t, append([]string{"build", "--out", filepath.Join(dir, "x.iso"), "--workdir", dir, "--base-url", offline}, args...)...)
			if code != 0 || last(evs)["event"] != "done" {
				t.Fatalf("build %v: %d %v", args, code, evs)
			}
			builtFor(t, seen, c.digest, c.platform)
		}
	}
}

// When only platform manifests are signed, the one that is built is checked.
func TestPlatformChecksThatManifestsSignature(t *testing.T) {
	ca, reg, _ := fakeCustomRegistry(t)
	index, amd64 := reg.PushIndex("latest")
	reg.Attach(amd64, ca.Signature(t, imagesigtest.GoodCert(), amd64))

	args := []string{"check-image", "--image", customRef, "--platform", "linux/arm64"}
	code, evs := call(t, args...)
	if e := last(evs); code != protocol.ExitFailure || e["kind"] != "signature" || e["reason"] != "unsigned" {
		t.Fatalf("only amd64 signed: %d %v", code, evs)
	}
	arm64 := armDigest(t, reg, index)
	reg.Attach(arm64, ca.Signature(t, imagesigtest.GoodCert(), arm64))
	code, evs = call(t, args...)
	if s := last(evs); code != 0 || s["signedDigest"] != arm64 || s["platformDigest"] != arm64 {
		t.Fatalf("arm64 signed: %d %v", code, evs)
	}
}

func TestPlatformOfAListingWithOneProcessorType(t *testing.T) {
	seen := fakeEngine(t)
	ca, reg, intel := fakeCustomRegistry(t)
	arm := reg.PushImageFor("arm", "arm64")
	for _, d := range []string{intel, arm} {
		reg.Attach(d, ca.Signature(t, imagesigtest.GoodCert(), d))
	}
	only := func(id, digest, arch string) map[string]any {
		e := bootablestest.Entry(listingOwner, id, listingImage, "latest", digest, keyless(imagesigtest.Repo))
		e["architectures"] = []string{arch}
		return e
	}
	// wrong-os says that it has an ARM build, but its image is Intel/AMD.
	fakeBootables(t, ca, only("arm-os", arm, "arm64"), only("intel-os", intel, "amd64"), only("wrong-os", intel, "arm64"))

	for _, c := range []struct{ id, platform, reason string }{
		{"arm-os", "", "no-amd64"},
		{"arm-os", "linux/amd64", "no-amd64"},
		{"intel-os", "linux/arm64", "no-arm64"},
		{"wrong-os", "linux/arm64", "no-arm64"},
	} {
		args := []string{"check-image", "--bootables", listingOwner + "/" + c.id}
		if c.platform != "" {
			args = append(args, "--platform", c.platform)
		}
		code, evs := call(t, args...)
		if e := last(evs); code != protocol.ExitUsage || e["kind"] != "usage" || e["reason"] != c.reason || eventNamed(evs, "signature") != nil {
			t.Errorf("%v: %d %v", args, code, evs)
		}
	}

	// The same for a custom image that is one manifest.
	code, evs := call(t, "check-image", "--image", customRef, "--platform", "linux/arm64")
	if e := last(evs); code != protocol.ExitUsage || e["reason"] != "no-arm64" {
		t.Errorf("amd64 image as arm64: %d %v", code, evs)
	}

	dir := t.TempDir()
	code, evs = call(t, "build", "--bootables", listingOwner+"/arm-os", "--platform", "linux/arm64",
		"--out", filepath.Join(dir, "arm.iso"), "--workdir", dir, "--base-url", offline)
	if code != 0 || last(evs)["event"] != "done" {
		t.Fatalf("ARM-only build: %d %v", code, evs)
	}
	builtFor(t, seen, arm, "linux/arm64")
}

func TestPlatformUsageErrors(t *testing.T) {
	for _, args := range [][]string{
		{"check-image", "--image", customRef, "--platform", "arm64"},
		{"check-image", "--image", customRef, "--platform", "linux/riscv64"},
		{"check-image", "--bootables", listingSpec, "--platform", "linux/amd64/v2"},
		{"build", "--target", "x", "--platform", "linux/arm64", "--out", "x.iso"},
		{"build", "--request", "x.json", "--platform", "linux/arm64", "--out", "x.iso"},
	} {
		code, evs := call(t, args...)
		if e := last(evs); code != protocol.ExitUsage || e["kind"] != "usage" {
			t.Errorf("%v: exit %d events %v", args, code, evs)
		}
	}
}
