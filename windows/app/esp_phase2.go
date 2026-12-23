package main

import (
	"fmt"
	"os"
	"path"
	"path/filepath"
	"regexp"
	"strings"
)

// ── Room on the ESP for the installed system ─────────────────────────────────
//
// The deployer pair is not the last thing that must fit on the EFI system
// partition. After the reboot, deploy.sh removes deployer-initramfs.img and
// stages the files that start the installed system. For a composefs image that
// includes the image's own initramfs, copied unchanged
// (payload/migration/wootc-cfs-boot): 214 MiB for Bluefin Dakota, more than a
// whole 200 MiB ESP (#715). The image is on disk before the first change to
// the PC, so this asks the question while Windows can still refuse.
//
// An ostree image is not checked here: the deployer builds its initramfs anew
// with dracut, without firmware, so the size in the image says nothing about
// the size on the ESP.

const (
	// The files beside the initramfs come from the deployer, which is not
	// downloaded yet at this point. These are their sizes in
	// media-writer-v0.30.6, rounded up (#715).
	phase2DeployerKernelBytes int64 = 19 << 20 // EFI/wootc/deployer-vmlinuz, which stays
	phase2OverlayBytes        int64 = 41 << 20 // the overlay in front of the initramfs
	phase2SignedChainBytes    int64 = 6 << 20  // shim, GRUB and MokManager
	// phase2SlackBytes is for grub.cfg and FAT clusters, as in the D2 gate of
	// setupSignedChain.
	phase2SlackBytes int64 = 4 << 20

	maxPrepareRootConf = 1 << 20
)

// phase2ReplacedFiles are the ESP files that the deployer removes or writes
// again, so the room they take now is available to the installed system.
var phase2ReplacedFiles = []string{
	"EFI/wootc/deployer-vmlinuz", "EFI/wootc/deployer-initramfs.img",
	"EFI/wootc/phase2-vmlinuz", "EFI/wootc/phase2-initramfs.img",
	"EFI/wootc/phase2-overlay.cpio",
	"EFI/fedora/shimx64.efi", "EFI/fedora/grubx64.efi", "EFI/fedora/mmx64.efi",
}

// readESPSpace returns the bytes the installed system can use on the ESP.
// Swappable, so tests need no EFI system partition.
var readESPSpace = espSpaceForPhase2

// phase2Available adds to the free space of the ESP at espPath what the
// deployer gives back there.
func phase2Available(espPath string, free int64) int64 {
	for _, rel := range phase2ReplacedFiles {
		if st, err := os.Stat(filepath.Join(espPath, filepath.FromSlash(rel))); err == nil && st.Mode().IsRegular() {
			free += st.Size()
		}
	}
	return free
}

// espTooSmallError refuses an image whose startup files cannot fit.
type espTooSmallError struct {
	ImageRef        string
	Need, Available int64
}

func (e *espTooSmallError) Error() string {
	return fmt.Sprintf("the EFI system partition of this PC is too small for %s: the startup files of this image "+
		"need %d MB there, and %d MB is available. Choose another Linux image",
		e.ImageRef, (e.Need+1<<20-1)>>20, e.Available>>20)
}

// bootFile is one file of the image that decides what goes on the ESP.
type bootFile struct {
	size int64  // 0 when the layer does not tell
	data []byte // prepare-root.conf only
}

const prepareRootConf = "usr/lib/ostree/prepare-root.conf"
const imageSystemdBoot = "usr/lib/systemd/boot/efi/systemd-bootx64.efi"

