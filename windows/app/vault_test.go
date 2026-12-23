package main

import (
	"encoding/json"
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
