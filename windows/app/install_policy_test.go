package main

import (
	"context"
	"errors"
	"reflect"
	"strings"
	"testing"
)

func TestInstallPolicyValidatesWithoutAppOrWindows(t *testing.T) {
	var calls []string
	accounts := []ProfileAccount{{WindowsDir: "Alice", LinuxUser: "alice"}}
	policy := installPolicy{
		policyCatalog: listedTestImages,
		support:       SupportPolicy{ExperimentalImages: true, BitLockerSupported: true},
		systemInfo:    func() SystemInfo { calls = append(calls, "system"); return SystemInfo{} },
		checkPlatform: func(cfg InstallConfig) error {
			calls = append(calls, "platform")
			if cfg.Bootloader != "auto" || cfg.Encryption != "none" {
				t.Fatalf("unnormalized platform input: %+v", cfg)
			}
			return nil
		},
		checkSpace: func(context.Context, InstallConfig) error { calls = append(calls, "space"); return nil },
		profiles: func(primary string, edits []ProfileAccount) ([]ProfileAccount, error) {
			calls = append(calls, "profiles")
			if primary != "alice" || edits != nil {
				t.Fatalf("unexpected profile input: %s %+v", primary, edits)
			}
			return accounts, nil
		},
	}
	config, err := policy.validate(context.Background(), InstallConfig{ImageRef: testImage, Username: "alice"})
	if err != nil {
		t.Fatal(err)
	}
	if !reflect.DeepEqual(config.ProfileAccounts, accounts) || !reflect.DeepEqual(calls, []string{"system", "platform", "space", "profiles"}) {
		t.Fatalf("validation = %+v, calls = %v", config, calls)
	}
}

func TestInstallPolicyStopsAtRefusedPlatformBeforeSpaceOrProfiles(t *testing.T) {
	refused := errors.New("host safety gate")
	policy := installPolicy{
		policyCatalog: listedTestImages,
		support:       SupportPolicy{ExperimentalImages: true, BitLockerSupported: true},
		systemInfo:    func() SystemInfo { return SystemInfo{} },
		checkPlatform: func(InstallConfig) error { return refused },
		checkSpace:    func(context.Context, InstallConfig) error { t.Fatal("space queried after refusal"); return nil },
		profiles: func(string, []ProfileAccount) ([]ProfileAccount, error) {
			t.Fatal("profiles queried after refusal")
			return nil, nil
		},
	}
	_, err := policy.validate(context.Background(), InstallConfig{ImageRef: testImage, Username: "alice"})
	if !errors.Is(err, refused) {
		t.Fatalf("validation error = %v", err)
	}
}

// useradd refuses these names only in phase 2, after the download and the
// restart, so the plan must refuse them first (#623).
func TestInstallPolicyChecksPrimaryUsername(t *testing.T) {
	for _, test := range []struct {
		name, username string
		accepted       bool
	}{
		{"ordinary", "alice", true},
		{"underscore first", "_alice-2", true},
		{"32 characters", strings.Repeat("a", 32), true},
		{"trailing hyphen", "alice-", true},
		{"doubled hyphen", "a--b", true},
		{"33 characters", strings.Repeat("a", 33), false},
		{"empty", "", false},
		{"uppercase", "Alice", false},
		{"hyphen first", "-alice", false},
		{"digit first", "2alice", false},
		{"space", "alice b", false},
		{"trailing line break", "alice\n", false},
		{"root", "root", false},
		{"nobody", "nobody", false},
		{"daemon", "daemon", false},
		{"bin", "bin", false},
		{"sys", "sys", false},
	} {
		t.Run(test.name, func(t *testing.T) {
			probed := false
			policy := installPolicy{
				policyCatalog: listedTestImages,
				support:       SupportPolicy{ExperimentalImages: true, BitLockerSupported: true},
				systemInfo:    func() SystemInfo { return SystemInfo{} },
				checkPlatform: func(InstallConfig) error { return nil },
				checkSpace:    func(context.Context, InstallConfig) error { probed = true; return nil },
				profiles:      func(string, []ProfileAccount) ([]ProfileAccount, error) { return nil, nil },
			}
			_, err := policy.validate(context.Background(), InstallConfig{ImageRef: testImage, Username: test.username})
			if (err == nil) != test.accepted || probed != test.accepted {
				t.Fatalf("username %q: error = %v, space checked = %v", test.username, err, probed)
			}
		})
	}
}

// fisherman refuses a control character in the passphrase, because nobody can
// type it at the boot prompt. That is after the download and the restart, so
// the plan must refuse it first (#604).
func TestInstallPolicyChecksDiskPassphrase(t *testing.T) {
	for _, test := range []struct {
		name, encryption, passphrase string
		accepted                     bool
	}{
		{"ordinary", "luks-passphrase", "correct horse battery", true},
		{"quote, backslash, not ASCII", "luks-passphrase", "a\"b\\c $é田\u00a0", true},
		{"empty", "luks-passphrase", "", false},
		{"newline inside", "luks-passphrase", "a\nb", false},
		{"trailing line break", "luks-passphrase", "secret\r\n", false},
		{"tab", "luks-passphrase", "a\tb", false},
		{"NUL", "luks-passphrase", "a\x00b", false},
		{"escape", "luks-passphrase", "\x1b[A", false},
		{"DEL", "luks-passphrase", "a\x7f", false},
		{"C1 control", "luks-passphrase", "a\u0085b", false},
		{"unused without encryption", "none", "a\nb", true},
	} {
		t.Run(test.name, func(t *testing.T) {
			probed := false
			policy := installPolicy{
				policyCatalog: listedTestImages,
				support:       SupportPolicy{ExperimentalImages: true, BitLockerSupported: true},
				systemInfo:    func() SystemInfo { return SystemInfo{} },
				checkPlatform: func(InstallConfig) error { return nil },
				checkSpace:    func(context.Context, InstallConfig) error { probed = true; return nil },
				profiles:      func(string, []ProfileAccount) ([]ProfileAccount, error) { return nil, nil },
			}
			_, err := policy.validate(context.Background(), InstallConfig{ImageRef: testImage, Username: "alice",
				Encryption: test.encryption, LuksPassphrase: test.passphrase})
			if (err == nil) != test.accepted || probed != test.accepted {
				t.Fatalf("passphrase %q: error = %v, space checked = %v", test.passphrase, err, probed)
			}
		})
	}
}
