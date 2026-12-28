package main

// What a branded user still saw after #599: "Install wootc (automatic)" in
// the deployer's GRUB menu, and "wootc" in errors from the Windows-only code
// (BitLocker, UEFI, VM viewer, ESP guards, recovery, boot repair). These
// tests pin the branded text AND that nothing which finds an install
// (old or new) depends on it.

import (
	"regexp"
	"strings"
	"testing"
)

// The generic build's menus, exactly as every earlier release wrote them
// (and as tests/e2e/setup-wootc.ps1 still writes them). A generic install
// must come out byte for byte the same.
const legacyDeployerGrubMenu = `# wootc deployer - one-shot Linux installation
set default=0
set timeout=5

menuentry "Install wootc (automatic)" {
    linux /EFI/wootc/deployer-vmlinuz wootc.image=IMG wootc.hostname=HOST wootc.vault=/wootc/install/vault.json ARGS quiet
    initrd /EFI/wootc/deployer-initramfs.img
}

menuentry "Install wootc (debug)" {
    linux /EFI/wootc/deployer-vmlinuz wootc.image=IMG wootc.hostname=HOST wootc.vault=/wootc/install/vault.json ARGS wootc.debug
    initrd /EFI/wootc/deployer-initramfs.img
}
`

const legacyLoaderEntry = "title wootc installer\nlinux /EFI/wootc/deployer-vmlinuz\ninitrd /EFI/wootc/deployer-initramfs.img\noptions wootc.image=IMG wootc.hostname=HOST wootc.vault=/wootc/install/vault.json wootc.bootloader=systemd ARGS quiet\n"

func TestDeployerMenus_GenericBuildIsUnchanged(t *testing.T) {
	asBrandBuild(t, "wootc")
	t.Setenv("WOOTC_E2E_DRIVE", "")
	t.Setenv("WOOTC_E2E_FILESYSTEM", "")
	label := bootMenuLabel(effectiveBrandingAt(t.TempDir()))
	if label != "wootc" {
		t.Fatalf("generic build menu label = %q, want wootc", label)
	}
	grub, err := deployerGrubMenu(label, "IMG", "HOST", " ARGS")
	if err != nil {
		t.Fatal(err)
	}
	if grub != legacyDeployerGrubMenu {
		t.Errorf("generic GRUB menu changed:\n%s", grub)
	}
	entry, err := deployerLoaderEntry(label, "IMG", "HOST", " ARGS")
	if err != nil {
		t.Fatal(err)
	}
	if entry != legacyLoaderEntry {
		t.Errorf("generic loader entry changed:\n%q", entry)
	}
}

func TestDeployerMenus_E2EFilesystemIntegration(t *testing.T) {
	tests := []struct {
		name       string
		setE2E     func(*testing.T)
		wantCounts map[string]int
	}{
		{
			name: "default",
			setE2E: func(t *testing.T) {
				t.Setenv("WOOTC_E2E_DRIVE", "")
				t.Setenv("WOOTC_E2E_FILESYSTEM", "")
			},
		},
		{
			name: "btrfs in E2E drive mode",
			setE2E: func(t *testing.T) {
				t.Setenv("WOOTC_E2E_DRIVE", "1")
				t.Setenv("WOOTC_E2E_FILESYSTEM", "btrfs")
			},
			wantCounts: map[string]int{
				"GRUB config":        2,
				"systemd-boot entry": 1,
			},
		},
	}

	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			tt.setE2E(t)

			grub, err := deployerGrubMenu("wootc", "IMG", "HOST", "")
			if err != nil {
				t.Fatal(err)
			}
			entry, err := deployerLoaderEntry("wootc", "IMG", "HOST", "")
			if err != nil {
				t.Fatal(err)
			}
			for name, content := range map[string]string{
				"GRUB config":        grub,
				"systemd-boot entry": entry,
			} {
				gotCount := strings.Count(content, "wootc.filesystem=btrfs")
				if gotCount != tt.wantCounts[name] {
					t.Errorf("%s contains %d btrfs options, want %d:\n%s", name, gotCount, tt.wantCounts[name], content)
				}
			}
		})
	}
}

