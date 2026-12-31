package main

import (
	"fmt"
	"os"
	"strings"
)

// ── Deployer boot menus ─────────────────────────────────────────────────────
// The GRUB menu the deployer boots from shows for five seconds on every
// install, so its titles are user-facing text: a Bazzite user must read
// "Install Bazzite (automatic)", not a word nothing ever told them.
//
// Only the TITLE is branded. Nothing finds these menus by title: GRUB picks
// the entry by index (set default=0), the ESP ownership guards match the
// "# wootc" comment marker (esp_ownership.go wootcGrubOwnership), and
// cleanup removes the files by path (esp_cleanup.go). The marker, the
// paths, the kernel arguments and the systemd-boot entry FILE name stay —
// they are the on-disk contract shared with the deployer, recovery and
// uninstall, and an install made by an older version must stay findable.
// boot_menu_test.go pins both halves.

// bootMenuLabel is the distribution name the deployer menus show. The
// generic build keeps "wootc" (the same titles setup-wootc.ps1 writes);
// a branded build shows its distribution, made safe for a GRUB
// double-quoted string and a systemd-boot title line.
func bootMenuLabel(b Branding) string {
	if b.ProductName == "" || strings.EqualFold(b.ProductName, "wootc") {
		return "wootc"
	}
	if label := bootMenuSafe(b.Name); label != "" {
		return label
	}
	if label := bootMenuSafe(b.ProductName); label != "" {
		return label
	}
	return "Linux"
}

// bootMenuSafe keeps only characters that mean nothing to GRUB's parser
// inside "…" (no $ expansion, no \ escapes, no quote, no newline, no
// braces or semicolons) and that the firmware console can draw: ASCII
// letters, digits, space and . _ + ( ) -. Runs of spaces collapse, and the
// result is capped so a long name cannot push the menu off a narrow screen.
func bootMenuSafe(name string) string {
	var b strings.Builder
	for _, r := range name {
		switch {
		case r >= 'a' && r <= 'z', r >= 'A' && r <= 'Z', r >= '0' && r <= '9',
			r == ' ', r == '.', r == '_', r == '+', r == '(', r == ')', r == '-':
			b.WriteRune(r)
		default:
			b.WriteRune(' ')
		}
	}
	out := strings.Join(strings.Fields(b.String()), " ")
	if len(out) > 40 {
		out = strings.TrimSpace(out[:40])
	}
	return out
}

// deployerGrubMenu is the one-shot installer menu staged on the ESP for the
// signed GRUB (EFI\fedora, EFI\redhat, EFI\wootc grub.cfg). args is the
// shared tail of the kernel command line (LUKS, boot stack, E2E console).
func deployerGrubMenu(label, imageRef, hostname, args string) (string, error) {
	filesystem, err := e2eFilesystemCmdline()
	if err != nil {
		return "", err
	}
	return fmt.Sprintf(`%s - one-shot Linux installation
set default=0
set timeout=5

menuentry "Install %s (automatic)" {
    linux /EFI/wootc/deployer-vmlinuz wootc.image=%s wootc.hostname=%s wootc.vault=/wootc/install/vault.json%s%s quiet
    initrd /EFI/wootc/deployer-initramfs.img
}

menuentry "Install %s (debug)" {
    linux /EFI/wootc/deployer-vmlinuz wootc.image=%s wootc.hostname=%s wootc.vault=/wootc/install/vault.json%s%s wootc.debug
    initrd /EFI/wootc/deployer-initramfs.img
}
`, wootcGrubMarker, label, imageRef, hostname, args, filesystem, label, imageRef, hostname, args, filesystem), nil
}

// luksCmdline names the LUKS type for the deployer, never the passphrase.
func luksCmdline(cfg InstallConfig) string {
	if cfg.Encryption == "" || cfg.Encryption == "none" {
		return ""
	}
	return " wootc.luks=" + cfg.Encryption
}

// switchCmdline asks the deployer for "switch and keep" (InstallConfig.SwitchKeep).
func switchCmdline(cfg InstallConfig) string {
	if !cfg.SwitchKeep {
		return ""
	}
	return " wootc.switch=keep"
}

