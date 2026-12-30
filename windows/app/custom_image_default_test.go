package main

import (
	"context"
	"errors"
	"net/http"
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"testing"
)

// listedTestImages is a catalog for tests that need an image which passes
// without a signature.
func listedTestImages() ([]Image, error) {
	return []Image{
		{ID: "listed", ImageRef: testImage, Status: "green"},
		{ID: "yellowfin-gnome", ImageRef: "ghcr.io/tuna-os/yellowfin:gnome", Status: "green"},
	}, nil
}

func brandCatalog() ([]Image, error) { return catalogForBrand(brandFS, brandID) }

func TestDefaultSignerIsTheRepositoryWithTheImagesName(t *testing.T) {
	sources := imageSources{catalog: brandCatalog}
	cfg, err := withDefaultSigner(InstallConfig{ImageRef: testImage}, sources)
	if err != nil || cfg.customImageSigner() != (customImageSigner{SignedBy: testSigner}) {
		t.Fatalf("signer = %+v, err = %v", cfg.customImageSigner(), err)
	}
	for _, given := range []InstallConfig{
		{ImageRef: testImage, SignedBy: "other/repo@testing"},
		{ImageRef: "quay.io/owner/name:latest", SignedByKey: testKeySigner, KeySHA256: testKeySHA256},
		{ImageRef: testImage, KeySHA256: testKeySHA256}, // customImageGate refuses it
	} {
		if got, err := withDefaultSigner(given, sources); err != nil || !reflect.DeepEqual(got, given) {
			t.Errorf("explicit signer changed: %+v, %v", got, err)
		}
	}
}

func TestDefaultSignerRefusesRefsThatNameNoRepository(t *testing.T) {
	for _, ref := range []string{
		"", "name", "quay.io/owner/name:latest", "docker.io/owner/name:latest",
		"ghcr.io/name:latest", "ghcr.io/a/b/c:latest", "ghcr.io/owner/name", "ghcr.io/owner/name:",
		"ghcr.io/owner/name@" + testDigest, "ghcr.io/owner/name:latest@" + testDigest,
		"ghcr.io/owner/..:latest", "ghcr.io.example.com/owner/name:latest",
	} {
		cfg, err := withDefaultSigner(InstallConfig{ImageRef: ref}, imageSources{catalog: brandCatalog})
		if err == nil {
			t.Errorf("%q passed with signer %+v", ref, cfg.customImageSigner())
		}
	}
}

func TestDefaultSignerLeavesTrustedSourcesAlone(t *testing.T) {
	override := t.TempDir()
	if err := os.WriteFile(filepath.Join(override, "images.json"),
		[]byte(`[{"id":"own","imageRef":"quay.io/org/own:1"}]`), 0o600); err != nil {
		t.Fatal(err)
	}
	catalogAt := func(root string) func() ([]Image, error) {
		return func() ([]Image, error) { return policyCatalogAt(root) }
	}
	bundle := func(source string) func() *BundleInfo {
		return func() *BundleInfo { return &BundleInfo{Image: testImage, Source: source} }
	}
	allow := func(entries ...string) func() (ManagedPolicy, error) {
		return func() (ManagedPolicy, error) { return ManagedPolicy{AllowedImages: entries}, nil }
	}
	images, err := brandCatalog()
	if err != nil {
		t.Fatal(err)
	}
	statuses := map[string]bool{}
	for _, img := range images {
		statuses[img.Status] = true
		cfg, err := withDefaultSigner(InstallConfig{ImageRef: img.ImageRef}, imageSources{catalog: catalogAt(t.TempDir())})
		if err != nil || cfg.SignedBy != "" {
			t.Errorf("catalog image %s: signer %q, err %v", img.ImageRef, cfg.SignedBy, err)
		}
	}
	if !statuses["green"] || !statuses["experimental"] {
		t.Fatalf("the catalog has only %v", statuses)
	}
	for _, c := range []struct {
		name    string
		ref     string
		sources imageSources
		signer  string
	}{
		{"images.json", "quay.io/org/own:1", imageSources{catalog: catalogAt(override)}, ""},
		{"shipped bundle", testImage, imageSources{catalog: brandCatalog, bundle: bundle("")}, ""},
		{"AllowedImages", "quay.io/org/own:1", imageSources{catalog: brandCatalog, managed: allow("quay.io/org/own:1")}, ""},
		// These are not a source of trust.
		{"predownload", testImage, imageSources{catalog: brandCatalog, bundle: bundle("predownload")}, testSigner},
		{"no bundle", testImage, imageSources{catalog: brandCatalog, bundle: func() *BundleInfo { return nil }}, testSigner},
		{"another tag", "ghcr.io/tuna-os/yellowfin:other", imageSources{catalog: brandCatalog}, "tuna-os/yellowfin"},
		{"policy without a list", testImage, imageSources{catalog: brandCatalog, managed: allow()}, testSigner},
		{"AllowedImages for another image", testImage, imageSources{catalog: brandCatalog, managed: allow("quay.io/org/own:1")}, testSigner},
	} {
		cfg, err := withDefaultSigner(InstallConfig{ImageRef: c.ref}, c.sources)
		if err != nil || cfg.SignedBy != c.signer {
			t.Errorf("%s: signer %q, err %v, want signer %q", c.name, cfg.SignedBy, err, c.signer)
		}
	}
}

