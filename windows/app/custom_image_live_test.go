package main

import (
	"context"
	"errors"
	"os"
	"path/filepath"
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
