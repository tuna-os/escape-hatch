//go:build windows

package main

import (
	"errors"
	"maps"
	"path/filepath"
	"slices"
	"testing"
)

// #614: a step that a guard refuses changed nothing, and must not report that
// it did. The folder stands in for the EFI system partition. The type of the
// error proves which refusal fired: the boot files are not downloaded here, so
// a later check refuses as well. systemd_boot_test.go covers systemd-boot.
func TestARefusedSignedChainReportsNoHostChange(t *testing.T) {
	for _, foreign := range []string{
		filepath.Join("EFI", "fedora", "grub.cfg"),
		filepath.Join("EFI", "fedora", "shimx64.efi"),
		filepath.Join("EFI", "redhat", "grub.cfg"),
	} {
		t.Run(filepath.ToSlash(foreign), func(t *testing.T) {
			esp := t.TempDir()
			writeFile(t, filepath.Join(esp, foreign), "another system")
			before := espFiles(t, esp)
			var changes []string
			err := setupSignedChain(esp, InstallConfig{ImageRef: "ghcr.io/example/image:1"}, func(change string) { changes = append(changes, change) })
			var refusal *foreignStartupFilesError
			if !errors.As(err, &refusal) {
				t.Fatalf("not refused as the files of another system: %v", err)
			}
			if len(changes) != 0 {
				t.Errorf("a refused step reported %v", changes)
			}
			if after := espFiles(t, esp); !maps.Equal(before, after) {
				t.Errorf("a refused step changed the ESP: %v, then %v", before, after)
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
	key := uninstallEntryFixture(t, "foreign-fixture")
	before := uninstallEntryFixtureValues(t, key)
	guard := verifyUninstallRegistryOwnership()
	if guard == nil {
		t.Fatal("the guard accepted an entry that is not ours")
	}
	var changes []string
	err := recordPriorPowerState(func(change string) { changes = append(changes, change) })
	// The guard's own error: a later check can refuse for another reason.
	if err == nil || err.Error() != guard.Error() {
		t.Fatalf("the step ended with %v, want the refusal of the guard: %v", err, guard)
	}
	if len(changes) != 0 {
		t.Errorf("a refused step reported %v", changes)
	}
	if after := uninstallEntryFixtureValues(t, key); !maps.Equal(before, after) {
		t.Errorf("a refused step changed the entry: %v, then %v", before, after)
	}
	// The same guard accepts our entry, so it refused the owner and not
	// because PowerShell did not run.
	if err := key.SetStringValue("WootcOwner", "wootc-install-v1"); err != nil {
		t.Fatal(err)
	}
	if err := verifyUninstallRegistryOwnership(); err != nil {
		t.Errorf("the guard refused our own entry: %v", err)
	}
}