func TestDefaultSignerFailsWhenASourceCannotBeRead(t *testing.T) {
	broken := errors.New("unreadable")
	for name, sources := range map[string]imageSources{
		"catalog": {catalog: func() ([]Image, error) { return nil, broken }},
		"policy":  {catalog: brandCatalog, managed: func() (ManagedPolicy, error) { return ManagedPolicy{}, broken }},
	} {
		if _, err := withDefaultSigner(InstallConfig{ImageRef: testImage}, sources); !errors.Is(err, broken) {
			t.Errorf("%s: err = %v", name, err)
		}
	}
}

// StartInstall takes an unlisted image only with a signer, too.
func TestInstallPolicyNeedsASignerForAnUnlistedImage(t *testing.T) {
	policy := installPolicy{
		support:       supportPolicyFor("beta", Branding{}, false),
		images:        brandCatalog,
		systemInfo:    func() SystemInfo { return SystemInfo{} },
		checkPlatform: func(InstallConfig) error { return nil },
		checkSpace:    func(context.Context, InstallConfig) error { return nil },
		profiles:      func(string, []ProfileAccount) ([]ProfileAccount, error) { return nil, nil },
		policyCatalog: brandCatalog,
	}
	validate := func(ref string) (InstallConfig, error) {
		return policy.validate(context.Background(), InstallConfig{ImageRef: ref, Username: "alice"})
	}
	cfg, err := validate(testImage)
	if err != nil || cfg.SignedBy != testSigner {
		t.Fatalf("unlisted image: signer %q, err %v", cfg.SignedBy, err)
	}
	if again, err := policy.validate(context.Background(), cfg); err != nil || again.SignedBy != testSigner {
		t.Fatalf("second validation: signer %q, err %v", again.SignedBy, err)
	}
	if _, err := validate("quay.io/owner/name:latest"); err == nil {
		t.Error("a quay.io image passed without a signer")
	}
	if cfg, err := validate("ghcr.io/tuna-os/yellowfin:gnome"); err != nil || cfg.SignedBy != "" {
		t.Errorf("listed image: signer %q, err %v", cfg.SignedBy, err)
	}
	policy.bundle = func() *BundleInfo { return &BundleInfo{Image: testImage} }
	if cfg, err := validate(testImage); err != nil || cfg.SignedBy != "" {
		t.Errorf("shipped bundle: signer %q, err %v", cfg.SignedBy, err)
	}
	policy.bundle = nil
	for name, support := range map[string]SupportPolicy{
		"alpha":           supportPolicyFor("alpha", Branding{}, false),
		"hideCustomImage": supportPolicyFor("stable", Branding{HideCustomImage: true}, false),
	} {
		policy.support = support
		if _, err := validate(testImage); err == nil {
			t.Errorf("%s: an unlisted image passed", name)
		}
	}
}

// downloadStepPlatform runs the real download step and only records the
// steps after it.
type downloadStepPlatform struct{ recordingInstallPlatform }

func (p *downloadStepPlatform) steps(ctx context.Context, cfg InstallConfig, emit func(ProgressEvent)) []installPipelineStep {
	steps := productionInstallSteps(ctx, cfg, emit)
	for i := range steps {
		if name := steps[i].name; name != StepInstallerDownloadingYourLinuxSystem {
			steps[i].fn = func() error { p.run = append(p.run, name); return nil }
		}
	}
	return steps
}

// stubHeadlessInstall stands in everything of a plain `install` except its
// gates and the download step.
func stubHeadlessInstall(t *testing.T, support SupportPolicy, check func(string, customImageSigner) (checkedImage, error)) *downloadStepPlatform {
	t.Helper()
	stubManagedPolicy(t, ManagedPolicy{}, nil)
	platform := &downloadStepPlatform{}
	savedSupport, savedCheck, savedEngine := headlessSupportPolicy, runCustomImageCheck, headlessInstallEngine
	savedInfo, savedFree := headlessSystemInfo, storageFreeBytesFn
	t.Cleanup(func() {
		headlessSupportPolicy, runCustomImageCheck, headlessInstallEngine = savedSupport, savedCheck, savedEngine
		headlessSystemInfo, storageFreeBytesFn = savedInfo, savedFree
	})
	headlessSupportPolicy = func() SupportPolicy { return support }
	runCustomImageCheck = func(_ context.Context, ref string, signer customImageSigner) (checkedImage, error) {
		return check(ref, signer)
	}
	headlessInstallEngine = func() *installEngine { return &installEngine{platform: platform} }
	headlessSystemInfo = func() SystemInfo { return SystemInfo{} }
	storageFreeBytesFn = func(string) (uint64, bool) { return 0, false }
	return platform
}

