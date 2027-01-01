package main

import (
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/tuna-os/media-writer/helper/internal/bootables"
	"github.com/tuna-os/media-writer/helper/internal/bootables/bootablestest"
	"github.com/tuna-os/media-writer/helper/internal/imagesig/imagesigtest"
	"github.com/tuna-os/media-writer/helper/internal/protocol"
)

// The fixture image of imagesigtest, as a Bootables listing.
const (
	listingOwner = "hanthor"
	listingID    = "bst-template-test"
	listingSpec  = listingOwner + "/" + listingID
	listingImage = "ghcr.io/" + imagesigtest.Repo
)

// fakeBootables serves a catalog with entries, signed by the publish
// workflow with ca, and points the helper at it.
func fakeBootables(t *testing.T, ca *imagesigtest.CA, entries ...map[string]any) *bootablestest.Site {
	t.Helper()
	cat := bootablestest.Catalog(t, entries...)
	site := bootablestest.NewSite(t, cat, bootablestest.Sign(t, ca, bootablestest.PublishCert(), cat))
	saved := bootablesFetcher
	bootablesFetcher = func() bootables.Fetcher { return site.Fetcher("tunaos-media-helper/test") }
	t.Cleanup(func() { bootablesFetcher = saved })
	return site
}

func keyless(signer string) map[string]any { return map[string]any{"keyless": signer} }

func eventNamed(evs []map[string]any, name string) map[string]any {
	for _, e := range evs {
		if e["event"] == name {
			return e
		}
	}
	return nil
}

func TestCheckImageBootables(t *testing.T) {
	ca, reg, d := fakeCustomRegistry(t)
	reg.Attach(d, ca.Signature(t, imagesigtest.GoodCert(), d))
	site := fakeBootables(t, ca, bootablestest.Entry(listingOwner, listingID, listingImage, "latest", d, keyless(imagesigtest.Repo)))

	code, evs := call(t, "check-image", "--bootables", listingSpec)
	b, s := eventNamed(evs, "bootables"), last(evs)
	if code != 0 || b == nil || b["listing"] != listingSpec || b["displayName"] != "Test OS GNOME" || b["image"] != customRef || b["digest"] != d {
		t.Fatalf("bootables event: %d %v", code, evs)
	}
	if s["event"] != "signature" || s["signedBy"] != imagesigtest.Repo || s["method"] != "keyless" || s["image"] != customRef || s["platformDigest"] != d {
		t.Fatalf("signature event: %d %v", code, evs)
	}
	// The apps call the stick an installer only when this says so (#1000).
	if b["installer"] != true || s["installer"] != true {
		t.Fatalf("installer flag: %v %v", b, s)
	}
	if len(site.UserAgents) != 2 || !strings.HasPrefix(site.UserAgents[0], "tunaos-media-helper/") {
		t.Fatalf("user agents %v", site.UserAgents)
	}

	// The tag moves to an image that nobody signed. The listing still
	// opens the digest that Bootables checked, and the tag alone does not.
	reg.PushIndex("latest")
	code, evs = call(t, "check-image", "--bootables", listingSpec)
	if s := last(evs); code != 0 || s["event"] != "signature" || s["platformDigest"] != d {
		t.Fatalf("moved tag, pinned: %d %v", code, evs)
	}
	code, evs = call(t, "check-image", "--image", customRef, "--signed-by", imagesigtest.Repo)
	if code == 0 {
		t.Fatalf("moved tag, not pinned: %d %v", code, evs)
	}
}

// The catalog names the signer to expect; the image signature is checked
// again, so a catalog that names the wrong signer installs nothing.
func TestCheckImageBootablesChecksTheImage(t *testing.T) {
	ca, reg, d := fakeCustomRegistry(t)
	reg.Attach(d, ca.Signature(t, imagesigtest.GoodCert(), d))
	fakeBootables(t, ca, bootablestest.Entry(listingOwner, listingID, listingImage, "latest", d, keyless("someone/else")))
	code, evs := call(t, "check-image", "--bootables", listingSpec)
	if e := last(evs); code != protocol.ExitFailure || e["kind"] != "signature" || e["reason"] != "other-signer" || e["signedBy"] != "someone/else" {
		t.Fatalf("%d %v", code, evs)
	}
}

func TestCheckImageBootablesKeySigned(t *testing.T) {
	ca, reg, d := fakeCustomRegistry(t) // the image is signed with a key, the catalog through ca
	key := imagesigtest.NewKeyPair(t)
	fakeKeyServer(t, map[string][]byte{keyFile: key.PEM(t)})
	payload := imagesigtest.Payload(listingImage, d)
	reg.AttachClassic(d, payload, key.Sign(t, payload))
	signer := map[string]any{"key": imagesigtest.Repo + "@main:cosign.pub", "keySha256": key.SHA256(t)}
	fakeBootables(t, ca, bootablestest.Entry(listingOwner, listingID, listingImage, "latest", d, signer))

	code, evs := call(t, "check-image", "--bootables", listingSpec)
	if s := last(evs); code != 0 || s["event"] != "signature" || s["method"] != "key" || s["keySha256"] != key.SHA256(t) {
		t.Fatalf("%d %v", code, evs)
	}
}

