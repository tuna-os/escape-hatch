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

func TestSwitchKeepIsAnOptionalKeyOfTheNativePlan(t *testing.T) {
	plan, err := decodeNativeInstallPlan([]byte(nativeInstallPlanFixture))
	if err != nil || plan.SwitchKeep {
		t.Fatalf("plan without the key: SwitchKeep=%v err=%v", plan.SwitchKeep, err)
	}
	with := strings.TrimSuffix(nativeInstallPlanFixture, "}") + `,"switchKeep":true}`
	plan, err = decodeNativeInstallPlan([]byte(with))
	if err != nil || !plan.SwitchKeep {
		t.Fatalf("plan with the key: SwitchKeep=%v err=%v", plan.SwitchKeep, err)
	}
}

func TestSwitchKeepIsOfferedOnlyInDriveMode(t *testing.T) {
	for _, channel := range []string{"alpha", "beta", "stable"} {
		for _, drive := range []bool{false, true} {
			if got := supportPolicyFor(channel, Branding{}, drive).SwitchKeepOffered; got != drive {
				t.Errorf("%s (drive mode %v): SwitchKeepOffered = %v", channel, drive, got)
			}
		}
	}
}

func TestSwitchKeepPlanRefusals(t *testing.T) {
	var si SystemInfo
	policy := installPolicy{
		policyCatalog: listedTestImages,
		support:       supportPolicyFor("beta", Branding{}, true),
		systemInfo:    func() SystemInfo { return si },
		checkPlatform: func(InstallConfig) error { return nil },
		checkSpace:    func(context.Context, InstallConfig) error { return nil },
		checkRoom:     func(context.Context, InstallConfig) error { return nil },
		profiles:      func(string, []ProfileAccount) ([]ProfileAccount, error) { return nil, nil },
	}
	cfg := InstallConfig{ImageRef: testImage, Username: "alice", SwitchKeep: true}
	got, err := policy.validate(context.Background(), cfg)
	if err != nil || !got.SwitchKeep {
		t.Fatalf("offered choice refused: SwitchKeep=%v err=%v", got.SwitchKeep, err)
	}
	both := cfg
	both.ReplaceWindows = true
	if _, err := policy.validate(context.Background(), both); err == nil {
		t.Error("accepted together with Replace Windows")
	}
	si = SystemInfo{BitLockerOn: true, BitLockerState: "on"}
	if _, err := policy.validate(context.Background(), cfg); err == nil {
		t.Error("accepted with BitLocker on C:")
	}
	si = SystemInfo{}
	policy.support = supportPolicyFor("beta", Branding{}, false)
	if _, err := policy.validate(context.Background(), cfg); err == nil {
		t.Error("accepted where it is not offered")
	}
}
