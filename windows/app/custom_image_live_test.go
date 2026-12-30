package main

import (
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"testing"
	"time"
)

// TestCustomImageLive runs the real check and the pinned download against
// ghcr.io (windows-custom-image.yml). It needs the network and a built
// tunaos-media-helper, so it runs only when WOOTC_MEDIA_HELPER names one.
func TestCustomImageLive(t *testing.T) {
	helper := os.Getenv("WOOTC_MEDIA_HELPER")
	if helper == "" {
		t.Skip("WOOTC_MEDIA_HELPER is not set")
	}
	saved := mediaHelperPath
	t.Cleanup(func() { mediaHelperPath = saved })
	mediaHelperPath = func() (string, error) { return helper, nil }
	ctx, cancel := context.WithTimeout(context.Background(), 20*time.Minute)
	defer cancel()

	const image = "ghcr.io/hanthor/bst-template-test:latest"
	const bluefinImage = "ghcr.io/ublue-os/bluefin:stable"
	const bluefinKey = "ublue-os/bluefin@main:cosign.pub"
	const bluefinKeySHA256 = "af78ecfda6eb21c35195af3739341715e9cfc3f2f5911dd9c10b0670547bf6e8"
	const wayblueKey = "wayblueorg/wayblue@live:cosign.pub"
	const wayblueKeySHA256 = "88300bee6d819af7c1ef5914febcbf63c5106abe99c8a89b621bc75545f0f2a0"
	refusals := []struct {
		image  string
		signer customImageSigner
		label  string
		reason string
	}{
		{image, customImageSigner{SignedBy: "tuna-os/bst-image-template"}, "tuna-os/bst-image-template", "other-signer"},
		{"ghcr.io/tuna-os/bst-image-template:latest", customImageSigner{SignedBy: "hanthor/bst-template-test"}, "hanthor/bst-template-test", "other-signer"},
		{"ghcr.io/hanthor/bst-template-test/live-iso:latest", customImageSigner{SignedBy: "hanthor/bst-template-test"}, "hanthor/bst-template-test", "unsigned"},
		{bluefinImage, customImageSigner{SignedByKey: bluefinKey, KeySHA256: wayblueKeySHA256}, bluefinKey, "key-changed"},
		{bluefinImage, customImageSigner{SignedByKey: wayblueKey, KeySHA256: wayblueKeySHA256}, wayblueKey, "other-signer"},
		{"ghcr.io/hanthor/bst-template-test/live-iso:latest", customImageSigner{SignedByKey: bluefinKey, KeySHA256: bluefinKeySHA256}, bluefinKey, "unsigned"},
	}
	for _, r := range refusals {
		_, err := helperCheckImage(ctx, r.image, r.signer)
		var ce *customImageError
		if !errors.As(err, &ce) || ce.Kind != "signature" || ce.Reason != r.reason {
			t.Fatalf("%s signed by %s: err = %v, want a %s refusal", r.image, r.label, err, r.reason)
		}
		t.Logf("REFUSED %s signed by %s: %s (%s)", r.image, r.label, ce.Reason, ce.Kind)
	}

	// No signer flag: the repository with the image's own name must have
	// signed it.
	derived, err := withDefaultSigner(InstallConfig{ImageRef: image}, imageSources{
		catalog: func() ([]Image, error) { return catalogForBrand(brandFS, brandID) },
	})
	if err != nil {
		t.Fatalf("default signer: %v", err)
	}
	signer := derived.customImageSigner()
	if signer != (customImageSigner{SignedBy: "hanthor/bst-template-test"}) {
		t.Fatalf("default signer of %s = %+v", image, signer)
	}
	checked, err := helperCheckImage(ctx, image, signer)
	if err != nil {
		t.Fatalf("check: %v", err)
	}
	t.Logf("CHECKED %s signed by %s: signature %s, platform %s", image, checked.SignedBy, checked.SignedDigest, checked.PlatformDigest)

	keySigner := customImageSigner{SignedByKey: bluefinKey, KeySHA256: bluefinKeySHA256}
	keyChecked, err := helperCheckImage(ctx, bluefinImage, keySigner)
	if err != nil {
		t.Fatalf("check key-signed Bluefin: %v", err)
	}
	t.Logf("CHECKED %s signed by %s (sha256 %s), signature %s, platform %s",
		bluefinImage, keySigner.SignedByKey, keySigner.KeySHA256, keyChecked.SignedDigest, keyChecked.PlatformDigest)

	dir := t.TempDir()
	if err := stageImageBundleAt(ctx, dir, image, checked.PlatformDigest, signer, nil); err != nil {
		t.Fatalf("stage: %v", err)
	}
	b := readBundleInfoAt(dir)
	if b == nil || b.Image != image || b.Digest != checked.PlatformDigest || b.SignedBy != "hanthor/bst-template-test" {
		t.Fatalf("bundle.json = %+v", b)
	}
	if _, err := inspectOCIBundle(filepath.Join(dir, "oci")); err != nil {
		t.Fatalf("the staged layout does not read back: %v", err)
	}
	t.Logf("STAGED %s at %s (%d bytes), signedBy %s", b.Image, b.Digest, b.StoreBytes, b.SignedBy)
}

