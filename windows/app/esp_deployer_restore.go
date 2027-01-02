package main

import (
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strings"
)

// ── Putting the installer's boot files back after a cut in the deployer ──────
//
// The deployer deletes its own initramfs from the EFI partition and writes the
// Phase 2 files there. If the power is cut in that window, the exit trap that
// undoes the staging never runs (esp_staging_rollback in phase2-overlay.sh):
// state.json stays "deploying", and the app offers Try again and Repair boot.
// Both start from an EFI partition that cannot start the deployer, or that has
// no room left for the files of this install's own earlier attempt.
//
// ensureDeployerStartable is the app-side equivalent of that rollback. It
// compares the partition with the canonical copies in the install directory,
// removes this install's own Phase 2 files, and puts back what differs. It
// writes nothing until every check has passed, and it never touches a file
// that this install does not own.

// phase2LeftoverFiles are the files that only a deployer in Phase 2 writes to
// EFI\wootc. They are never part of the installer's boot chain.
var phase2LeftoverFiles = []string{
	"EFI/wootc/phase2-vmlinuz", "EFI/wootc/phase2-initramfs.img",
	"EFI/wootc/phase2-overlay.cpio",
}

// transientClaims are the paths that deploy.sh claims in wootc-owned.txt
// before it writes them in Phase 2 and that ensureDeployerStartable removes.
// After a power cut the claim can outlive the file, or never have had one.
var transientClaims = append(append([]string{}, phase2LeftoverFiles...), "loader/entries/wootc.conf")

// stagedOwnedHashes hashes the owned files on the partition, by path. A claim
// for a transient Phase 2 path with no file on the partition names nothing to
// hash and is left out. Any other claimed file that cannot be read is an
// error, because the chain cannot be proven without it.
func stagedOwnedHashes(espPath string, owned map[string]bool) (map[string]string, error) {
	transient := map[string]bool{}
	for _, rel := range transientClaims {
		transient[normalizeESPPath(rel)] = true
	}
	staged := make(map[string]string, len(owned))
	for f := range owned {
		full := resolveESPPath(espPath, f)
		if transient[f] {
			if _, err := os.Lstat(full); errors.Is(err, os.ErrNotExist) {
				continue
			}
		}
		h, err := hashFile(full)
		if err != nil {
			return nil, fmt.Errorf("staged boot file %s is not readable: %w", f, err)
		}
		staged[f] = h
	}
	return staged, nil
}

const phase2EntryInitrdGlob = "EFI/wootc/bootc_composefs-*"

// deployerRestoreError is the refusal to arm the deployer because the EFI
// partition cannot be made to start it.
type deployerRestoreError struct{ cause error }

func (e *deployerRestoreError) Error() string {
	return fmt.Sprintf("Windows is still the default system, and the Linux installer was not armed. "+
		"The files that start it could not be put back on the EFI partition: %v. "+
		"Repair the startup entry, or remove the installation", e.cause)
}

func (e *deployerRestoreError) Unwrap() error { return e.cause }

// signedChainDestinations are the files setupSignedChain copies over.
var signedChainDestinations = []string{
	"EFI/fedora/shimx64.efi", "EFI/fedora/grubx64.efi", "EFI/fedora/mmx64.efi",
	"EFI/wootc/deployer-vmlinuz", "EFI/wootc/deployer-initramfs.img",
}

// creditOverwritten adds to free the size of the files in rels that already
// exist under espPath: copying over them reuses their space. Those files are
// this install's own (guardESPDestinations ran), often put back just before.
func creditOverwritten(espPath string, free int64, rels []string) int64 {
	for _, rel := range rels {
		if st, err := os.Stat(filepath.Join(espPath, filepath.FromSlash(rel))); err == nil && st.Mode().IsRegular() {
			free += st.Size()
		}
	}
	return free
}

type restoreCopy struct{ rel, src, hash string }

type restoreMenu struct{ rel, content string }

type deployerRestorePlan struct {
	remove  []string
	copies  []restoreCopy
	menus   []restoreMenu
	changes bool
}

