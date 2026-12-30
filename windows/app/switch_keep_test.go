package main

import (
	"strings"
	"testing"
)

const switchKeepArg = "wootc.switch=keep"

func TestSwitchKeepIsOffByDefault(t *testing.T) {
	if got := switchCmdline(InstallConfig{}); got != "" {
		t.Errorf("switchCmdline = %q, want nothing", got)
	}
}

func TestSwitchKeepReachesBothDeployerMenus(t *testing.T) {
	args := switchCmdline(InstallConfig{SwitchKeep: true})
	grub, err := deployerGrubMenu("wootc", "IMG", "HOST", args)
	if err != nil {
		t.Fatal(err)
	}
	if got := strings.Count(grub, switchKeepArg); got != 2 {
		t.Errorf("GRUB menu has %d of 2 entries with the option:\n%s", got, grub)
	}
	entry, err := deployerLoaderEntry("wootc", "IMG", "HOST", args)
	if err != nil {
		t.Fatal(err)
	}
	if !strings.Contains(entry, switchKeepArg) {
		t.Errorf("loader entry lacks the option:\n%s", entry)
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
	if _, err := decodeNativeInstallPlan([]byte(`{"switchKeep":true}`)); err == nil {
		t.Error("the app's install plan accepted switchKeep")
	}
}
