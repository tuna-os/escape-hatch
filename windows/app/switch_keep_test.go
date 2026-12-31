package main

import (
	"context"
	"strings"
	"testing"
)

const switchKeepArg = "wootc.switch=keep"

// deployerMenus is what setupESP writes for each bootloader chain.
func deployerMenus(t *testing.T, cfg InstallConfig) (grub, entry string) {
	t.Helper()
	grub, err := signedChainMenu(cfg)
	if err != nil {
		t.Fatal(err)
	}
	entry, err = systemdBootEntry(cfg)
	if err != nil {
		t.Fatal(err)
	}
	return grub, entry
}

func TestSwitchKeepIsOffByDefault(t *testing.T) {
	grub, entry := deployerMenus(t, InstallConfig{ImageRef: "IMG"})
	if strings.Contains(grub+entry, "wootc.switch") {
		t.Errorf("a menu has the option:\n%s\n%s", grub, entry)
	}
}

func TestSwitchKeepReachesBothDeployerMenus(t *testing.T) {
	grub, entry := deployerMenus(t, InstallConfig{ImageRef: "IMG", SwitchKeep: true})
	if got := strings.Count(grub, switchKeepArg); got != 2 {
		t.Errorf("GRUB menu has %d of 2 entries with the option:\n%s", got, grub)
	}
	if !strings.Contains(entry, switchKeepArg) {
		t.Errorf("loader entry lacks the option:\n%s", entry)
	}
}

// configRecordingPlatform records the config that the engine got, and stands
// in every step.
type configRecordingPlatform struct {
	recordingInstallPlatform
	got []InstallConfig
}

func (p *configRecordingPlatform) steps(ctx context.Context, cfg InstallConfig, emit func(ProgressEvent)) []installPipelineStep {
	p.got = append(p.got, cfg)
	steps := productionInstallSteps(ctx, cfg, emit)
	for i := range steps {
		steps[i].fn = func() error { return nil }
	}
	return steps
}

func TestHeadlessSwitchKeepFlagReachesTheEngine(t *testing.T) {
	for _, want := range []bool{false, true} {
		stubHeadlessInstall(t, supportPolicyFor("beta", Branding{}, false), nil)
		platform := &configRecordingPlatform{}
		headlessInstallEngine = func() *installEngine { return &installEngine{platform: platform} }
		args := []string{"-image", testImage, "-username", "user", "-password", "pw"}
		if want {
			args = append(args, "-switch-keep")
		}
		var code int
		captureStdout(t, func() { code = headlessInstall(args) })
		if code != 0 || len(platform.got) != 1 {
			t.Fatalf("%v: exit = %d, engine runs = %d", args, code, len(platform.got))
		}
		if got := platform.got[0].SwitchKeep; got != want {
			t.Errorf("%v: SwitchKeep = %v, want %v", args, got, want)
		}
	}
}

func TestSwitchKeepSurvivesRepairBoot(t *testing.T) {
	armed, _ := armedRoundTrip(t, InstallConfig{ImageRef: "ghcr.io/tuna-os/yellowfin:gnome", SwitchKeep: true})
	got, err := repairConfigFromArmed(armed)
	if err != nil {
		t.Fatal(err)
	}
	if !got.SwitchKeep {
		t.Error("repair dropped the switch mode")
	}
}

func TestSwitchKeepIsNotANativeAppOption(t *testing.T) {
	// A complete plan, so that the added key is the only reason to refuse it.
	if _, err := decodeNativeInstallPlan([]byte(nativeInstallPlanFixture)); err != nil {
		t.Fatal(err)
	}
	plan := strings.TrimSuffix(nativeInstallPlanFixture, "}") + `,"switchKeep":true}`
	if _, err := decodeNativeInstallPlan([]byte(plan)); err == nil {
		t.Error("the app's install plan accepted switchKeep")
	}
}