func plainInstall(ref string) int {
	return headlessInstall([]string{"-image", ref, "-username", "user", "-password", "pw"})
}

func TestHeadlessRefusedDefaultSignatureStopsThePipeline(t *testing.T) {
	for _, reason := range []string{"unsigned", "other-signer"} {
		t.Run(reason, func(t *testing.T) {
			var asked []customImageSigner
			platform := stubHeadlessInstall(t, supportPolicyFor("beta", Branding{}, false),
				func(ref string, signer customImageSigner) (checkedImage, error) {
					asked = append(asked, signer)
					return checkedImage{}, &customImageError{Kind: "signature", Message: "refused", Reason: reason}
				})
			var code int
			captureStdout(t, func() { code = plainInstall(testImage) })
			if code != 1 {
				t.Errorf("exit = %d, want 1", code)
			}
			if want := []customImageSigner{{SignedBy: testSigner}}; !reflect.DeepEqual(asked, want) {
				t.Errorf("checked signers = %+v, want %+v", asked, want)
			}
			if want := []string{StepInstallerCheckingYourPC}; !reflect.DeepEqual(platform.run, want) {
				t.Errorf("steps = %v, want %v", platform.run, want)
			}
		})
	}
}

func TestHeadlessRefusesUnlistedImagesBeforeThePipeline(t *testing.T) {
	beta := supportPolicyFor("beta", Branding{}, false)
	for name, c := range map[string]struct {
		support SupportPolicy
		ref     string
	}{
		"quay.io":         {beta, "quay.io/owner/name:latest"},
		"nested path":     {beta, "ghcr.io/a/b/c:latest"},
		"digest":          {beta, "ghcr.io/owner/name@" + testDigest},
		"alpha":           {supportPolicyFor("alpha", Branding{}, false), testImage},
		"hideCustomImage": {supportPolicyFor("stable", Branding{HideCustomImage: true}, false), testImage},
	} {
		t.Run(name, func(t *testing.T) {
			platform := stubHeadlessInstall(t, c.support, func(string, customImageSigner) (checkedImage, error) {
				t.Error("the signature check ran")
				return checkedImage{}, errors.New("unexpected")
			})
			if code := plainInstall(c.ref); code != 2 {
				t.Errorf("exit = %d, want 2", code)
			}
			if platform.prepared || len(platform.run) != 0 {
				t.Errorf("the pipeline started: %v", platform.run)
			}
		})
	}
}

type roundTripFunc func(*http.Request) (*http.Response, error)

func (f roundTripFunc) RoundTrip(r *http.Request) (*http.Response, error) { return f(r) }

// The person reads once, after the check passed, who built the image.
func TestCheckedCustomImageNoticeNamesTheRepositoryOnce(t *testing.T) {
	saved, savedClient := runCustomImageCheck, ociHTTPClient
	t.Cleanup(func() { runCustomImageCheck, ociHTTPClient = saved, savedClient })
	stop := errors.New("no network in this test")
	ociHTTPClient = func() *http.Client {
		return &http.Client{Transport: roundTripFunc(func(*http.Request) (*http.Response, error) { return nil, stop })}
	}
	for _, signer := range []customImageSigner{
		{SignedBy: testSigner}, {SignedByKey: testKeySigner, KeySHA256: testKeySHA256},
	} {
		repository, _ := signer.repository()
		checked, notices := false, 0
		runCustomImageCheck = func(context.Context, string, customImageSigner) (checkedImage, error) {
			checked = true
			return checkedImage{PlatformDigest: testDigest}, nil
		}
		cfg := InstallConfig{ImageRef: testImage, SignedBy: signer.SignedBy, SignedByKey: signer.SignedByKey, KeySHA256: signer.KeySHA256}
		err := preloadAndCheckImage(context.Background(), &cfg, func(e ProgressEvent) {
			if checked && strings.Contains(e.Message, repository) {
				notices++
			}
		})
		if !errors.Is(err, stop) {
			t.Fatalf("err = %v", err)
		}
		if notices != 1 {
			t.Errorf("%s: %d notices after the check, want 1", repository, notices)
		}
	}
}
