package main

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// A simulated EFI partition after the installer staged it: the deployer pair
// and the signed chain, the menus, and an ownership manifest. armed records
// the hashes as configureBCD does.
type restoreRig struct {
	esp, install string
	armed        ArmedState
	cfg          InstallConfig
}

const testImageRef = "ghcr.io/tuna-os/yellowfin:gnome"

func newRestoreRig(t *testing.T, bootloader string) *restoreRig {
	t.Helper()
	r := &restoreRig{esp: t.TempDir(), install: t.TempDir()}
	r.armed = ArmedState{
		ImageRef:      testImageRef,
		Bootloader:    bootloader,
		BootParams:    &ArmedBootParams{Encryption: "none", Hostname: "host"},
		EspFileHashes: map[string]string{},
	}
	cfg, err := repairConfigFromArmed(r.armed)
	if err != nil {
		t.Fatal(err)
	}
	r.cfg = cfg

	files := map[string]string{
		"EFI/wootc/deployer-vmlinuz":       "kernel",
		"EFI/wootc/deployer-initramfs.img": "initramfs",
		"EFI/systemd/systemd-bootx64.efi":  "loader",
		"EFI/fedora/shimx64.efi":           "shim",
		"EFI/fedora/grubx64.efi":           "grub",
		"EFI/fedora/mmx64.efi":             "mok",
	}
	if bootloader == "systemd-boot" {
		delete(files, "EFI/fedora/shimx64.efi")
		delete(files, "EFI/fedora/grubx64.efi")
		delete(files, "EFI/fedora/mmx64.efi")
	} else {
		delete(files, "EFI/systemd/systemd-bootx64.efi")
	}
	for rel, content := range files {
		writeFile(t, filepath.Join(r.esp, filepath.FromSlash(rel)), content)
		name := filepath.Base(rel)
		if strings.HasPrefix(rel, "EFI/systemd/") {
			name = "" // no copy in the install folder
		}
		if name != "" {
			writeFile(t, filepath.Join(r.install, name), content)
		}
		if err := recordESPOwnership(r.esp, []string{rel}); err != nil {
			t.Fatal(err)
		}
		h, err := hashFile(filepath.Join(r.esp, filepath.FromSlash(rel)))
		if err != nil {
			t.Fatal(err)
		}
		r.armed.EspFiles = append(r.armed.EspFiles, normalizeESPPath(rel))
		r.armed.EspFileHashes[normalizeESPPath(rel)] = h
	}
	if bootloader == "systemd-boot" {
		entry, err := systemdBootEntry(cfg)
		if err != nil {
			t.Fatal(err)
		}
		writeFile(t, filepath.Join(r.esp, "loader", "loader.conf"), deployerLoaderConf)
		writeFile(t, filepath.Join(r.esp, "loader", "entries", "wootc-deployer.conf"), entry)
		return r
	}
	menu, err := signedChainMenu(cfg)
	if err != nil {
		t.Fatal(err)
	}
	for _, rel := range []string{"EFI/fedora/grub.cfg", "EFI/redhat/grub.cfg", "EFI/wootc/grub.cfg"} {
		writeFile(t, filepath.Join(r.esp, filepath.FromSlash(rel)), menu)
	}
	return r
}

func (r *restoreRig) path(rel string) string { return filepath.Join(r.esp, filepath.FromSlash(rel)) }

func (r *restoreRig) read(t *testing.T, rel string) string {
	t.Helper()
	b, err := os.ReadFile(r.path(rel))
	if err != nil {
		t.Fatal(err)
	}
	return string(b)
}

func (r *restoreRig) ensure() error {
	return ensureDeployerStartable(r.esp, r.install, r.armed, true, true)
}

// snapshot lists every file on the partition with its content.
func (r *restoreRig) snapshot(t *testing.T) map[string]string {
	t.Helper()
	out := map[string]string{}
	err := filepath.WalkDir(r.esp, func(p string, d os.DirEntry, err error) error {
		if err != nil || d.IsDir() {
			return err
		}
		b, err := os.ReadFile(p)
		out[p] = string(b)
		return err
	})
	if err != nil {
		t.Fatal(err)
	}
	return out
}

func sameSnapshot(a, b map[string]string) bool {
	if len(a) != len(b) {
		return false
	}
	for k, v := range a {
		if w, ok := b[k]; !ok || w != v {
			return false
		}
	}
	return true
}

