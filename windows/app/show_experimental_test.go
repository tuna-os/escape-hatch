package main

import (
	"context"
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// "Show experimental" (#313): on the alpha channel the native configuration
// lists the brand's untested images too, never admitted, each marked so a
// person can opt into it.
func TestShowExperimentalListsUntestedImagesWithoutAdmittingThem(t *testing.T) {
	t.Setenv("WOOTC_CHANNEL", "")
	t.Setenv("WOOTC_E2E_DRIVE", "")
	stubManagedPolicy(t, ManagedPolicy{}, nil)
	snapshot, err := readNativeConfiguration(context.Background(), []string{filepath.Join(t.TempDir(), "missing")}, "", false, func(string) error { return nil })
	if err != nil {
		t.Fatal(err)
	}
	if snapshot.Policy.ExperimentalImages {
		t.Fatal("the alpha channel offered untested images without an opt-in")
	}
	untested := 0
	for _, image := range snapshot.Images {
		switch {
		case image.Image.Status == "green":
			if !image.Admitted || image.Experimental {
				t.Fatalf("a tested image needs an opt-in: %+v", image)
			}
		default:
			untested++
			if image.Admitted || !image.Experimental || image.AdmissionBlockedReason != experimentalImageReason {
				t.Fatalf("an untested image was admitted or not marked: %+v", image)
			}
		}
	}
	if untested == 0 {
		t.Skip("this brand's catalog has no untested images")
	}
}

// A channel that already offers untested images, an organization's image
// list and a trusted images.json offer no opt-in.
func TestShowExperimentalIsNotOfferedWhereTheChannelOrPolicyDecides(t *testing.T) {
	t.Setenv("WOOTC_E2E_DRIVE", "")
	read := func(t *testing.T, roots ...string) NativeConfigurationSnapshot {
		t.Helper()
		if len(roots) == 0 {
			roots = []string{filepath.Join(t.TempDir(), "missing")}
		}
		snapshot, err := readNativeConfiguration(context.Background(), roots, "", false, func(string) error { return nil })
		if err != nil {
			t.Fatal(err)
		}
		return snapshot
	}
	none := func(t *testing.T, snapshot NativeConfigurationSnapshot) {
		t.Helper()
		for _, image := range snapshot.Images {
			if image.Experimental {
				t.Fatalf("opt-in offered: %+v", image)
			}
		}
	}
	t.Run("beta", func(t *testing.T) {
		t.Setenv("WOOTC_CHANNEL", "beta")
		stubManagedPolicy(t, ManagedPolicy{}, nil)
		none(t, read(t))
	})
	t.Run("organization-list", func(t *testing.T) {
		t.Setenv("WOOTC_CHANNEL", "")
		stubManagedPolicy(t, ManagedPolicy{imagesListed: true}, nil)
		none(t, read(t))
	})
	t.Run("trusted-catalogue", func(t *testing.T) {
		t.Setenv("WOOTC_CHANNEL", "")
		stubManagedPolicy(t, ManagedPolicy{}, nil)
		root := t.TempDir()
		nativeConfigurationFile(t, root, "images.json", nativeConfigurationExperimental)
		none(t, read(t, root))
	})
}

func TestShowExperimentalBindsOnlyAnOptedInPlan(t *testing.T) {
	snapshot := nativeInstallSnapshot()
	snapshot.Images = append(snapshot.Images, NativeConfigurationImage{Image: Image{ImageRef: "ghcr.io/tuna-os/untested:gnome"},
		AdmissionBlockedReason: experimentalImageReason, Experimental: true})
	plan := InstallConfig{ImageRef: "ghcr.io/tuna-os/untested:gnome", StorageDrive: "D", DiskSizeGB: 40}
	if _, err := bindNativeInstallPlan(snapshot, plan); err == nil {
		t.Fatal("an untested image was bound without the opt-in")
	}
	plan.AllowExperimental = true
	if binding, err := bindNativeInstallPlan(snapshot, plan); err != nil || binding.imageRef != plan.ImageRef {
		t.Fatalf("the opted-in plan was refused: %v", err)
	}
	// The opt-in is for untested images, not for one refused for another reason.
	plan.ImageRef = "ghcr.io/tuna-os/experimental:gnome"
	if _, err := bindNativeInstallPlan(snapshot, plan); err == nil {
		t.Fatal("the opt-in admitted an image refused for another reason")
	}
}

func TestShowExperimentalGateTakesOnlyTheBrandsUntestedImages(t *testing.T) {
	tested := []Image{{ID: "tested", ImageRef: "ghcr.io/tuna-os/tested:gnome", Status: "green"}}
	untested := []Image{{ID: "untested", ImageRef: "ghcr.io/tuna-os/untested:gnome", Status: "experimental"}}
	policy := installPolicy{
		support:     SupportPolicy{Channel: "alpha", BitLockerSupported: true},
		images:      func() ([]Image, error) { return tested, nil },
		optInImages: func() ([]Image, error) { return untested, nil },
		systemInfo:  func() SystemInfo { return SystemInfo{} },
	}
	cases := []struct {
		name  string
		cfg   InstallConfig
		allow bool
	}{
		{"tested", InstallConfig{ImageRef: "ghcr.io/tuna-os/tested:gnome"}, true},
		{"untested-without-opt-in", InstallConfig{ImageRef: "ghcr.io/tuna-os/untested:gnome"}, false},
		{"untested-with-opt-in", InstallConfig{ImageRef: "ghcr.io/tuna-os/untested:gnome", AllowExperimental: true}, true},
		{"custom-with-opt-in", InstallConfig{ImageRef: "ghcr.io/example/custom:latest", AllowExperimental: true}, false},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			if err := policy.gateScenario(c.cfg); (err == nil) != c.allow {
				t.Fatalf("gate = %v, want allowed %v", err, c.allow)
			}
		})
	}
	if len(tested) != 1 {
		t.Fatal("the gate changed the tested catalogue")
	}
	policy.optInImages = nil
	if err := policy.gateScenario(InstallConfig{ImageRef: "ghcr.io/tuna-os/untested:gnome", AllowExperimental: true}); err == nil {
		t.Fatal("an engine with no opt-in list admitted an untested image")
	}
}