// TestCatalogImageLive runs the check of the installer's own catalog (#939)
// against the live Bootables catalog and ghcr.io.
func TestCatalogImageLive(t *testing.T) {
	helper := os.Getenv("WOOTC_MEDIA_HELPER")
	if helper == "" {
		t.Skip("WOOTC_MEDIA_HELPER is not set")
	}
	saved := mediaHelperPath
	t.Cleanup(func() { mediaHelperPath = saved })
	mediaHelperPath = func() (string, error) { return helper, nil }
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Minute)
	defer cancel()

	// One image with a key, one without, and one signed from another branch.
	for _, ref := range []string{"ghcr.io/ublue-os/bluefin:stable", "ghcr.io/tuna-os/yellowfin:gnome", "ghcr.io/projectbluefin/dakota:stable"} {
		img, err := listedInstallerImage(ref)
		if err != nil || img == nil {
			t.Fatalf("%s is not in the catalog: %v", ref, err)
		}
		checked, signer, err := checkCatalogImage(ctx, *img)
		if err != nil {
			t.Errorf("%s: %v", ref, err)
			continue
		}
		t.Logf("CHECKED catalog image %s signed by %s%s: platform %s", ref, signer.SignedBy, signer.SignedByKey, checked.PlatformDigest)
	}

	// The listing of another image never vouches for this one.
	if _, _, err := helperCheckListing(ctx, "ghcr.io/ublue-os/bluefin:stable", "tuna-os/yellowfin-gnome"); err == nil {
		t.Error("the listing of another image passed")
	}
	unlisted := Image{Name: "Unlisted", ImageRef: "ghcr.io/hanthor/bst-template-test/live-iso:latest"}
	if _, _, err := checkCatalogImage(ctx, unlisted); !errors.Is(err, errNoListing) {
		t.Errorf("an image without a listing: err = %v", err)
	} else {
		t.Logf("REFUSED catalog image without a listing: %v", err)
	}
}