// The deployer removes its initramfs first. A power cut after that leaves the
// partition unable to start it, with state.json still "deploying".
func TestDeployerInitramfsMissingIsPutBack(t *testing.T) {
	r := newRestoreRig(t, "auto")
	if err := os.Remove(r.path("EFI/wootc/deployer-initramfs.img")); err != nil {
		t.Fatal(err)
	}
	if err := r.ensure(); err != nil {
		t.Fatalf("ensureDeployerStartable: %v", err)
	}
	if got := r.read(t, "EFI/wootc/deployer-initramfs.img"); got != "initramfs" {
		t.Errorf("initramfs on the ESP = %q, want the install folder copy", got)
	}
	h, _ := hashFile(r.path("EFI/wootc/deployer-initramfs.img"))
	if h != r.armed.EspFileHashes[normalizeESPPath("EFI/wootc/deployer-initramfs.img")] {
		t.Error("the restored file does not match the recorded hash")
	}
	owned, _ := readESPOwnership(r.esp)
	if !owned["efi/wootc/deployer-initramfs.img"] {
		t.Error("the restored file is not claimed in the ownership manifest")
	}
}

// Half-written Phase 2 files take the room that the deployer pair needs, and
// the deployer kernel may be gone too.
func TestPartialPhase2FilesAreRemovedFirst(t *testing.T) {
	r := newRestoreRig(t, "auto")
	for _, rel := range []string{"EFI/wootc/deployer-initramfs.img", "EFI/wootc/deployer-vmlinuz"} {
		os.Remove(r.path(rel))
	}
	for _, rel := range []string{"EFI/wootc/phase2-vmlinuz", "EFI/wootc/phase2-initramfs.img", "EFI/wootc/phase2-overlay.cpio", "EFI/wootc/bootc_composefs-abc.img"} {
		writeFile(t, r.path(rel), "partial")
	}
	if err := r.ensure(); err != nil {
		t.Fatalf("ensureDeployerStartable: %v", err)
	}
	for _, rel := range []string{"EFI/wootc/phase2-vmlinuz", "EFI/wootc/phase2-initramfs.img", "EFI/wootc/phase2-overlay.cpio", "EFI/wootc/bootc_composefs-abc.img"} {
		if _, err := os.Stat(r.path(rel)); !os.IsNotExist(err) {
			t.Errorf("%s was left on the ESP", rel)
		}
	}
	if r.read(t, "EFI/wootc/deployer-vmlinuz") != "kernel" || r.read(t, "EFI/wootc/deployer-initramfs.img") != "initramfs" {
		t.Error("the deployer pair is not back")
	}
}

// A menu cut off mid-write, and the Phase 2 menu of the deployer, both name
// files that the installer chain does not have.
func TestHalfWrittenAndPhase2MenusAreReplaced(t *testing.T) {
	r := newRestoreRig(t, "auto")
	want, _ := signedChainMenu(r.cfg)
	writeFile(t, r.path("EFI/fedora/grub.cfg"), want[:len(want)/2])
	writeFile(t, r.path("EFI/redhat/grub.cfg"), "# wootc Phase 2 — boot installed system\nmenuentry \"Linux\" {}\n")
	writeFile(t, r.path("EFI/wootc/grub.cfg"), "")
	writeFile(t, r.path("EFI/fedora/grub.cfg.new"), "partial")
	if err := r.ensure(); err != nil {
		t.Fatalf("ensureDeployerStartable: %v", err)
	}
	for _, rel := range []string{"EFI/fedora/grub.cfg", "EFI/redhat/grub.cfg", "EFI/wootc/grub.cfg"} {
		if got := r.read(t, rel); got != want {
			t.Errorf("%s is not the installer menu: %q", rel, got)
		}
	}
	if _, err := os.Stat(r.path("EFI/fedora/grub.cfg.new")); !os.IsNotExist(err) {
		t.Error("the half-written grub.cfg.new was left")
	}
}

