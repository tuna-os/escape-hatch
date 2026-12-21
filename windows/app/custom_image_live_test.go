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
	refusals := []struct{ image, signer, reason string }{
		{image, "tuna-os/bst-image-template", "other-signer"},
		{"ghcr.io/tuna-os/bst-image-template:latest", "hanthor/bst-template-test", "other-signer"},
		{"ghcr.io/hanthor/bst-template-test/live-iso:latest", "hanthor/bst-template-test", "unsigned"},
	}
	for _, r := range refusals {
		_, err := helperCheckImage(ctx, r.image, customImageSigner{SignedBy: r.signer})
		var ce *customImageError
		if !errors.As(err, &ce) || ce.Kind != "signature" || ce.Reason != r.reason {
			t.Fatalf("%s signed by %s: err = %v, want a %s refusal", r.image, r.signer, err, r.reason)
		}
		t.Logf("REFUSED %s signed by %s: %s (%s)", r.image, r.signer, ce.Reason, ce.Message)
	}

	signer := customImageSigner{SignedBy: "hanthor/bst-template-test"}
	checked, err := helperCheckImage(ctx, image, signer)
	if err != nil {
		t.Fatalf("check: %v", err)
	}
	t.Logf("CHECKED %s signed by %s: signature %s, platform %s", image, checked.SignedBy, checked.SignedDigest, checked.PlatformDigest)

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