// ensureDeployerStartable makes the EFI partition at espPath able to start the
// deployer, or says why it cannot. armedKnown is false when armed.json could
// not be read: the install choices and recorded hashes are then unknown, so
// only the deployer pair is restored and the menus are checked for the
// installer's marker. Recorded files with no copy in the install folder (the
// systemd-boot chain) must match their record, unless a repair stages them
// again afterwards (verifyRecorded false).
func ensureDeployerStartable(espPath, installDir string, armed ArmedState, armedKnown, verifyRecorded bool) error {
	plan, err := planDeployerRestore(espPath, installDir, armed, armedKnown, verifyRecorded)
	if err != nil {
		return &deployerRestoreError{err}
	}
	if err := plan.apply(espPath); err != nil {
		return &deployerRestoreError{err}
	}
	return nil
}

func planDeployerRestore(espPath, installDir string, armed ArmedState, armedKnown, verifyRecorded bool) (deployerRestorePlan, error) {
	var plan deployerRestorePlan
	owned, err := readESPOwnership(espPath)
	if err != nil {
		return plan, fmt.Errorf("the record of which EFI files belong to %s cannot be read (%w)", productName(), err)
	}
	recorded := map[string]string{}
	for f, h := range armed.EspFileHashes {
		recorded[normalizeESPPath(f)] = h
	}
	esp := func(rel string) string { return filepath.Join(espPath, filepath.FromSlash(rel)) }

	type source struct {
		name, rel string
		optional  bool
	}
	sources := []source{
		{"deployer-vmlinuz", "EFI/wootc/deployer-vmlinuz", false},
		{"deployer-initramfs.img", "EFI/wootc/deployer-initramfs.img", false},
	}
	systemd := armed.Bootloader == "systemd-boot"
	if !armedKnown {
		systemd = detectSystemdChain(espPath, owned)
	}
	// Without armed.json the chain is restored only when this install claimed
	// its Fedora shim: deploy.sh overwrites those binaries with the target's.
	if !systemd && (armedKnown || owned[normalizeESPPath("EFI/fedora/shimx64.efi")]) {
		sources = append(sources,
			source{"shimx64.efi", "EFI/fedora/shimx64.efi", false},
			source{"grubx64.efi", "EFI/fedora/grubx64.efi", false},
			source{"mmx64.efi", "EFI/fedora/mmx64.efi", true})
	}

	handled := map[string]bool{}
	for _, rel := range phase2LeftoverFiles {
		handled[normalizeESPPath(rel)] = true
	}
	var guarded []string
	for _, s := range sources {
		handled[normalizeESPPath(s.rel)] = true
		src := filepath.Join(installDir, s.name)
		st, err := os.Stat(src)
		if s.optional && errors.Is(err, os.ErrNotExist) {
			continue
		}
		if err != nil || !st.Mode().IsRegular() || st.Size() == 0 {
			return plan, fmt.Errorf("the copy of %s in the install folder is missing or empty", s.name)
		}
		want, err := hashFile(src)
		if err != nil {
			return plan, fmt.Errorf("the copy of %s in the install folder cannot be read", s.name)
		}
		if r := recorded[normalizeESPPath(s.rel)]; r != "" && r != want {
			return plan, fmt.Errorf("the copy of %s in the install folder is not the file that was recorded when the installation was prepared", s.name)
		}
		guarded = append(guarded, filepath.FromSlash(s.rel))
		if have, err := hashFile(esp(s.rel)); err != nil || have != want {
			plan.copies = append(plan.copies, restoreCopy{s.rel, src, want})
		}
	}
	// A path that exists and is not this install's stops everything, before
	// any write.
	if err := guardESPDestinations(espPath, guarded); err != nil {
		return plan, err
	}
	// Recorded files with no canonical copy (the systemd-boot chain) can only
	// be verified.
	for f, want := range recorded {
		// Menus, Phase 2 files and the install folder's own copies are
		// rewritten or removed below: a change there is not a refusal.
		if !verifyRecorded || handled[f] || want == "" || !strings.HasPrefix(f, "efi/systemd/") {
			continue
		}
		if have, err := hashFile(resolveESPPath(espPath, f)); err != nil || have != want {
			return plan, fmt.Errorf("the boot file %s on the EFI partition no longer matches the recorded copy, and there is no other copy to restore it from", f)
		}
	}

	menus, err := planDeployerMenus(espPath, armed, armedKnown, systemd, owned)
	if err != nil {
		return plan, err
	}
	for _, m := range menus {
		plan.menus = append(plan.menus, restoreMenu{m.rel, m.content})
	}

	for _, rel := range phase2LeftoverFiles {
		if _, err := os.Lstat(esp(rel)); err == nil {
			plan.remove = append(plan.remove, esp(rel))
		}
	}
	if matches, _ := filepath.Glob(esp(phase2EntryInitrdGlob)); len(matches) > 0 {
		plan.remove = append(plan.remove, matches...)
	}
	// A menu that the deployer was replacing when the power went. The menu
	// itself may be empty or gone by then, so the active chain's own menus
	// count as ours too.
	planned := map[string]bool{}
	for _, m := range plan.menus {
		planned[m.rel] = true
	}
	active := map[string]bool{"EFI/fedora/grub.cfg": !systemd, "EFI/redhat/grub.cfg": !systemd,
		"EFI/wootc/grub.cfg": !systemd, "loader/loader.conf": systemd}
	for _, rel := range []string{"EFI/fedora/grub.cfg", "EFI/redhat/grub.cfg", "EFI/wootc/grub.cfg", "loader/loader.conf"} {
		if _, err := os.Lstat(esp(rel + ".new")); err != nil {
			continue
		}
		ours := menuIsOurs(esp(rel)) ||
			(active[rel] && (planned[rel] || owned[normalizeESPPath(rel)] || rel == "EFI/wootc/grub.cfg"))
		if ours {
			plan.remove = append(plan.remove, esp(rel+".new"))
		}
	}
	if systemd && owned[normalizeESPPath("loader/entries/wootc.conf")] {
		if _, err := os.Lstat(esp("loader/entries/wootc.conf")); err == nil {
			plan.remove = append(plan.remove, esp("loader/entries/wootc.conf"))
		}
	}
	plan.changes = len(plan.remove)+len(plan.copies)+len(plan.menus) > 0
	return plan, nil
}