func TestSystemdBootPhase2MenuIsReplaced(t *testing.T) {
	r := newRestoreRig(t, "systemd-boot")
	os.Remove(r.path("EFI/wootc/deployer-initramfs.img"))
	writeFile(t, r.path("loader/loader.conf"), "# wootc\ndefault wootc.conf\n")
	writeFile(t, r.path("loader/entries/wootc.conf"), "title phase 2\n")
	if err := recordESPOwnership(r.esp, []string{"loader/entries/wootc.conf"}); err != nil {
		t.Fatal(err)
	}
	if err := r.ensure(); err != nil {
		t.Fatalf("ensureDeployerStartable: %v", err)
	}
	if r.read(t, "loader/loader.conf") != deployerLoaderConf {
		t.Error("loader.conf is not the installer's")
	}
	if _, err := os.Stat(r.path("loader/entries/wootc.conf")); !os.IsNotExist(err) {
		t.Error("the Phase 2 entry was left")
	}
	if r.read(t, "EFI/wootc/deployer-initramfs.img") != "initramfs" {
		t.Error("initramfs not back")
	}
}

// Another system's files are never replaced. Every case leaves the partition
// as it was, even the leftovers that this install could have removed.
func TestForeignFilesRefuseAndChangeNothing(t *testing.T) {
	cases := map[string]func(r *restoreRig, t *testing.T){
		"another Linux's grub.cfg": func(r *restoreRig, t *testing.T) {
			writeFile(t, r.path("EFI/fedora/grub.cfg"), "set root=(hd0,gpt2)\nmenuentry \"Fedora\" {}\n")
		},
		"another Linux's redhat grub.cfg": func(r *restoreRig, t *testing.T) {
			writeFile(t, r.path("EFI/redhat/grub.cfg"), "menuentry \"RHEL\" {}\n")
		},
		"a shim that was not claimed": func(r *restoreRig, t *testing.T) {
			writeFile(t, r.path("EFI/fedora/shimx64.efi"), "someone else's shim")
			os.Remove(r.path("EFI/fedora/grub.cfg"))
			if err := os.WriteFile(espManifestPath(r.esp), []byte("efi/wootc/deployer-vmlinuz\n"), 0o644); err != nil {
				t.Fatal(err)
			}
		},
	}
	for name, setup := range cases {
		t.Run(name, func(t *testing.T) {
			r := newRestoreRig(t, "auto")
			os.Remove(r.path("EFI/wootc/deployer-initramfs.img"))
			writeFile(t, r.path("EFI/wootc/phase2-vmlinuz"), "partial")
			setup(r, t)
			before := r.snapshot(t)
			err := r.ensure()
			if err == nil {
				t.Fatal("expected a refusal")
			}
			if !strings.Contains(err.Error(), "Windows is still the default") {
				t.Errorf("the message does not say where Windows stands: %v", err)
			}
			if !sameSnapshot(before, r.snapshot(t)) {
				t.Error("the refusal changed the partition")
			}
		})
	}
}

// The install folder copy must be the file that was recorded, or the chain on
// the ESP would no longer match armed.json.
func TestChangedInstallCopyRefuses(t *testing.T) {
	r := newRestoreRig(t, "auto")
	os.Remove(r.path("EFI/wootc/deployer-initramfs.img"))
	writeFile(t, filepath.Join(r.install, "deployer-initramfs.img"), "another build")
	if err := r.ensure(); err == nil {
		t.Fatal("expected a refusal")
	}
	if _, err := os.Stat(r.path("EFI/wootc/deployer-initramfs.img")); !os.IsNotExist(err) {
		t.Error("a file that does not match the record was written")
	}
}

func TestIntactPartitionIsNotTouched(t *testing.T) {
	r := newRestoreRig(t, "auto")
	before := r.snapshot(t)
	if err := r.ensure(); err != nil {
		t.Fatalf("ensureDeployerStartable: %v", err)
	}
	if !sameSnapshot(before, r.snapshot(t)) {
		t.Error("an intact partition was changed")
	}
}

// Without armed.json the install choices are unknown: the pair is restored and
// an installer menu is recognised, a Phase 2 menu is not.
func TestWithoutTheRecordOnlyThePairIsRestored(t *testing.T) {
	r := newRestoreRig(t, "auto")
	os.Remove(r.path("EFI/wootc/deployer-initramfs.img"))
	if err := ensureDeployerStartable(r.esp, r.install, ArmedState{}, false, true); err != nil {
		t.Fatalf("ensureDeployerStartable: %v", err)
	}
	if r.read(t, "EFI/wootc/deployer-initramfs.img") != "initramfs" {
		t.Error("initramfs not back")
	}
	writeFile(t, r.path("EFI/fedora/grub.cfg"), "# wootc Phase 2 — boot installed system\n")
	if err := ensureDeployerStartable(r.esp, r.install, ArmedState{}, false, true); err == nil {
		t.Fatal("a Phase 2 menu must not pass as the installer's")
	}
}

