//go:build windows

package main

import (
	"os"
	"path/filepath"
	"slices"
	"testing"
)

// #614: a step that a guard refuses changed nothing, and must not report that
// it did. The folder stands in for the EFI system partition.
func TestARefusedStartupFilesStepReportsNoHostChange(t *testing.T) {
	for name, tc := range map[string]struct {
		config string
		setup  func(string, InstallConfig, func(string)) error
	}{
		"signed chain": {filepath.Join("EFI", "fedora", "grub.cfg"), setupSignedChain},
		"systemd-boot": {filepath.Join("loader", "loader.conf"), setupSystemdBoot},
	} {
		t.Run(name, func(t *testing.T) {
			esp := t.TempDir()
			foreign := filepath.Join(esp, tc.config)
			if err := os.MkdirAll(filepath.Dir(foreign), 0o755); err != nil {
				t.Fatal(err)
			}
			if err := os.WriteFile(foreign, []byte("another system"), 0o644); err != nil {
				t.Fatal(err)
			}
			var changes []string
			if err := tc.setup(esp, InstallConfig{ImageRef: "ghcr.io/example/image:1"}, func(change string) { changes = append(changes, change) }); err == nil {
				t.Fatal("the startup files of another system were accepted")
			}
			if len(changes) != 0 {
				t.Errorf("a refused step reported %v", changes)
			}
		})
	}
}

// The real PowerShell runs against a key under HKCU (uninstallEntryFixture).
func TestTheAppsEntryIsReportedWhenItIsWritten(t *testing.T) {
	key := uninstallEntryFixture(t, "wootc-install-v1")
	var changes []string
	if err := registerUninstallEntry(func(change string) {
		changes = append(changes, change)
		if name, _, err := key.GetStringValue("DisplayName"); err != nil || name != "Synthetic" {
			t.Errorf("the entry changed before the report: %q, %v", name, err)
		}
	}); err != nil {
		t.Fatal(err)
	}
	if !slices.Equal(changes, []string{HostChangeAppsEntry}) {
		t.Errorf("reported %v", changes)
	}
	if name, _, err := key.GetStringValue("DisplayName"); err != nil || name == "Synthetic" {
		t.Errorf("the entry was not written: %q, %v", name, err)
	}
}

// The power step saves the prior settings in the Apps entry first. An entry
// that is not ours refuses the step before any change.
func TestARefusedPowerStepReportsNoHostChange(t *testing.T) {
	uninstallEntryFixture(t, "foreign-fixture")
	var changes []string
	if err := recordPriorPowerState(func(change string) { changes = append(changes, change) }); err == nil {
		t.Fatal("an entry that is not ours was accepted")
	}
	if len(changes) != 0 {
		t.Errorf("a refused step reported %v", changes)
	}
}