func TestDeployerMenus_BazziteBuildSaysBazzite(t *testing.T) {
	asBrandBuild(t, "bazzite")
	label := bootMenuLabel(effectiveBrandingAt(t.TempDir()))
	if label != "Bazzite" {
		t.Fatalf("bazzite menu label = %q, want Bazzite", label)
	}
	t.Setenv("WOOTC_E2E_DRIVE", "")
	t.Setenv("WOOTC_E2E_FILESYSTEM", "")
	grub, err := deployerGrubMenu(label, "ghcr.io/ublue-os/bazzite:stable", "pc", "")
	if err != nil {
		t.Fatal(err)
	}
	for name, menu := range map[string]string{
		"ESP grub.cfg":     grub,
		"grub.install.cfg": deployerInstallMenu(label, "ghcr.io/ublue-os/bazzite:stable", "pc"),
	} {
		for _, want := range []string{`menuentry "Install Bazzite (automatic)" {`, `menuentry "Install Bazzite (debug)" {`} {
			if !strings.Contains(menu, want) {
				t.Errorf("%s lacks %s:\n%s", name, want, menu)
			}
		}
		if strings.Contains(menu, "Install wootc") {
			t.Errorf("%s still says Install wootc", name)
		}
	}
	entry, err := deployerLoaderEntry(label, "x", "y", "")
	if err != nil {
		t.Fatal(err)
	}
	if !strings.HasPrefix(entry, "title Bazzite installer\n") {
		t.Errorf("loader entry title = %q", strings.SplitN(entry, "\n", 2)[0])
	}
}

// The other half: what finds and removes these menus is not the title. A
// menu written by an older release (legacy titles) and one written now
// (branded titles) must both carry the ownership marker the ESP guards and
// cleanup match, boot by index, and boot the same deployer paths.
func TestDeployerMenus_LookupsDoNotDependOnTheTitle(t *testing.T) {
	asBrandBuild(t, "bazzite")
	t.Setenv("WOOTC_E2E_DRIVE", "")
	t.Setenv("WOOTC_E2E_FILESYSTEM", "")
	branded, err := deployerGrubMenu(bootMenuLabel(effectiveBrandingAt(t.TempDir())), "IMG", "HOST", " ARGS")
	if err != nil {
		t.Fatal(err)
	}
	for name, menu := range map[string]string{"older install": legacyDeployerGrubMenu, "branded install": branded} {
		if !strings.HasPrefix(menu, wootcGrubMarker) || !strings.Contains(menu, wootcGrubOwnership) {
			t.Errorf("%s: menu lacks the %q ownership marker the ESP guards match", name, wootcGrubOwnership)
		}
		if !strings.Contains(menu, "\nset default=0\n") {
			t.Errorf("%s: menu no longer boots by index", name)
		}
		if strings.Count(menu, "menuentry ") != 2 {
			t.Errorf("%s: %d menu entries, want 2", name, strings.Count(menu, "menuentry "))
		}
		for _, path := range []string{"linux /EFI/wootc/deployer-vmlinuz", "initrd /EFI/wootc/deployer-initramfs.img", "wootc.vault=/wootc/install/vault.json"} {
			if !strings.Contains(menu, path) {
				t.Errorf("%s: menu no longer boots %s", name, path)
			}
		}
	}
	// Strip the titles: what is left is identical, so no consumer can tell
	// the two apart except a person reading the menu.
	title := regexp.MustCompile(`menuentry "Install [^"]*\((automatic|debug)\)"`)
	if title.ReplaceAllString(branded, "T") != title.ReplaceAllString(legacyDeployerGrubMenu, "T") {
		t.Error("the branded menu differs from the legacy one beyond its titles")
	}
}

// A brand name lands inside a GRUB double-quoted string and on a
// systemd-boot title line. Anything GRUB would expand or end the string
// on must not survive.
func TestBootMenuLabel_IsSafeForGRUB(t *testing.T) {
	cases := map[string]string{
		"Bazzite":                       "Bazzite",
		`Evil" { linux /x }`:            "Evil linux x",
		"$prefix/../../x":               "prefix .. .. x",
		"Back\\slash`tick`":             "Back slash tick",
		"Two\nLines\r\n":                "Two Lines",
		"Semi;colon && more":            "Semi colon more",
		"Café Linux":                    "Caf Linux",
		strings.Repeat("Long ", 20):     "Long Long Long Long Long Long Long Long",
		"Fedora (Atomic) 42.1_x86+beta": "Fedora (Atomic) 42.1_x86+beta",
	}
	for in, want := range cases {
		if got := bootMenuSafe(in); got != want {
			t.Errorf("bootMenuSafe(%q) = %q, want %q", in, got, want)
		}
	}
	unsafe := regexp.MustCompile(`["$\\{};\n\r` + "`" + `]`)
	if got := bootMenuLabel(Branding{Name: `"$`, ProductName: `{;}`}); got == "" || unsafe.MatchString(got) {
		t.Errorf("all-unsafe brand produced label %q", got)
	}
	for id := range loadBlessings(t) {
		asBrandBuild(t, id)
		label := bootMenuLabel(effectiveBrandingAt(t.TempDir()))
		if label == "" || unsafe.MatchString(label) {
			t.Errorf("brand %s: menu label %q is empty or unsafe", id, label)
		}
		if id != "wootc" && strings.Contains(strings.ToLower(label), "wootc") {
			t.Errorf("brand %s: menu label %q says wootc", id, label)
		}
	}
}