// Without armed.json the systemd-boot chain is told from the GRUB one on the
// partition, and its intact entry is recognised rather than refused.
func TestWithoutTheRecordSystemdBootIsRestored(t *testing.T) {
	r := newRestoreRig(t, "systemd-boot")
	os.Remove(r.path("EFI/wootc/deployer-initramfs.img"))
	writeFile(t, r.path("EFI/wootc/phase2-vmlinuz"), "partial")
	entry := r.read(t, "loader/entries/wootc-deployer.conf")
	if err := ensureDeployerStartable(r.esp, r.install, ArmedState{}, false, true); err != nil {
		t.Fatalf("ensureDeployerStartable: %v", err)
	}
	if r.read(t, "EFI/wootc/deployer-initramfs.img") != "initramfs" {
		t.Error("initramfs not back")
	}
	if _, err := os.Stat(r.path("EFI/wootc/phase2-vmlinuz")); !os.IsNotExist(err) {
		t.Error("the Phase 2 file was left")
	}
	if r.read(t, "loader/entries/wootc-deployer.conf") != entry || r.read(t, "loader/loader.conf") != deployerLoaderConf {
		t.Error("the intact menus changed")
	}

	writeFile(t, r.path("loader/entries/wootc-deployer.conf"), entry[:len(entry)/2])
	if err := ensureDeployerStartable(r.esp, r.install, ArmedState{}, false, true); err == nil {
		t.Fatal("a half-written entry cannot be rebuilt and must refuse")
	}
}

// An older armed.json for a systemd-boot install has no boot parameters: the
// entry cannot be rebuilt, but an intact one needs no rebuilding.
func TestSystemdBootWithoutBootParamsKeepsIntactEntry(t *testing.T) {
	r := newRestoreRig(t, "systemd-boot")
	os.Remove(r.path("EFI/wootc/deployer-initramfs.img"))
	r.armed.BootParams = nil
	before := r.read(t, "loader/entries/wootc-deployer.conf")
	if err := r.ensure(); err != nil {
		t.Fatalf("ensureDeployerStartable: %v", err)
	}
	if r.read(t, "EFI/wootc/deployer-initramfs.img") != "initramfs" || r.read(t, "loader/entries/wootc-deployer.conf") != before {
		t.Error("the pair is not back, or the entry changed")
	}
	os.Remove(r.path("loader/entries/wootc-deployer.conf"))
	if err := r.ensure(); err == nil {
		t.Fatal("a missing entry cannot be rebuilt and must refuse")
	}
}

// Paths that a deploy.sh run touched and this restore rewrites or removes are
// not a reason to refuse Try again, even when armed.json recorded them.
func TestRewrittenMenusAndPhase2PathsDoNotFailVerification(t *testing.T) {
	r := newRestoreRig(t, "systemd-boot")
	for _, rel := range []string{"loader/loader.conf", "loader/entries/wootc.conf", "EFI/wootc/bootc_composefs-1.img", "EFI/wootc/grubenv"} {
		writeFile(t, r.path(rel), "recorded")
		h, _ := hashFile(r.path(rel))
		r.armed.EspFileHashes[normalizeESPPath(rel)] = h
		writeFile(t, r.path(rel), "# wootc changed by deploy.sh\n")
	}
	if err := r.ensure(); err != nil {
		t.Fatalf("ensureDeployerStartable: %v", err)
	}
	if r.read(t, "loader/loader.conf") != deployerLoaderConf {
		t.Error("loader.conf is not the installer's")
	}
	// The systemd-boot binary has no other copy, so a change there refuses.
	writeFile(t, r.path("EFI/systemd/systemd-bootx64.efi"), "another")
	if err := r.ensure(); err == nil {
		t.Fatal("a changed chain binary with no copy must refuse")
	}
}

