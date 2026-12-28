package main

import (
	"strings"
	"testing"
)

// armedRoundTrip records cfg as configureBCD does and reads it back from the
// JSON that armed.json holds.
func armedRoundTrip(t *testing.T, cfg InstallConfig) (ArmedState, string) {
	t.Helper()
	data, err := marshalJSON(ArmedState{
		StorageDrive: cfg.StorageDrive,
		ImageRef:     cfg.ImageRef,
		Bootloader:   cfg.Bootloader,
		BootParams:   armedBootParams(cfg),
	})
	if err != nil {
		t.Fatal(err)
	}
	var armed ArmedState
	if err := unmarshalJSON(data, &armed); err != nil {
		t.Fatal(err)
	}
	return armed, string(data)
}

func TestRepairConfigKeepsBootParams(t *testing.T) {
	const image = "ghcr.io/tuna-os/yellowfin:gnome"
	for name, tc := range map[string]struct {
		in, want     InstallConfig
		luks, bundle string
	}{
		"passphrase": {
			in:   InstallConfig{Encryption: "luks-passphrase", Hostname: "thinkpad", Bootloader: "grub2", StorageDrive: "D"},
			want: InstallConfig{Encryption: "luks-passphrase", Hostname: "thinkpad", Bootloader: "grub2", StorageDrive: "D"},
			luks: " wootc.luks=luks-passphrase",
		},
		"tpm2 with composefs": {
			in:   InstallConfig{Encryption: "tpm2-luks", Hostname: "DESKTOP-A1", ComposeFS: true, Bootloader: "systemd-boot"},
			want: InstallConfig{Encryption: "tpm2-luks", Hostname: "DESKTOP-A1", ComposeFS: true, Bootloader: "systemd-boot"},
			luks: " wootc.luks=tpm2-luks",
		},
		"keyless signer": {
			in:     InstallConfig{Encryption: "none", Hostname: "pc", Bootloader: "auto", SignedBy: "owner/name@main"},
			want:   InstallConfig{Encryption: "none", Hostname: "pc", Bootloader: "auto", SignedBy: "owner/name@main"},
			bundle: " wootc.require_bundle=1",
		},
		"pinned key signer": {
			in:     InstallConfig{Encryption: "none", Hostname: "pc", Bootloader: "auto", SignedByKey: "owner/name@main:cosign.pub", KeySHA256: testKeySHA256},
			want:   InstallConfig{Encryption: "none", Hostname: "pc", Bootloader: "auto", SignedByKey: "owner/name@main:cosign.pub", KeySHA256: testKeySHA256},
			bundle: " wootc.require_bundle=1",
		},
		"plain install with defaults": {
			in:   InstallConfig{},
			want: InstallConfig{Encryption: "none", Bootloader: "auto"},
		},
	} {
		t.Run(name, func(t *testing.T) {
			tc.in.ImageRef, tc.want.ImageRef = image, image
			armed, _ := armedRoundTrip(t, tc.in)
			got, err := repairConfigFromArmed(armed)
			if err != nil {
				t.Fatal(err)
			}
			// InstallConfig holds slices and maps, so compare its JSON.
			gotJSON, _ := marshalJSON(got)
			wantJSON, _ := marshalJSON(tc.want)
			if string(gotJSON) != string(wantJSON) {
				t.Errorf("repair config = %s\nwant %s", gotJSON, wantJSON)
			}
			if arg := luksCmdline(got); arg != tc.luks {
				t.Errorf("luks argument = %q, want %q", arg, tc.luks)
			}
			if arg := requireBundleCmdline(got); arg != tc.bundle {
				t.Errorf("bundle argument = %q, want %q", arg, tc.bundle)
			}
			// A repair records its own config: a second one keeps it too.
			again, _ := armedRoundTrip(t, got)
			second, err := repairConfigFromArmed(again)
			if err != nil {
				t.Fatal(err)
			}
			if secondJSON, _ := marshalJSON(second); string(secondJSON) != string(wantJSON) {
				t.Errorf("second repair config = %s\nwant %s", secondJSON, wantJSON)
			}
		})
	}
}

func TestArmedJSONHoldsNoSecrets(t *testing.T) {
	armed, data := armedRoundTrip(t, InstallConfig{
		ImageRef: "ghcr.io/tuna-os/yellowfin:gnome", Encryption: "luks-passphrase", Hostname: "pc",
		LuksPassphrase: "synthetic-passphrase", Password: "synthetic-password", Username: "synthetic-user",
	})
	if armed.BootParams == nil {
		t.Fatal("the boot parameters were not recorded")
	}
	for _, secret := range []string{"synthetic-passphrase", "synthetic-password", "synthetic-user"} {
		if strings.Contains(data, secret) {
			t.Errorf("armed.json contains %q", secret)
		}
	}
}

func TestRepairConfigRefusesUnusableRecord(t *testing.T) {
	const image = "ghcr.io/tuna-os/yellowfin:gnome"
	for name, data := range map[string]string{
		"older record":       `{"imageRef":"` + image + `","storageDrive":"C"}`,
		"unknown encryption": `{"imageRef":"` + image + `","bootParams":{"encryption":"rot13","hostname":"pc"}}`,
		"missing encryption": `{"imageRef":"` + image + `","bootParams":{"hostname":"pc"}}`,
		"extra argument":     `{"imageRef":"` + image + `","bootParams":{"encryption":"none","hostname":"pc init=/bin/sh"}}`,
		"new menu line":      `{"imageRef":"` + image + `\nreboot","bootParams":{"encryption":"none","hostname":"pc"}}`,
		"image without host": `{"imageRef":"yellowfin","bootParams":{"encryption":"none","hostname":"pc"}}`,
		"invalid signer":     `{"imageRef":"` + image + `","bootParams":{"encryption":"none","hostname":"pc","keySha256":"00"}}`,
	} {
		t.Run(name, func(t *testing.T) {
			var armed ArmedState
			if err := unmarshalJSON([]byte(data), &armed); err != nil {
				t.Fatal(err)
			}
			if cfg, err := repairConfigFromArmed(armed); err == nil {
				t.Errorf("accepted: %+v", cfg)
			}
		})
	}
}