func TestBootablesRefusals(t *testing.T) {
	ca, reg, d := fakeCustomRegistry(t)
	reg.Attach(d, ca.Signature(t, imagesigtest.GoodCert(), d))
	good := bootablestest.Entry(listingOwner, listingID, listingImage, "latest", d, keyless(imagesigtest.Repo))
	hidden := bootablestest.Entry(listingOwner, "hidden-os", listingImage, "latest", d, keyless(imagesigtest.Repo))
	hidden["hidden"] = true
	failed := bootablestest.Entry(listingOwner, "failed-os", listingImage, "latest", d, keyless(imagesigtest.Repo))
	failed["check"] = map[string]any{"ok": false}
	unsigned := bootablestest.Entry(listingOwner, "unsigned-os", listingImage, "latest", d, nil)
	site := fakeBootables(t, ca, good, hidden, failed, unsigned)

	for listing, reason := range map[string]string{
		listingOwner + "/other-os":    bootables.ReasonUnknown,
		listingOwner + "/hidden-os":   bootables.ReasonHidden,
		listingOwner + "/failed-os":   bootables.ReasonCheckFailed,
		listingOwner + "/unsigned-os": bootables.ReasonNotOffered,
	} {
		for _, cmd := range []string{"check-image", "build"} {
			code, evs := call(t, cmd, "--bootables", listing, "--out", filepath.Join(t.TempDir(), "x.iso"))
			if cmd == "check-image" {
				code, evs = call(t, cmd, "--bootables", listing)
			}
			e := last(evs)
			if code != protocol.ExitUsage || e["kind"] != "usage" || e["reason"] != reason || e["listing"] != listing ||
				eventNamed(evs, "bootables") != nil || eventNamed(evs, "signature") != nil {
				t.Errorf("%s %s: %d %v", cmd, listing, code, evs)
			}
		}
	}

	// A catalog that is not the one Bootables signed: nothing from it is used.
	signed := site.Catalog
	site.Catalog = []byte(strings.Replace(string(signed), `"hidden":true`, `"hidden":false`, 1))
	code, evs := call(t, "check-image", "--bootables", listingOwner+"/hidden-os")
	if e := last(evs); code != protocol.ExitFailure || e["kind"] != "signature" || e["reason"] != "catalog" || eventNamed(evs, "bootables") != nil {
		t.Fatalf("tampered catalog: %d %v", code, evs)
	}
	site.Catalog = signed
	other := bootablestest.PublishCert()
	other.Identity = strings.Replace(other.Identity, "publish.yml", "pr.yml", 1)
	site.Bundle = bootablestest.Sign(t, ca, other, signed)
	code, evs = call(t, "check-image", "--bootables", listingSpec)
	if e := last(evs); code != protocol.ExitFailure || e["kind"] != "signature" || e["reason"] != "catalog" {
		t.Fatalf("bundle from another workflow: %d %v", code, evs)
	}
	site.Bundle = nil
	site.Catalog = nil
	code, evs = call(t, "check-image", "--bootables", listingSpec)
	if e := last(evs); code != protocol.ExitFailure || e["kind"] != "signature" {
		t.Fatalf("empty files: %d %v", code, evs)
	}

	saved := bootablesFetcher
	t.Cleanup(func() { bootablesFetcher = saved })
	bootablesFetcher = func() bootables.Fetcher {
		f := site.Fetcher("x")
		f.CatalogURL += ".missing"
		return f
	}
	code, evs = call(t, "check-image", "--bootables", listingSpec)
	if e := last(evs); code != protocol.ExitFailure || e["kind"] != "network" {
		t.Fatalf("no catalog: %d %v", code, evs)
	}
}

func TestBootablesUsageErrors(t *testing.T) {
	for _, args := range [][]string{
		{"check-image", "--bootables", "bazzite"},
		{"check-image", "--bootables", "ublue-os/Bazzite"},
		{"check-image", "--bootables", "ghcr.io/ublue-os/bazzite"},
		{"check-image", "--bootables", "https://tuna-os.github.io/bootables/ublue-os/bazzite"},
		{"check-image", "--bootables", "ublue-os/bazzite", "--image", customRef},
		{"check-image", "--bootables", "ublue-os/bazzite", "--signed-by", "a/b"},
		{"check-image", "--bootables", "ublue-os/bazzite", "--signed-by-key", "a/b@main:cosign.pub", "--key-sha256", strings.Repeat("a", 64)},
		{"build", "--bootables", "ublue-os/bazzite"},
		{"build", "--bootables", "ublue-os/bazzite", "--target", "x", "--out", "x.iso"},
		{"build", "--bootables", "ublue-os/bazzite", "--image", customRef, "--signed-by", "a/b", "--out", "x.iso"},
		{"build", "--bootables", "ublue-os/bazzite", "--signed-by", "a/b", "--out", "x.iso"},
		{"build", "--bootables", "../bazzite", "--out", "x.iso"},
	} {
		code, evs := call(t, args...)
		if e := last(evs); code != protocol.ExitUsage || e["kind"] != "usage" || eventNamed(evs, "bootables") != nil {
			t.Errorf("%v: exit %d events %v", args, code, evs)
		}
	}
}