// TestCatalogRefusalLive runs a plain `install` of a catalog image through the
// engine with the check on, when Bootables names a signer that did not sign the
// image, and when the image has no signature (#939). The real Bootables catalog
// has no such listing, so WOOTC_STAND_IN_HELPER names the helper's test binary,
// which reads another catalog (helper/cmd/tunaos-media-helper/standin_test.go).
// The images, their signatures and the key files are the real ones. The steps
// after the download step are only recorded.
func TestCatalogRefusalLive(t *testing.T) {
	helper := os.Getenv("WOOTC_STAND_IN_HELPER")
	if helper == "" {
		t.Skip("WOOTC_STAND_IN_HELPER is not set")
	}
	if _, err := os.Lstat(bundleDir()); !os.IsNotExist(err) {
		t.Fatalf("%s must not exist before this test: %v", bundleDir(), err)
	}
	savedPath, savedCatalog := mediaHelperPath, embeddedCatalog
	t.Cleanup(func() { mediaHelperPath, embeddedCatalog = savedPath, savedCatalog })
	mediaHelperPath = func() (string, error) { return helper, nil }

	const bluefin, unsigned = "ghcr.io/ublue-os/bluefin", "ghcr.io/hanthor/bst-template-test/live-iso"
	key := func(spec, hash string) map[string]string { return map[string]string{"key": spec, "keySha256": hash} }
	bluefinKey := key("ublue-os/bluefin@main:cosign.pub", "af78ecfda6eb21c35195af3739341715e9cfc3f2f5911dd9c10b0670547bf6e8")
	wayblueKey := key("wayblueorg/wayblue@live:cosign.pub", "88300bee6d819af7c1ef5914febcbf63c5106abe99c8a89b621bc75545f0f2a0")
	embeddedCatalog = append(append([]Image(nil), savedCatalog...), Image{ID: "unsigned", Name: "Unsigned", ImageRef: unsigned + ":latest", Status: "green"})

	for _, c := range []struct {
		name, image, tag string
		signer           map[string]string
		reason           string // "" passes the check
	}{
		{"right signer", bluefin, "stable", bluefinKey, ""},
		{"wrong signer", bluefin, "stable", wayblueKey, "other-signer"},
		{"unsigned", unsigned, "latest", bluefinKey, "unsigned"},
	} {
		t.Run(c.name, func(t *testing.T) {
			listing := map[string]any{"owner": "test", "id": "listing", "image": c.image, "tag": c.tag, "signer": c.signer}
			env, err := json.Marshal([]any{listing})
			if err != nil {
				t.Fatal(err)
			}
			t.Setenv("STAND_IN_BOOTABLES", string(env))
			hint, err := json.Marshal(map[string]any{"entries": []any{listing}})
			if err != nil {
				t.Fatal(err)
			}
			stubBootablesCatalog(t, http.StatusOK, string(hint), nil)
			platform := stubHeadlessInstall(t, supportPolicyFor("beta", Branding{}, false),
				func(string, customImageSigner) (checkedImage, error) {
					t.Error("checked as a custom image")
					return checkedImage{}, errors.New("unexpected")
				})
			savedCheck, savedClient := runCatalogImageCheck, ociHTTPClient
			t.Cleanup(func() { runCatalogImageCheck, ociHTTPClient = savedCheck, savedClient })
			var checks int
			var checkErr error
			var passed checkedImage
			runCatalogImageCheck = func(ctx context.Context, img Image) (checkedImage, customImageSigner, error) {
				checks++
				var signer customImageSigner
				passed, signer, checkErr = savedCheck(ctx, img)
				return passed, signer, checkErr
			}
			// The download would start here: it must not after a refusal.
			downloads := 0
			ociHTTPClient = func() *http.Client {
				return &http.Client{Transport: roundTripFunc(func(*http.Request) (*http.Response, error) {
					if checks > 0 {
						downloads++
					}
					return nil, errors.New("the test stops the download")
				})}
			}
			var code int
			captureStdout(t, func() { code = plainInstall(c.image + ":" + c.tag) })
			if code != 1 || checks != 1 {
				t.Fatalf("exit = %d after %d checks", code, checks)
			}
			if want := []string{StepInstallerCheckingYourPC}; !reflect.DeepEqual(platform.run, want) {
				t.Errorf("steps = %v, want %v", platform.run, want)
			}
			if c.reason == "" {
				if checkErr != nil || downloads == 0 {
					t.Fatalf("the right signer: err = %v, %d download requests", checkErr, downloads)
				}
				t.Logf("CHECKED catalog image %s:%s with its right signer: %s, then the download starts", c.image, c.tag, passed.PlatformDigest)
				return
			}
			var refusal *customImageError
			if !errors.As(checkErr, &refusal) || refusal.Kind != "signature" || refusal.Reason != c.reason {
				t.Fatalf("err = %v, want a %s refusal", checkErr, c.reason)
			}
			if _, err := os.Lstat(bundleDir()); downloads != 0 || !os.IsNotExist(err) {
				t.Errorf("after the refusal: %d download requests, bundle folder: %v", downloads, err)
			}
			t.Logf("REFUSED catalog image %s:%s (%s) before the download and every later step: %s", c.image, c.tag, c.reason, strings.TrimSpace(checkErr.Error()))
		})
	}
}