// detectSystemdChain tells the systemd-boot installer chain from the GRUB one
// when armed.json is gone: it has the deployer loader entry or the claimed
// systemd-boot binary, and no claimed Fedora shim.
func detectSystemdChain(espPath string, owned map[string]bool) bool {
	if owned[normalizeESPPath("EFI/fedora/shimx64.efi")] {
		return false
	}
	if owned[normalizeESPPath("EFI/systemd/systemd-bootx64.efi")] {
		return true
	}
	if owned[normalizeESPPath("EFI/systemd/shimx64.efi")] || owned[normalizeESPPath("EFI/systemd/grubx64.efi")] {
		return true
	}
	// deploy.sh removes the deployer entry, and leaves its own behind.
	for _, rel := range []string{"loader/entries/wootc-deployer.conf", "loader/entries/wootc.conf"} {
		if _, err := os.Lstat(filepath.Join(espPath, filepath.FromSlash(rel))); err == nil {
			return true
		}
	}
	data, err := os.ReadFile(filepath.Join(espPath, "loader", "loader.conf"))
	return err == nil && strings.Contains(string(data), wootcGrubOwnership)
}

// intactDeployerGrubMenu recognises a complete installer grub menu when the
// install choices are unknown and it cannot be rebuilt.
func intactDeployerGrubMenu(content string) bool {
	return strings.HasPrefix(content, wootcGrubMarker) && strings.HasSuffix(content, "}\n") &&
		strings.Contains(content, "\nmenuentry ") &&
		strings.Contains(content, "\n    linux /EFI/wootc/deployer-vmlinuz ") &&
		strings.Contains(content, "\n    initrd /EFI/wootc/deployer-initramfs.img\n")
}