// isBootFilePath selects the files that usesComposefs and phase2Need read.
func isBootFilePath(name string) bool {
	if rest, ok := strings.CutPrefix(name, "usr/lib/modules/"); ok {
		_, file, _ := strings.Cut(rest, "/")
		return file == "vmlinuz" || file == "initramfs.img"
	}
	switch name {
	case prepareRootConf, imageSystemdBoot, "usr/lib/bootupd/updates/EFI.json":
		return true
	}
	if ok, _ := path.Match("usr/lib/bootupd/updates/EFI/*/grubx64.efi", name); ok {
		return true
	}
	return (strings.HasPrefix(name, "usr/lib/efi/grub2/") && path.Base(name) == "grubx64.efi") ||
		(strings.HasPrefix(name, "usr/lib/efi/shim/") && path.Base(name) == "shimx64.efi")
}

var composefsEnabled = regexp.MustCompile(`(?i)enabled\s*=\s*(yes|true|1|signed)`)

// composefsNative is the backend probe of payload/deployer/deploy.sh ("backend
// probe") on the files of the image. Keep the two equal.
func composefsNative(files map[string]bootFile) bool {
	var updatesGrub, grub, shim bool
	for name := range files {
		switch {
		case strings.HasPrefix(name, "usr/lib/bootupd/updates/EFI/"):
			updatesGrub = true
		case strings.HasPrefix(name, "usr/lib/efi/grub2/"):
			grub = true
		case strings.HasPrefix(name, "usr/lib/efi/shim/"):
			shim = true
		}
	}
	_, updatesJSON := files["usr/lib/bootupd/updates/EFI.json"]
	if updatesGrub || (updatesJSON && grub && shim) {
		return false // traditional ostree
	}
	// grep -A8 '^\[composefs\]'
	lines := strings.Split(string(files[prepareRootConf].data), "\n")
	for i, line := range lines {
		if strings.HasPrefix(line, "[composefs]") &&
			composefsEnabled.MatchString(strings.Join(lines[i:min(i+9, len(lines))], "\n")) {
			return true
		}
	}
	_, systemdBoot := files[imageSystemdBoot]
	return systemdBoot
}

// usesComposefs tells whether the deployer stages the composefs Phase 2 for
// this plan: the plan's explicit values win over the probe of the image, as
// they do on the deployer's command line.
func usesComposefs(cfg InstallConfig, target *TargetKernel) bool {
	native := composefsNative(target.bootFiles)
	switch cfg.Bootloader {
	case "grub2":
		return false
	case "systemd-boot":
		return native || cfg.ComposeFS
	default:
		return native
	}
}

// phase2Need returns the room a composefs image needs on the ESP. known is
// false when the image does not tell the size of its initramfs.
func phase2Need(cfg InstallConfig, target *TargetKernel) (need int64, known bool) {
	dir := "usr/lib/modules/" + target.KVersion + "/"
	initramfs := target.bootFiles[dir+"initramfs.img"].size
	if initramfs == 0 || target.LayersSkipped > 0 {
		return 0, false
	}
	need = initramfs + phase2OverlayBytes + phase2DeployerKernelBytes + phase2SignedChainBytes + phase2SlackBytes
	if cfg.Bootloader == "systemd-boot" {
		// This chain also gets the image's own kernel (phase2-vmlinuz).
		need += target.bootFiles[dir+"vmlinuz"].size
	}
	return need, true
}

// checkPhase2ESPSpace refuses an image whose startup files cannot fit on this
// PC's ESP. A size that the image does not tell is a warning, not a refusal,
// as for the hardware check (assessStagedHardware).
func checkPhase2ESPSpace(cfg InstallConfig, target *TargetKernel) (warning string, err error) {
	if !usesComposefs(cfg, target) {
		return "", nil
	}
	need, known := phase2Need(cfg, target)
	if !known {
		return "The size of this image's startup files could not be read. If the EFI system partition of this PC " +
			"is too small for them, the installation stops after the restart.", nil
	}
	available, err := readESPSpace()
	if err != nil {
		return "", fmt.Errorf("checking the space on the EFI system partition: %w", err)
	}
	if available < need {
		return "", &espTooSmallError{ImageRef: cfg.ImageRef, Need: need, Available: available}
	}
	return "", nil
}