// With Secure Boot the systemd-boot chain is shim plus grub under EFI/systemd,
// and deploy.sh has already removed the deployer entry.
func TestWithoutTheRecordTrustedSystemdChainIsDetected(t *testing.T) {
	r := newRestoreRig(t, "systemd-boot")
	// Only the shim claim and the deployer pair are on record, so nothing
	// else can mark the chain as systemd-boot.
	for _, rel := range []string{"EFI/wootc/wootc-owned.txt", "loader/loader.conf",
		"EFI/systemd/systemd-bootx64.efi", "loader/entries/wootc-deployer.conf"} {
		os.Remove(r.path(rel))
	}
	writeFile(t, r.path("EFI/systemd/shimx64.efi"), "shim")
	if err := recordESPOwnership(r.esp, []string{"EFI/systemd/shimx64.efi",
		"EFI/wootc/deployer-vmlinuz", "EFI/wootc/deployer-initramfs.img"}); err != nil {
		t.Fatal(err)
	}
	os.Remove(r.path("EFI/wootc/deployer-initramfs.img"))
	err := ensureDeployerStartable(r.esp, r.install, ArmedState{}, false, true)
	if err == nil || !strings.Contains(err.Error(), "wootc-deployer.conf") {
		t.Fatalf("expected a systemd-boot refusal for the missing entry, got %v", err)
	}
	if _, statErr := os.Stat(r.path("EFI/wootc/deployer-initramfs.img")); statErr == nil {
		t.Error("nothing may be written when the entry cannot be rebuilt")
	}
}

// configureBCD arms \EFI\fedora\grubx64.efi, whose menu is EFI/fedora/grub.cfg:
// another intact menu does not make up for its absence.
func TestWithoutTheRecordMissingFedoraMenuRefuses(t *testing.T) {
	r := newRestoreRig(t, "auto")
	os.Remove(r.path("EFI/fedora/grub.cfg"))
	err := ensureDeployerStartable(r.esp, r.install, ArmedState{}, false, true)
	if err == nil || !strings.Contains(err.Error(), "EFI/fedora/grub.cfg") {
		t.Fatalf("expected a refusal naming the missing menu, got %v", err)
	}
}

// Repair puts the deployer chain back and then stages it again: the files
// that the copy overwrites count as free space.
func TestCreditOverwrittenCountsExistingFilesOnly(t *testing.T) {
	r := newRestoreRig(t, "auto")
	// shim(4) grub(4) mok(3) kernel(6) initramfs(9); the ESP has 10 free.
	if got := creditOverwritten(r.esp, 10, signedChainDestinations); got != 36 {
		t.Errorf("free = %d, want 36", got)
	}
	os.Remove(r.path("EFI/fedora/mmx64.efi"))
	if got := creditOverwritten(r.esp, 10, signedChainDestinations); got != 33 {
		t.Errorf("free without mmx64.efi = %d, want 33", got)
	}
}

// deploy.sh truncates a menu before it writes it: a claimed empty menu is this
// install's own half-written file.
func TestClaimedEmptyMenusAreRebuilt(t *testing.T) {
	r := newRestoreRig(t, "auto")
	want, _ := signedChainMenu(r.cfg)
	for _, rel := range []string{"EFI/redhat/grub.cfg", "EFI/fedora/grub.cfg"} {
		if err := recordESPOwnership(r.esp, []string{rel}); err != nil {
			t.Fatal(err)
		}
		writeFile(t, r.path(rel), "")
	}
	if err := r.ensure(); err != nil {
		t.Fatalf("ensureDeployerStartable: %v", err)
	}
	if r.read(t, "EFI/redhat/grub.cfg") != want || r.read(t, "EFI/fedora/grub.cfg") != want {
		t.Error("the empty claimed menus were not rebuilt")
	}
	s := newRestoreRig(t, "systemd-boot")
	if err := recordESPOwnership(s.esp, []string{"loader/loader.conf"}); err != nil {
		t.Fatal(err)
	}
	writeFile(t, s.path("loader/loader.conf"), "")
	if err := s.ensure(); err != nil || s.read(t, "loader/loader.conf") != deployerLoaderConf {
		t.Fatalf("empty claimed loader.conf not rebuilt: %v", err)
	}
}

// Without the install choices a menu cut off after its first line is not the
// installer's menu.
func TestWithoutTheRecordTruncatedGrubMenuRefuses(t *testing.T) {
	r := newRestoreRig(t, "auto")
	writeFile(t, r.path("EFI/wootc/grub.cfg"), "# wootc deployer - one-shot Linux installation\n")
	if err := ensureDeployerStartable(r.esp, r.install, ArmedState{}, false, true); err == nil {
		t.Fatal("a truncated menu must refuse")
	}
}