// signedChainMenu is the deployer's GRUB menu for this install, and
// systemdBootEntry is its systemd-boot entry. setupESP writes what they
// return. They are here, not beside it, so that tests on any OS can check
// which choices reach the deployer's command line.
func signedChainMenu(cfg InstallConfig) (string, error) {
	// LUKS type on the cmdline (never the passphrase — that travels in the
	// ACL-restricted vault.json). tpm2-luks auto-unlocks; passphrase mode
	// prompts at boot (SPEC §2.6).
	luks := luksCmdline(cfg)
	// Default to auto: the deployer probes the image and picks the backend
	// definitively (this is the configuration that took dakota/composefs
	// green — run 30710282014). Explicit values are an advanced override.
	installMode := " wootc.bootloader=auto"
	switch cfg.Bootloader {
	case "grub2":
		installMode = " wootc.bootloader=grub2"
	case "systemd-boot":
		installMode = " wootc.bootloader=systemd"
	}
	if cfg.ComposeFS {
		installMode += " wootc.composefs=1"
	}
	// MOK enrollment is OPT-IN per image (#248): catalog entries whose image
	// carries the distribution's signing key (mokEnroll) need the one-time
	// MokManager step — for a kernel the Fedora shim cannot verify
	// (Bazzite's fsync) or for akmods-signed modules a Fedora-signed kernel
	// refuses under lockdown (bluefin's v4l2loopback, run 39886118219).
	// Images without such a key are never handed a firmware prompt. The
	// deployer only queues the enrollment when this flag rides the cmdline.
	if imageNeedsMok(cfg.ImageRef) {
		installMode += " wootc.mok=enroll"
	}
	// E2E parity with setup-wootc.ps1: the harness diagnoses the deployer
	// from the QEMU SERIAL console. console=ttyS0 sends kernel + deploy logs
	// there (off-screen), which also leaves the VGA free for the deployer's
	// friendly full-screen splash (deploy.sh draws it on /dev/tty1 — the
	// nervous-user reassurance UI, never raw console). Product installs stay
	// clean.
	if os.Getenv("WOOTC_E2E_DRIVE") == "1" {
		installMode += " console=ttyS0"
	}
	installMode += requireBundleCmdline(cfg) + switchCmdline(cfg)

	return deployerGrubMenu(bootMenuLabel(effectiveBranding()), cfg.ImageRef, cfg.Hostname, luks+installMode)
}

func systemdBootEntry(cfg InstallConfig) (string, error) {
	compose := ""
	if cfg.ComposeFS {
		compose = " wootc.composefs=1"
	}
	return deployerLoaderEntry(bootMenuLabel(effectiveBranding()), cfg.ImageRef, cfg.Hostname, luksCmdline(cfg)+compose+requireBundleCmdline(cfg)+switchCmdline(cfg))
}

// deployerInstallMenu is install\grub.install.cfg, the first-boot menu kept
// beside the deployer files on the Windows drive.
func deployerInstallMenu(label, imageRef, hostname string) string {
	return fmt.Sprintf(`# wootc first-boot installer menu
set default=0
set timeout=5

menuentry "Install %s (automatic)" {
    linux /wootc/install/deployer-vmlinuz wootc.image=%s wootc.hostname=%s wootc.vault=/wootc/install/vault.json quiet
    initrd /wootc/install/deployer-initramfs.img
}

menuentry "Install %s (debug)" {
    linux /wootc/install/deployer-vmlinuz wootc.image=%s wootc.hostname=%s wootc.vault=/wootc/install/vault.json wootc.debug
    initrd /wootc/install/deployer-initramfs.img
}
`, label, imageRef, hostname, label, imageRef, hostname)
}

// deployerLoaderEntry is loader\entries\wootc-deployer.conf for
// systemd-boot images. The file name is the contract (loader.conf names it
// as default, esp_cleanup.go removes it by path); only the title is branded.
func deployerLoaderEntry(label, imageRef, hostname, args string) (string, error) {
	filesystem, err := e2eFilesystemCmdline()
	if err != nil {
		return "", err
	}
	return fmt.Sprintf("title %s installer\nlinux /EFI/wootc/deployer-vmlinuz\ninitrd /EFI/wootc/deployer-initramfs.img\noptions wootc.image=%s wootc.hostname=%s wootc.vault=/wootc/install/vault.json wootc.bootloader=systemd%s quiet\n",
		label, imageRef, hostname, args+filesystem), nil
}

// embeddedProductName is the product name compiled into this exe, ignoring
// any runtime overlay — for messages about the state directory the overlay
// lives in, when that directory is the thing not to be trusted.
func embeddedProductName() string {
	if b, ok := embeddedBranding(); ok && b.ProductName != "" {
		return b.ProductName
	}
	return "wootc"
}