// The engine's own opt-in list: only untested entries of the brand's
// catalog, and none on a channel that already offers them.
func TestShowExperimentalEngineListIsTheBrandsUntestedEntries(t *testing.T) {
	t.Setenv("WOOTC_E2E_DRIVE", "")
	stubManagedPolicy(t, ManagedPolicy{}, nil)
	t.Setenv("WOOTC_CHANNEL", "alpha")
	images, err := experimentalImagesAt(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	for _, image := range images {
		if image.Status == "green" {
			t.Fatalf("a tested image is in the opt-in list: %+v", image)
		}
	}
	t.Setenv("WOOTC_CHANNEL", "beta")
	if images, err := experimentalImagesAt(t.TempDir()); err != nil || len(images) != 0 {
		t.Fatalf("beta listed an opt-in: %v %v", images, err)
	}
	t.Setenv("WOOTC_CHANNEL", "alpha")
	stubManagedPolicy(t, ManagedPolicy{imagesListed: true}, nil)
	if images, err := experimentalImagesAt(t.TempDir()); err != nil || len(images) != 0 {
		t.Fatalf("an organization's image list allowed an opt-in: %v %v", images, err)
	}
}

// The opt-in crosses the native protocol (#605). The fixture is the request
// the shell sends: InstallSessionProtocolTests.cs compares its own bytes with it.
func TestShowExperimentalOptInCrossesTheNativeProtocol(t *testing.T) {
	wire, err := os.ReadFile("../tests/unit/fixtures/native-install-plan/experimental.json")
	if err != nil {
		t.Fatal(err)
	}
	var received []InstallConfig
	authority := &fakeNativeInstallAuthority{intent: "0123456789abcdef0123456789abcdef"}
	server := nativeInstallTestServer(t, grantingPrepare(authority, &received), nil)
	if _, failure := server.dispatch(context.Background(), jsonrpcRequest{Method: "PrepareNativeInstall", Params: wire}); failure != nil {
		t.Fatalf("the engine refused the shell's opted-in plan: %+v", failure)
	}
	if len(received) != 1 || !received[0].AllowExperimental || received[0].ImageRef != "ghcr.io/tuna-os/untested:gnome" {
		t.Fatalf("the opt-in did not reach the plan check: %+v", received)
	}

	plan, err := decodeNativeInstallPlan(json.RawMessage(nativeInstallPlanFixture))
	if err != nil || plan.AllowExperimental {
		t.Fatalf("a plan without the opt-in: %v %v", plan.AllowExperimental, err)
	}
	for _, bad := range []string{`null`, `"true"`, `true,"allowExperimental":true`} {
		raw := strings.TrimSuffix(nativeInstallPlanFixture, "}") + `,"allowExperimental":` + bad + `}`
		if _, err := decodeNativeInstallPlan(json.RawMessage(raw)); err == nil {
			t.Errorf("accepted allowExperimental: %s", bad)
		}
	}
}