// Without armed.json a claimed Fedora chain is restored from the install
// folder: deploy.sh overwrote it with the target's binaries.
func TestWithoutTheRecordOverwrittenGrubChainIsRestored(t *testing.T) {
	r := newRestoreRig(t, "auto")
	writeFile(t, r.path("EFI/fedora/shimx64.efi"), "target shim")
	writeFile(t, r.path("EFI/fedora/grubx64.efi"), "target grub")
	if err := ensureDeployerStartable(r.esp, r.install, ArmedState{}, false, true); err != nil {
		t.Fatalf("ensureDeployerStartable: %v", err)
	}
	if r.read(t, "EFI/fedora/shimx64.efi") != "shim" || r.read(t, "EFI/fedora/grubx64.efi") != "grub" {
		t.Error("the chain binaries were not restored")
	}
}

// A .new menu is removed when its menu was emptied or removed, in the active
// chain.
func TestLeftoverNewMenuWithEmptyOrMissingMenuIsRemoved(t *testing.T) {
	r := newRestoreRig(t, "auto")
	writeFile(t, r.path("EFI/wootc/grub.cfg"), "")
	writeFile(t, r.path("EFI/wootc/grub.cfg.new"), "partial")
	os.Remove(r.path("EFI/fedora/grub.cfg"))
	writeFile(t, r.path("EFI/fedora/grub.cfg.new"), "partial")
	if err := r.ensure(); err != nil {
		t.Fatalf("ensureDeployerStartable: %v", err)
	}
	for _, rel := range []string{"EFI/wootc/grub.cfg.new", "EFI/fedora/grub.cfg.new"} {
		if _, err := os.Stat(r.path(rel)); !os.IsNotExist(err) {
			t.Errorf("%s was left", rel)
		}
	}
}

// deploy.sh claims the Phase 2 paths in wootc-owned.txt before it writes them,
// so a power cut leaves claims for files that never existed, and Try again
// removes the ones that did. Repair then hashes the owned files (configureBCD):
// a claim for a transient file that is absent must not stop it, and a missing
// chain file must still stop it.
func TestStagedFilesSkipAbsentPhase2Claims(t *testing.T) {
	r := newRestoreRig(t, "auto")
	claims := []string{"EFI/wootc/phase2-vmlinuz", "EFI/wootc/phase2-initramfs.img",
		"EFI/wootc/phase2-overlay.cpio", "loader/entries/wootc.conf"}
	if err := recordESPOwnership(r.esp, claims); err != nil {
		t.Fatal(err)
	}
	writeFile(t, r.path("EFI/wootc/phase2-vmlinuz"), "partial")
	if err := r.ensure(); err != nil {
		t.Fatalf("ensureDeployerStartable: %v", err)
	}
	owned, err := readESPOwnership(r.esp)
	if err != nil {
		t.Fatal(err)
	}
	got, err := stagedOwnedHashes(r.esp, owned)
	if err != nil {
		t.Fatalf("absent Phase 2 claims stopped the staging check: %v", err)
	}
	for f := range got {
		if strings.HasPrefix(f, "efi/wootc/phase2-") || f == "loader/entries/wootc.conf" {
			t.Errorf("%s is absent but was listed for hashing", f)
		}
	}
	want := map[string]bool{"efi/wootc/deployer-vmlinuz": true, "efi/wootc/deployer-initramfs.img": true,
		"efi/fedora/shimx64.efi": true, "efi/fedora/grubx64.efi": true, "efi/fedora/mmx64.efi": true}
	if len(got) != len(want) {
		t.Errorf("staged files = %v, want the five chain files", got)
	}
	for f := range got {
		if !want[f] {
			t.Errorf("unexpected staged file %s", f)
		}
	}

	os.Remove(r.path("EFI/fedora/grubx64.efi"))
	if _, err := stagedOwnedHashes(r.esp, owned); err == nil {
		t.Error("a missing chain file must still stop the staging check")
	}
}

// A Phase 2 file that is on the partition is still hashed: the skip is only
// for claims with no file.
func TestStagedFilesKeepPresentPhase2Files(t *testing.T) {
	r := newRestoreRig(t, "auto")
	if err := recordESPOwnership(r.esp, []string{"EFI/wootc/phase2-vmlinuz"}); err != nil {
		t.Fatal(err)
	}
	writeFile(t, r.path("EFI/wootc/phase2-vmlinuz"), "partial")
	owned, _ := readESPOwnership(r.esp)
	got, err := stagedOwnedHashes(r.esp, owned)
	if err != nil {
		t.Fatal(err)
	}
	if _, found := got["efi/wootc/phase2-vmlinuz"]; !found {
		t.Errorf("a present Phase 2 file was skipped: %v", got)
	}
}