// intactDeployerEntry recognises a complete installer loader entry when the
// install choices are unknown and it cannot be rebuilt.
func intactDeployerEntry(content string) bool {
	return strings.HasPrefix(content, "title ") && strings.HasSuffix(content, "\n") &&
		strings.Contains(content, "\nlinux /EFI/wootc/deployer-vmlinuz\n") &&
		strings.Contains(content, "\ninitrd /EFI/wootc/deployer-initramfs.img\n") &&
		strings.Contains(content, "\noptions wootc.image=") &&
		strings.Contains(content, "wootc.bootloader=systemd")
}

// resolveESPPath finds rel under espPath whatever the case of its parts: the
// ownership record keeps lower-case paths, and a FAT volume does not care.
func resolveESPPath(espPath, rel string) string {
	cur := espPath
	for _, part := range strings.Split(normalizeESPPath(rel), "/") {
		entries, err := os.ReadDir(cur)
		if err != nil {
			return filepath.Join(cur, part)
		}
		next := filepath.Join(cur, part)
		for _, e := range entries {
			if strings.EqualFold(e.Name(), part) {
				next = filepath.Join(cur, e.Name())
				break
			}
		}
		cur = next
	}
	return cur
}

// menuIsOurs reads a menu path for the leftover-file rule only: absent or
// unreadable is "not ours".
func menuIsOurs(path string) bool {
	data, err := os.ReadFile(path)
	return err == nil && strings.Contains(string(data), wootcGrubOwnership)
}

type menuSpec struct {
	rel, expected string
	// allowEmpty: the directory is this install's, so an empty file is its
	// own half-written menu.
	allowEmpty bool
	// nameIsOurs: no other system writes this file name.
	nameIsOurs bool
	// create: write the menu when it is absent.
	create bool
	// recognise: with no expected text, what an intact menu looks like.
	recognise func(string) bool
	// required: an absent menu that cannot be rebuilt is a refusal.
	required bool
}