func TestBuildBootablesPinsTheCatalogDigest(t *testing.T) {
	seen := fakeEngine(t)
	ca, reg, _ := fakeCustomRegistry(t)
	index, amd64 := reg.PushIndex("stable")
	reg.Attach(index, ca.Signature(t, imagesigtest.GoodCert(), index))
	fakeBootables(t, ca, bootablestest.Entry(listingOwner, listingID, listingImage, "stable", index, keyless(imagesigtest.Repo)))
	// The tag moves after the catalog was made.
	reg.PushImage("stable")

	dir := t.TempDir()
	out := filepath.Join(dir, "bootables.iso")
	code, evs := call(t, "build", "--bootables", listingSpec, "--out", out, "--workdir", dir, "--base-url", offline)
	if code != 0 || last(evs)["event"] != "done" || eventNamed(evs, "bootables") == nil {
		t.Fatalf("%d %v", code, evs)
	}
	if s := eventNamed(evs, "signature"); s == nil || s["signedDigest"] != index || s["platformDigest"] != amd64 {
		t.Fatalf("signature event: %v", evs)
	}
	// The installed system follows the tag; the build uses the checked digest.
	req := readStick(t, seen)
	if ri := req.ResolvedInputs; req.Image != listingImage+":stable" || ri.IndexDigest != index || ri.PlatformManifestDigest != amd64 || req.InstallerKit.Name == "" {
		t.Fatalf("request %+v", req)
	}
}

// A listing of a TunaOS image is built as its catalog target, with the target's
// live session, digests and apps. The app's list offers these listings.
func TestBuildBootablesOfATunaOSImageBuildsItsTarget(t *testing.T) {
	seen := fakeEngine(t)
	ca, reg, _ := fakeCustomRegistry(t)
	index, _ := reg.PushIndex("xfce")
	fakeBootables(t, ca, bootablestest.Entry("tuna-os", "flounder-xfce", "ghcr.io/tuna-os/flounder", "xfce", index, keyless("tuna-os/tunaOS")))

	request := func(args ...string) string {
		t.Helper()
		dir := t.TempDir()
		args = append([]string{"build", "--out", filepath.Join(dir, "x.iso"), "--workdir", dir, "--base-url", offline}, args...)
		code, evs := call(t, args...)
		if code != 0 || last(evs)["event"] != "done" {
			t.Fatalf("%v: %d %v", args, code, evs)
		}
		b, err := os.ReadFile(seen)
		if err != nil {
			t.Fatal(err)
		}
		return string(b)
	}
	target := request("--target", "flounder:xfce:linux/amd64")
	if listing := request("--bootables", "tuna-os/flounder-xfce"); listing != target {
		t.Fatalf("the listing built\n%s\nthe target builds\n%s", listing, target)
	}
}

// A listing of a TunaOS image is built as its catalog target, with the target's
// live session, digests and apps. The app's list offers these listings.
func TestBuildBootablesOfATunaOSImageBuildsItsTarget(t *testing.T) {
	seen := fakeEngine(t)
	ca, reg, _ := fakeCustomRegistry(t)
	index, _ := reg.PushIndex("xfce")
	fakeBootables(t, ca, bootablestest.Entry("tuna-os", "flounder-xfce", "ghcr.io/tuna-os/flounder", "xfce", index, keyless("tuna-os/tunaOS")))

	request := func(args ...string) string {
		t.Helper()
		dir := t.TempDir()
		args = append([]string{"build", "--out", filepath.Join(dir, "x.iso"), "--workdir", dir, "--base-url", offline}, args...)
		code, evs := call(t, args...)
		if code != 0 || last(evs)["event"] != "done" {
			t.Fatalf("%v: %d %v", args, code, evs)
		}
		b, err := os.ReadFile(seen)
		if err != nil {
			t.Fatal(err)
		}
		return string(b)
	}
	target := request("--target", "flounder:xfce:linux/amd64")
	if listing := request("--bootables", "tuna-os/flounder-xfce"); listing != target {
		t.Fatalf("the listing built\n%s\nthe target builds\n%s", listing, target)
	}
}
