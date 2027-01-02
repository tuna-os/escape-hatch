package main

import (
	"fmt"
	"os"
	"path/filepath"
	"sort"
	"strings"
)

// vmDirectStartLoader is the firmware entry's loader: the target-signed shim,
// which then loads the GRUB beside it and that GRUB's Phase 2 menu.
const vmDirectStartLoader = `\EFI\fedora\shimx64.efi`

const vmPromotionESPSlack = int64(4 << 20)

// vmPromotionHost is what the host reports before any ESP or BCD write.
type vmPromotionHost struct {
	Phase          string
	LaunchErr      error // vmLaunchAllowed
	ReleasedErr    error // verifyVMDiskReleased
	UEFI           bool
	PendingReboot  bool
	Hibernated     bool
	FastStartup    bool
	BitLocker      string // "off" is the only state that allows a direct start
	HostVolumeNTFS bool
}

// vmPromotionPreflight refuses, in plain words, every host state in which
// writing the ESP and arming a direct start could lose data or the PC's boot.
func vmPromotionPreflight(h vmPromotionHost) error {
	switch {
	case h.Phase != vmStopped:
		return fmt.Errorf("the Linux system must be shut down cleanly before it can start directly; it is %s", h.Phase)
	case h.LaunchErr != nil:
		return fmt.Errorf("the Linux disk is not ready for a direct start: %w", h.LaunchErr)
	case h.ReleasedErr != nil:
		return fmt.Errorf("the Linux disk is still in use: %w", h.ReleasedErr)
	case !h.UEFI:
		return fmt.Errorf("this PC does not start in UEFI mode, so Linux cannot be started directly")
	case h.PendingReboot:
		return fmt.Errorf("Windows has a restart pending; restart Windows before starting Linux directly")
	case h.Hibernated:
		return fmt.Errorf("Windows is hibernated; Linux would damage the files Windows keeps in memory. Start and shut down Windows fully first")
	case h.FastStartup:
		return fmt.Errorf("Windows Fast Startup is on; turn it off before starting Linux directly")
	case h.BitLocker != "off":
		return fmt.Errorf("the drive that holds the Linux disk is encrypted with BitLocker (%s) or its state is unknown; Linux cannot read it", h.BitLocker)
	case !h.HostVolumeNTFS:
		return fmt.Errorf("the drive that holds the Linux disk is not a readable NTFS drive")
	}
	return nil
}

type vmChainStage struct{ src, rel string }

// vmPromotionStages lists, in copy order, every file the direct start puts on
// the host ESP. The source names are those of the verified export.
func vmPromotionStages() []vmChainStage {
	return []vmChainStage{
		{"shimx64.efi", "EFI/fedora/shimx64.efi"},
		{"grubx64.efi", "EFI/fedora/grubx64.efi"},
		{"mmx64.efi", "EFI/fedora/mmx64.efi"},
		{"kernel", "EFI/wootc/phase2-vmlinuz"},
		{"native-initramfs", "EFI/wootc/phase2-initramfs.img"},
		{"grub.cfg", "EFI/fedora/grub.cfg"},
		{"grub.cfg", "EFI/redhat/grub.cfg"},
		{"grub.cfg", "EFI/wootc/grub.cfg"},
	}
}