func planDeployerMenus(espPath string, armed ArmedState, armedKnown, systemd bool, owned map[string]bool) ([]restoreMenu, error) {
	var cfg InstallConfig
	var cfgErr error = errors.New("the install choices were not recorded")
	if armedKnown {
		cfg, cfgErr = repairConfigFromArmed(armed)
	}
	var specs []menuSpec
	if systemd {
		var entry string
		if cfgErr == nil {
			var err error
			if entry, err = systemdBootEntry(cfg); err != nil {
				return nil, err
			}
		}
		// loader.conf needs no install choices. The entry does, so without
		// them it can only be recognised.
		specs = []menuSpec{
			{rel: "loader/loader.conf", expected: deployerLoaderConf, create: true,
				allowEmpty: owned["loader/loader.conf"]},
			{rel: "loader/entries/wootc-deployer.conf", expected: entry, allowEmpty: true, nameIsOurs: true,
				create: entry != "", recognise: intactDeployerEntry, required: true},
		}
	} else {
		var menu string
		if cfgErr == nil {
			var err error
			if menu, err = signedChainMenu(cfg); err != nil {
				return nil, err
			}
		}
		fedoraIsOurs := owned[normalizeESPPath("EFI/fedora/shimx64.efi")]
		specs = []menuSpec{
			{rel: "EFI/fedora/grub.cfg", expected: menu, allowEmpty: fedoraIsOurs || owned["efi/fedora/grub.cfg"],
				create: fedoraIsOurs && menu != "", recognise: intactDeployerGrubMenu,
				required: fedoraIsOurs},
			{rel: "EFI/redhat/grub.cfg", expected: menu, allowEmpty: owned["efi/redhat/grub.cfg"],
				recognise: intactDeployerGrubMenu},
			{rel: "EFI/wootc/grub.cfg", expected: menu, allowEmpty: true, nameIsOurs: true, create: menu != "",
				recognise: intactDeployerGrubMenu},
		}
	}

	var writes []restoreMenu
	sawInstallerMenu := false
	for _, sp := range specs {
		data, err := os.ReadFile(filepath.Join(espPath, filepath.FromSlash(sp.rel)))
		if errors.Is(err, os.ErrNotExist) {
			if sp.create {
				writes = append(writes, restoreMenu{sp.rel, sp.expected})
			} else if sp.required && sp.expected == "" {
				return nil, fmt.Errorf("the boot menu %s is missing, and it cannot be rebuilt because the install choices were not recorded", sp.rel)
			}
			continue
		}
		if err != nil {
			return nil, fmt.Errorf("the boot menu %s cannot be read", sp.rel)
		}
		content := string(data)
		if sp.expected == "" {
			// Without the install choices the menu cannot be rebuilt, only
			// recognised.
			ok := strings.Contains(content, wootcGrubMarker)
			if sp.recognise != nil {
				ok = sp.recognise(content)
			}
			if !ok {
				return nil, fmt.Errorf("the boot menu %s is not the installer's menu, and it cannot be rebuilt because the install choices were not recorded", sp.rel)
			}
			sawInstallerMenu = true
			continue
		}
		if content == sp.expected {
			continue
		}
		ours := sp.nameIsOurs || strings.Contains(content, wootcGrubOwnership) ||
			(content == "" && sp.allowEmpty) ||
			(content != "" && strings.HasPrefix(sp.expected, content))
		if !ours {
			return nil, foreignStartupFiles("this PC's EFI boot partition has a boot menu at %s that %s did not "+
				"write, so %s left it as it was", sp.rel, productName(), productName())
		}
		writes = append(writes, restoreMenu{sp.rel, sp.expected})
	}
	if cfgErr != nil && !sawInstallerMenu {
		return nil, errors.New("no installer boot menu was found, and it cannot be rebuilt because the install choices were not recorded")
	}
	return writes, nil
}

func (p deployerRestorePlan) apply(espPath string) error {
	if !p.changes {
		return nil
	}
	// First, because the partition may be full of this install's own files.
	for _, path := range p.remove {
		if err := os.Remove(path); err != nil && !errors.Is(err, os.ErrNotExist) {
			return fmt.Errorf("removing %s: %w", filepath.Base(path), err)
		}
	}
	for _, c := range p.copies {
		dst := filepath.Join(espPath, filepath.FromSlash(c.rel))
		if err := os.MkdirAll(filepath.Dir(dst), 0o755); err != nil {
			return err
		}
		if err := stageESPFile(espPath, filepath.FromSlash(c.rel), func() error { return copyFileSynced(c.src, dst) }); err != nil {
			return fmt.Errorf("putting %s back: %w", c.rel, err)
		}
		if got, err := hashFile(dst); err != nil || got != c.hash {
			return fmt.Errorf("%s was written back but does not match its copy", c.rel)
		}
	}
	for _, m := range p.menus {
		dst := filepath.Join(espPath, filepath.FromSlash(m.rel))
		if err := os.MkdirAll(filepath.Dir(dst), 0o755); err != nil {
			return err
		}
		if err := writeFileSynced(dst, m.content); err != nil {
			return fmt.Errorf("putting the boot menu %s back: %w", m.rel, err)
		}
		if got, err := os.ReadFile(dst); err != nil || string(got) != m.content {
			return fmt.Errorf("the boot menu %s was written back but does not read back", m.rel)
		}
	}
	return nil
}

// copyFileSynced copies src to dst and flushes it to the device: the partition
// is about to be restarted from.
func copyFileSynced(src, dst string) error {
	in, err := os.Open(src)
	if err != nil {
		return err
	}
	defer in.Close()
	out, err := os.Create(dst)
	if err != nil {
		return err
	}
	if _, err := io.Copy(out, in); err != nil {
		out.Close()
		return err
	}
	if err := out.Sync(); err != nil {
		out.Close()
		return err
	}
	return out.Close()
}
