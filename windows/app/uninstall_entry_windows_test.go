//go:build windows

package main

import (
	"errors"
	"fmt"
	"maps"
	"os"
	"strings"
	"testing"
	"time"

	"golang.org/x/sys/windows/registry"
)

// The real PowerShell runs against a key under HKCU, never the machine's own
// Apps entry. This observes what removal does with that key, not a removal.
func TestRemovalKeepsAnUninstallEntryThatIsNotOurs(t *testing.T) {
	for name, owner := range map[string]string{"unmarked": "", "foreign": "foreign-fixture"} {
		t.Run(name, func(t *testing.T) {
			key := uninstallEntryFixture(t, owner)

			if got, err := observeUninstallEntry(); err != nil || got != uninstallEntryForeign {
				t.Fatalf("observed %q, %v", got, err)
			}
			if hasUninstallRegistryEntry() {
				t.Error("an entry that is not ours counts as an installation")
			}
			if hibernate, hiberboot, err := readPriorPowerMirror(); err != nil || hibernate != "" || hiberboot != "" {
				t.Errorf("power settings read from an entry that is not ours: %q, %q, %v", hibernate, hiberboot, err)
			}
			if left, err := unregisterUninstallEntry(); err != nil || left != uninstallEntryForeign {
				t.Errorf("removal reported %q, %v", left, err)
			}
			for value, want := range map[string]string{"DisplayName": "Synthetic", "WootcPriorHibernate": "1", "WootcPriorHiberboot": "1", "WootcOwner": owner} {
				got, _, err := key.GetStringValue(value)
				if want == "" {
					if !errors.Is(err, registry.ErrNotExist) {
						t.Errorf("%s was added: %q, %v", value, got, err)
					}
				} else if err != nil || got != want {
					t.Errorf("%s changed: %q, %v", value, got, err)
				}
			}

			// The install path still refuses, and says why.
			err := verifyUninstallRegistryOwnership()
			if err == nil {
				t.Fatal("the install path accepted an entry that is not ours")
			}
			if !strings.Contains(err.Error(), "Add/Remove Programs") || strings.Contains(err.Error(), "WootcOwner") {
				t.Errorf("want PowerShell's message without the script text: %v", err)
			}
		})
	}
}

func TestRemovalReadsAndRemovesItsOwnUninstallEntry(t *testing.T) {
	uninstallEntryFixture(t, "wootc-install-v1")
	if !hasUninstallRegistryEntry() {
		t.Fatal("our entry was not found")
	}
	if hibernate, hiberboot, err := readPriorPowerMirror(); err != nil || hibernate != "1" || hiberboot != "1" {
		t.Fatalf("saved power settings: %q, %q, %v", hibernate, hiberboot, err)
	}
	// The second removal finds nothing and succeeds too.
	for range 2 {
		if left, err := unregisterUninstallEntry(); err != nil || left != uninstallEntryAbsent {
			t.Fatalf("removal reported %q, %v", left, err)
		}
	}
	if hasUninstallRegistryEntry() {
		t.Fatal("our entry remains")
	}
	if hibernate, hiberboot, err := readPriorPowerMirror(); err != nil || hibernate != "" || hiberboot != "" {
		t.Fatalf("absent entry: %q, %q, %v", hibernate, hiberboot, err)
	}
}

func uninstallEntryFixture(t *testing.T, owner string) registry.Key {
	t.Helper()
	path := fmt.Sprintf(`Software\wootc-tests-entry-%d-%d`, os.Getpid(), time.Now().UnixNano())
	key, existing, err := registry.CreateKey(registry.CURRENT_USER, path, registry.QUERY_VALUE|registry.SET_VALUE)
	if err != nil {
		t.Fatal(err)
	}
	if existing {
		_ = key.Close()
		t.Fatal("the registry fixture already exists; refusing to use or remove it")
	}
	real := uninstallRegKey
	uninstallRegKey = `HKCU:\` + path
	t.Cleanup(func() {
		uninstallRegKey = real
		_ = key.Close()
		if err := registry.DeleteKey(registry.CURRENT_USER, path); err != nil && !errors.Is(err, registry.ErrNotExist) {
			t.Errorf("remove the registry fixture: %v", err)
		}
	})
	values := map[string]string{"DisplayName": "Synthetic", "WootcPriorHibernate": "1", "WootcPriorHiberboot": "1"}
	if owner != "" {
		values["WootcOwner"] = owner
	}
	for name, value := range values {
		if err := key.SetStringValue(name, value); err != nil {
			t.Fatal(err)
		}
	}
	return key
}

// #602: the plan check refuses before the download, for every bootloader.
func TestThePlanCheckRefusesAnUninstallEntryThatIsNotOurs(t *testing.T) {
	cfg := InstallConfig{Bootloader: "grub2"}
	for name, owner := range map[string]string{"unmarked": "", "foreign": "foreign-fixture", "owned": "wootc-install-v1"} {
		t.Run(name, func(t *testing.T) {
			key := uninstallEntryFixture(t, owner)
			before := uninstallEntryFixtureValues(t, key)

			err := validatePlatformConfig(cfg)
			if name == "owned" {
				if err != nil {
					t.Errorf("our own entry blocks the install: %v", err)
				}
			} else if err == nil {
				t.Error("the plan check accepted an entry that is not ours")
			} else if path := strings.Replace(uninstallRegKey, ":", "", 1); !strings.Contains(err.Error(), path) {
				t.Errorf("the refusal does not name %s: %v", path, err)
			}

			if after := uninstallEntryFixtureValues(t, key); !maps.Equal(before, after) {
				t.Errorf("the plan check changed the entry: %v, then %v", before, after)
			}
		})
	}
}

func uninstallEntryFixtureValues(t *testing.T, key registry.Key) map[string]string {
	t.Helper()
	names, err := key.ReadValueNames(-1)
	if err != nil {
		t.Fatal(err)
	}
	values := map[string]string{}
	for _, name := range names {
		value, _, err := key.GetStringValue(name)
		if err != nil {
			t.Fatal(err)
		}
		values[name] = value
	}
	return values
}