// stageVMPromotionESP copies the verified export onto the ESP at espPath and
// returns the ESP-relative path and SHA-256 of every file it staged. It
// repeats the installer's foreign-bootloader guards first (D1, D1b, D1c) and
// changes nothing when one refuses. The export's files were verified when it
// was unpacked; they are hashed again here, so a change on disk since then
// stops the copy.
func stageVMPromotionESP(espPath, exportDir string, freeBytes int64) (map[string]string, error) {
	for _, vendor := range []string{"fedora", "redhat"} {
		data, err := os.ReadFile(filepath.Join(espPath, "EFI", vendor, "grub.cfg"))
		if os.IsNotExist(err) {
			continue
		}
		if err != nil {
			return nil, fmt.Errorf("cannot read EFI\\%s\\grub.cfg to prove it is not another system's: %w", vendor, err)
		}
		if !strings.Contains(string(data), wootcGrubOwnership) {
			return nil, foreignStartupFiles("this PC already has a Linux bootloader at EFI\\%s — "+
				"starting Linux directly would break it. Dual-boot alongside an existing "+
				"Linux install is not supported yet", vendor)
		}
	}
	var stages []vmChainStage
	sources := map[string]string{}
	var need int64
	for _, s := range vmPromotionStages() {
		path := filepath.Join(exportDir, s.src)
		info, err := os.Lstat(path)
		if err != nil {
			if os.IsNotExist(err) && vmBootChainOptional(s.src) {
				continue
			}
			return nil, fmt.Errorf("the verified export lacks %s: %w", s.src, err)
		}
		if !info.Mode().IsRegular() {
			return nil, fmt.Errorf("the verified export member %s is not a regular file", s.src)
		}
		if _, seen := sources[s.src]; !seen {
			hash, err := hashFile(path)
			if err != nil {
				return nil, err
			}
			sources[s.src] = hash
		}
		need += info.Size()
		stages = append(stages, s)
	}
	rels := make([]string, 0, len(stages))
	var guarded []string
	for _, s := range stages {
		rels = append(rels, filepath.FromSlash(s.rel))
		// A vendor grub.cfg was vouched for by its marker above; the
		// ownership list does not name every wootc-written one (setupSignedChain).
		if s.src != "grub.cfg" || s.rel == "EFI/wootc/grub.cfg" {
			guarded = append(guarded, filepath.FromSlash(s.rel))
		}
	}
	if err := guardESPDestinations(espPath, guarded); err != nil {
		return nil, err
	}
	if free := creditOverwritten(espPath, freeBytes, rels); free < need+vmPromotionESPSlack {
		return nil, fmt.Errorf("the EFI system partition is too small: it has %d MB free but starting Linux directly needs %d MB",
			free>>20, (need+vmPromotionESPSlack)>>20)
	}
	for _, s := range stages {
		dst := filepath.Join(espPath, filepath.FromSlash(s.rel))
		if err := os.MkdirAll(filepath.Dir(dst), 0o755); err != nil {
			return nil, err
		}
		if err := stageESPFile(espPath, s.rel, func() error {
			if err := copyFileSynced(filepath.Join(exportDir, s.src), dst); err != nil {
				return fmt.Errorf("copy %s: %w", s.src, err)
			}
			return nil
		}); err != nil {
			return nil, err
		}
	}
	staged := make(map[string]string, len(stages))
	for _, s := range stages {
		got, err := hashFile(filepath.Join(espPath, filepath.FromSlash(s.rel)))
		if err != nil {
			return nil, fmt.Errorf("staged boot file %s is not readable: %w", s.rel, err)
		}
		if !strings.EqualFold(got, sources[s.src]) {
			return nil, fmt.Errorf("staged boot file %s differs from the verified export", s.rel)
		}
		staged[normalizeESPPath(s.rel)] = got
	}
	return staged, nil
}

// armVMDirectStart stages the chain and arms a one-time firmware start of it.
// prepare runs after staging and before the first firmware change: it registers
// the recovery tasks and returns the transaction's environment. The one-shot is
// the last change; a failure anywhere before it leaves Windows as it was
// (boot_txn.go rolls the firmware entry back; staged ESP files stay inert and
// owned). undo removes what prepare left behind (recovery tasks, armed.json);
// it runs after any failure unless the firmware rollback is unconfirmed, when
// those records stay so that the next Windows start finishes the rollback.
func armVMDirectStart(espPath, exportDir string, freeBytes int64, prepare func(staged map[string]string) (bootChainEnv, error), undo func()) (BootTxn, error) {
	staged, err := stageVMPromotionESP(espPath, exportDir, freeBytes)
	if err != nil {
		return BootTxn{}, err
	}
	failed := func(txn BootTxn, err error) (BootTxn, error) {
		if txn.Phase != txnRollbackUnconfirmed && undo != nil {
			undo()
		}
		return txn, err
	}
	env, err := prepare(staged)
	if err != nil {
		return failed(BootTxn{}, err)
	}
	txn, err := beginBootChainTxn(env, vmDirectStartLoader, staged)
	if err != nil {
		return failed(txn, err)
	}
	if txn, err = armBootChainTxn(env, txn); err != nil {
		return failed(txn, err)
	}
	return txn, nil
}

// vmHostVolume is the volume of the disk path as the BitLocker and NTFS
// probes take it: a drive letter and a colon, and nothing else.
func vmHostVolume(diskPath string) (string, error) {
	if len(diskPath) < 3 || diskPath[1] != ':' || !(diskPath[0] >= 'A' && diskPath[0] <= 'Z' || diskPath[0] >= 'a' && diskPath[0] <= 'z') ||
		(diskPath[2] != '\\' && diskPath[2] != '/') {
		return "", fmt.Errorf("the Linux disk %q is not on a drive with a letter", diskPath)
	}
	return strings.ToUpper(diskPath[:2]), nil
}

func vmStagedFiles(staged map[string]string) []string {
	files := make([]string, 0, len(staged))
	for rel := range staged {
		files = append(files, rel)
	}
	sort.Strings(files)
	return files
}
