//go:build !windows

package main

import (
	"context"
	"errors"
	"io"
	"net/http"
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"testing"
)

func freshStateDir(t *testing.T) {
	t.Helper()
	saved := devStateDir
	t.Cleanup(func() { devStateDir = saved })
	devStateDir = t.TempDir()
}

// A plain install, an AllowedImages policy and WOOTC_PRELOAD=0 all reach the
// check, and a refusal stops before the first change and before a download.
func TestARefusedCatalogImageStopsThePipeline(t *testing.T) {
	for _, reason := range []string{"unsigned", "other-signer"} {
		for name, policy := range map[string]ManagedPolicy{
			"no policy":     {},
			"AllowedImages": {AllowedImages: []string{catalogTestImage}},
		} {
			t.Run(reason+" "+name, func(t *testing.T) {
				freshStateDir(t)
				t.Setenv("WOOTC_PRELOAD", "0")
				platform := stubHeadlessInstall(t, supportPolicyFor("alpha", Branding{}, false),
					func(string, customImageSigner) (checkedImage, error) {
						t.Error("checked as a custom image")
						return checkedImage{}, errors.New("unexpected")
					})
				stubManagedPolicy(t, policy, nil)
				savedClient := ociHTTPClient
				t.Cleanup(func() { ociHTTPClient = savedClient })
				downloading := false
				ociHTTPClient = func() *http.Client {
					return &http.Client{Transport: roundTripFunc(func(r *http.Request) (*http.Response, error) {
						downloading = downloading || strings.Contains(r.URL.Path, "/blobs/")
						return nil, errors.New("no network in this test")
					})}
				}
				var asked []string
				stubCatalogCheck(t, func(img Image) (checkedImage, customImageSigner, error) {
					asked = append(asked, img.ImageRef)
					return checkedImage{}, customImageSigner{}, catalogRefusal(img, &customImageError{Kind: "signature", Reason: reason, Message: "refused"})
				})
				var code int
				captureStdout(t, func() { code = plainInstall(catalogTestImage) })
				if code != 1 || !reflect.DeepEqual(asked, []string{catalogTestImage}) {
					t.Errorf("exit = %d, checked %v", code, asked)
				}
				if want := []string{StepInstallerCheckingYourPC}; !reflect.DeepEqual(platform.run, want) {
					t.Errorf("steps = %v, want %v", platform.run, want)
				}
				if downloading {
					t.Error("the image was downloaded")
				}
			})
		}
	}
}

// The engine downloads the digest that passed, and the deployer may install
// only that download, also after Repair boot.
func TestACheckedCatalogImageIsPinned(t *testing.T) {
	freshStateDir(t)
	t.Setenv("WOOTC_PRELOAD", "0")
	stubCatalogCheck(t, func(Image) (checkedImage, customImageSigner, error) {
		return checkedImage{PlatformDigest: testDigest}, customImageSigner{SignedBy: "ublue-os/bluefin@main"}, nil
	})
	stop := errors.New("stop at the manifest")
	savedClient := ociHTTPClient
	t.Cleanup(func() { ociHTTPClient = savedClient })
	var manifests []string
	ociHTTPClient = func() *http.Client {
		return &http.Client{Transport: roundTripFunc(func(r *http.Request) (*http.Response, error) {
			if _, ref, ok := strings.Cut(r.URL.Path, "/manifests/"); ok {
				manifests = append(manifests, ref)
				return nil, stop
			}
			return &http.Response{StatusCode: http.StatusOK, Body: io.NopCloser(strings.NewReader(`{"token":"t"}`)), Header: http.Header{}}, nil
		})}
	}
	cfg := InstallConfig{ImageRef: catalogTestImage, Encryption: "none"}
	if err := preloadAndCheckImage(context.Background(), &cfg, func(ProgressEvent) {}); !errors.Is(err, stop) {
		t.Fatalf("err = %v", err)
	}
	if len(manifests) == 0 {
		t.Fatal("nothing was downloaded")
	}
	for _, ref := range manifests {
		if ref != testDigest {
			t.Errorf("asked for %q, not the checked digest", ref)
		}
	}
	if requireBundleCmdline(cfg) == "" {
		t.Error("the deployer may download the image again")
	}
	repaired, err := repairConfigFromArmed(ArmedState{ImageRef: cfg.ImageRef, BootParams: armedBootParams(cfg)})
	if err != nil || requireBundleCmdline(repaired) != requireBundleCmdline(cfg) {
		t.Errorf("after Repair boot: %q, %v", requireBundleCmdline(repaired), err)
	}
}

// Only an image that the installer itself brought skips the check, and then the
// deployer must not replace it from the network.
func TestTheImageOfAnOfflineInstallerNeedsNoCheck(t *testing.T) {
	for name, c := range map[string]struct {
		info    BundleInfo
		payload string
		checked bool
	}{
		"shipped":       {BundleInfo{Image: catalogTestImage}, "oci/blobs/sha256", false},
		"predownload":   {BundleInfo{Image: catalogTestImage, Source: "predownload"}, "oci/blobs/sha256", true},
		"another image": {BundleInfo{Image: testImage}, "oci/blobs/sha256", true},
		"no blobs":      {BundleInfo{Image: catalogTestImage}, "oci", true},
		"legacy store":  {BundleInfo{Image: catalogTestImage}, "store", true},
	} {
		t.Run(name, func(t *testing.T) {
			freshStateDir(t)
			t.Setenv("WOOTC_PRELOAD", "0")
			if err := os.MkdirAll(filepath.Join(bundleDir(), filepath.FromSlash(c.payload)), 0o755); err != nil {
				t.Fatal(err)
			}
			if strings.HasPrefix(c.payload, "oci") {
				if err := os.WriteFile(filepath.Join(bundleDir(), "oci", "index.json"), []byte(`{}`), 0o644); err != nil {
					t.Fatal(err)
				}
			}
			if err := writeBundleInfoAt(bundleDir(), c.info); err != nil {
				t.Fatal(err)
			}
			checked, stop := false, errors.New("stop")
			stubCatalogCheck(t, func(Image) (checkedImage, customImageSigner, error) {
				checked = true
				return checkedImage{}, customImageSigner{}, stop
			})
			cfg := InstallConfig{ImageRef: catalogTestImage}
			err := preloadAndCheckImage(context.Background(), &cfg, func(ProgressEvent) {})
			if checked != c.checked || errors.Is(err, stop) != c.checked {
				t.Errorf("checked = %v, err = %v, want checked %v", checked, err, c.checked)
			}
			if !c.checked && requireBundleCmdline(cfg) == "" {
				t.Error("the deployer may download the image again")
			}
		})
	}
}

// An image that only the organization names has no listing to check against.
func TestAnImageOutsideTheCatalogIsNotCheckedAsOne(t *testing.T) {
	freshStateDir(t)
	t.Setenv("WOOTC_PRELOAD", "0")
	stubCatalogCheck(t, func(Image) (checkedImage, customImageSigner, error) {
		t.Error("the catalog check ran")
		return checkedImage{}, customImageSigner{}, errors.New("unexpected")
	})
	cfg := InstallConfig{ImageRef: "quay.io/org/own:1"}
	if err := preloadAndCheckImage(context.Background(), &cfg, func(ProgressEvent) {}); err != nil || requireBundleCmdline(cfg) != "" {
		t.Errorf("err = %v, cmdline %q", err, requireBundleCmdline(cfg))
	}
}
