package main

import (
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"testing"
)

// The disk passphrase reaches the deployer only through vault.json (#604).
func TestVaultCarriesDiskPassphrase(t *testing.T) {
	const passphrase = "a\"b\\c <&> é"
	for _, tc := range []struct {
		encryption string
		want       bool
	}{
		{"luks-passphrase", true},
		{"tpm2-luks", false},
		{"none", false},
		{"", false},
	} {
		t.Run(tc.encryption, func(t *testing.T) {
			data, err := marshalJSON(vaultAccount(InstallConfig{
				Username: "ann", Hostname: "annpc", ImageRef: "img",
				Encryption: tc.encryption, LuksPassphrase: passphrase,
			}, "$6$s$h", "Ann"))
			if err != nil {
				t.Fatal(err)
			}
			var vault map[string]any
			if err := json.Unmarshal(data, &vault); err != nil {
				t.Fatal(err)
			}
			if vault["username"] != "ann" || vault["password_hash"] != "$6$s$h" || vault["full_name"] != "Ann" {
				t.Fatalf("account fields lost: %v", vault)
			}
			got, present := vault["luks_passphrase"]
			if present != tc.want || (present && got != passphrase) {
				t.Fatalf("luks_passphrase = %v, present %v; want present %v", got, present, tc.want)
			}
		})
	}
}

// A plaintext disk passphrase never goes into a file that others may read. The
// restriction runs on an empty file, and its failure stops only an install
// whose vault holds the passphrase (#604).
func TestWriteVaultFileRestrictsBeforeItWrites(t *testing.T) {
	refused := errors.New("access denied")
	const old = `{"luks_passphrase":"from an earlier attempt"}`
	for _, tc := range []struct {
		name        string
		encryption  string
		restrictErr error
		written     bool
	}{
		{"passphrase, restricted", "luks-passphrase", nil, true},
		{"passphrase, not restricted", "luks-passphrase", refused, false},
		{"hash only, restricted", "none", nil, true},
		{"hash only, not restricted", "none", refused, true},
	} {
		t.Run(tc.name, func(t *testing.T) {
			path := filepath.Join(t.TempDir(), "vault.json")
			if err := os.WriteFile(path, []byte(old), 0o600); err != nil {
				t.Fatal(err)
			}
			vault := vaultAccount(InstallConfig{Username: "ann", Encryption: tc.encryption, LuksPassphrase: "hunter2"}, "$6$s$h", "Ann")
			restricted := 0
			err := writeVaultFile(path, vault, func(got string) error {
				restricted++
				if data, err := os.ReadFile(got); got != path || err != nil || len(data) != 0 {
					t.Errorf("restrict(%q) saw %q, %v; want an empty %q", got, data, err, path)
				}
				return tc.restrictErr
			})
			if restricted != 1 {
				t.Fatalf("restrict ran %d times", restricted)
			}
			if !tc.written {
				if !errors.Is(err, refused) {
					t.Fatalf("error = %v, want %v", err, refused)
				}
				if _, err := os.Lstat(path); !os.IsNotExist(err) {
					t.Fatalf("vault.json is still there: %v", err)
				}
				return
			}
			if err != nil {
				t.Fatal(err)
			}
			want, err := marshalJSON(vault)
			if err != nil {
				t.Fatal(err)
			}
			if got, err := os.ReadFile(path); err != nil || string(got) != string(want) {
				t.Fatalf("vault.json = %q, %v; want %q", got, err, want)
			}
		})
	}
}
