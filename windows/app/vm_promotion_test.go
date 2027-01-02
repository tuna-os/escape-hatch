package main

import (
	"archive/tar"
	"bytes"
	"crypto/sha256"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func vmExportFixture(t *testing.T, change func(*vmBootExportManifest, map[string][]byte)) ([]byte, VMState) {
	t.Helper()
	state := VMState{RunID: "run-12345", InstallID: "install-12345", DiskID: "12345678-1234-1234-1234-123456789abc", Image: "repo@sha256:" + strings.Repeat("a", 64)}
	root := "87654321-1234-1234-1234-123456789abc"
	files := map[string][]byte{"kernel": []byte("exact installed kernel"), "initramfs": []byte("untouched generic initramfs"), "native-initramfs": []byte("target matched native closure"), "shimx64.efi": []byte("target signed shim"), "grubx64.efi": []byte("target signed grub"), "mmx64.efi": []byte("target mokmanager"), "entry.conf": []byte("title Linux\nversion 6.1\nlinux /ostree/kernel\ninitrd /ostree/initramfs\noptions root=UUID=" + root + " rw ostree=/ostree/boot.1/example/0\n")}
	manifest := vmBootExportManifest{SchemaVersion: 1, RunID: state.RunID, InstallID: state.InstallID, DiskID: state.DiskID, Image: state.Image, RootUUID: root, KernelVersion: "6.1", NativeClosurePrepared: true, Files: map[string]string{}}
	for name, data := range files {
		manifest.Files[name] = fmtVMExportDigest(data)
	}
	if change != nil {
		change(&manifest, files)
	}
	data, err := json.Marshal(manifest)
	if err != nil {
		t.Fatal(err)
	}
	files["manifest.json"] = data
	var output bytes.Buffer
	writer := tar.NewWriter(&output)
	for _, name := range []string{"manifest.json", "entry.conf", "kernel", "initramfs", "native-initramfs", "shimx64.efi", "grubx64.efi", "mmx64.efi"} {
		if _, ok := files[name]; !ok {
			continue
		}
		if err := writer.WriteHeader(&tar.Header{Name: name, Mode: 0600, Size: int64(len(files[name])), Typeflag: tar.TypeReg}); err != nil {
			t.Fatal(err)
		}
		if _, err := writer.Write(files[name]); err != nil {
			t.Fatal(err)
		}
	}
	if err := writer.Close(); err != nil {
		t.Fatal(err)
	}
	return output.Bytes(), state
}

func fmtVMExportDigest(data []byte) string {
	return fmt.Sprintf("%x", sha256.Sum256(data))
}

func TestVMBootExportKeepsGenericEntryAndSeparatesNativeInputs(t *testing.T) {
	data, state := vmExportFixture(t, nil)
	root := t.TempDir()
	manifest, err := unpackVMBootExport(bytes.NewReader(data), root, state, "0123456789ABCDEF")
	if err != nil {
		t.Fatal(err)
	}
	if manifest.NativeReady || !manifest.NativeClosurePrepared {
		t.Fatal("export was promoted to native acceptance")
	}
	generic, err := os.ReadFile(filepath.Join(root, "entry.conf"))
	if err != nil {
		t.Fatal(err)
	}
	native, err := os.ReadFile(filepath.Join(root, "native-entry.conf"))
	if err != nil {
		t.Fatal(err)
	}
	if strings.Contains(string(generic), "loop=") || !strings.Contains(string(native), "ostree=/ostree/boot.1/example/0") || !strings.Contains(string(native), "loop=/wootc/disks/root.disk") || !strings.Contains(string(native), "initrd /EFI/wootc/promotion/native-initramfs") {
		t.Fatal("generic and native boot contracts were mixed")
	}
}

func TestVMBootExportRejectsStaleCorruptOrUnpreparedInputs(t *testing.T) {
	cases := map[string]func(*vmBootExportManifest, map[string][]byte){
		"run":       func(m *vmBootExportManifest, _ map[string][]byte) { m.RunID = "stale" },
		"disk":      func(m *vmBootExportManifest, _ map[string][]byte) { m.DiskID = "87654321-1234-1234-1234-123456789abc" },
		"kernel":    func(_ *vmBootExportManifest, f map[string][]byte) { f["kernel"] = []byte("another kernel") },
		"closure":   func(m *vmBootExportManifest, _ map[string][]byte) { m.NativeClosurePrepared = false },
		"readiness": func(m *vmBootExportManifest, _ map[string][]byte) { m.NativeReady = true },
		"no-shim": func(m *vmBootExportManifest, f map[string][]byte) {
			delete(f, "shimx64.efi")
			delete(m.Files, "shimx64.efi")
		},
		"no-grub": func(m *vmBootExportManifest, f map[string][]byte) {
			delete(f, "grubx64.efi")
			delete(m.Files, "grubx64.efi")
		},
		"grub-digest": func(_ *vmBootExportManifest, f map[string][]byte) { f["grubx64.efi"] = []byte("another grub") },
		"mm-digest":   func(_ *vmBootExportManifest, f map[string][]byte) { f["mmx64.efi"] = []byte("another mokmanager") },
		"unlisted-mm": func(m *vmBootExportManifest, _ map[string][]byte) { delete(m.Files, "mmx64.efi") },
	}
	for name, change := range cases {
		t.Run(name, func(t *testing.T) {
			data, state := vmExportFixture(t, change)
			if _, err := unpackVMBootExport(bytes.NewReader(data), t.TempDir(), state, "0123456789ABCDEF"); err == nil {
				t.Fatal("invalid export accepted")
			}
		})
	}
}

func TestVMBootExportRejectsArchivePathsAndLinks(t *testing.T) {
	for _, header := range []*tar.Header{{Name: "../escape", Mode: 0600, Size: 1, Typeflag: tar.TypeReg}, {Name: "kernel", Linkname: "/etc/shadow", Typeflag: tar.TypeSymlink}, {Name: "kernel", Size: vmBootExportLimit + 1, Typeflag: tar.TypeReg}} {
		var body bytes.Buffer
		writer := tar.NewWriter(&body)
		if err := writer.WriteHeader(header); err != nil {
			t.Fatal(err)
		}
		if _, err := unpackVMBootExport(bytes.NewReader(body.Bytes()), t.TempDir(), VMState{}, "0123456789ABCDEF"); err == nil {
			t.Fatalf("unsafe archive header accepted: %+v", header)
		}
	}
}

func TestVMNativeEntryRejectsChangedRootAndNativeArguments(t *testing.T) {
	root := "87654321-1234-1234-1234-123456789abc"
	base := "linux /kernel\ninitrd /initramfs\noptions root=UUID=" + root
	for _, entry := range []string{base + " loop=/another.disk", base + " wootc.host_uuid=0123456789ABCDEF", base + "\noptions root=UUID=" + root, strings.ReplaceAll(base, root, "00000000-0000-0000-0000-000000000000")} {
		if _, err := vmNativeBootEntry(entry, root, "0123456789ABCDEF"); err == nil {
			t.Fatal("unsafe native entry accepted")
		}
	}
}

func TestVMPromotionJournalDoesNotChangeVMState(t *testing.T) {
	root := t.TempDir()
	statePath := filepath.Join(root, "state.json")
	state := VMState{InstallID: "install-12345", DiskPath: "root.disk", Phase: vmStopped}
	if err := writeVMState(statePath, state); err != nil {
		t.Fatal(err)
	}
	before, err := os.ReadFile(statePath)
	if err != nil {
		t.Fatal(err)
	}
	path := filepath.Join(root, "promotion.json")
	for _, phase := range []string{"exporting", "export-failed", "boot-inputs-verified"} {
		if err := writeVMPromotionRecord(path, vmPromotionRecord{InstallID: state.InstallID, Phase: phase}); err != nil {
			t.Fatal(err)
		}
	}
	after, err := os.ReadFile(statePath)
	if err != nil || !bytes.Equal(before, after) {
		t.Fatal("export transaction changed the VM lifecycle")
	}
}

func TestVMPromotionCleanupPreservesDiskAndPublishedInputs(t *testing.T) {
	root := t.TempDir()
	for _, name := range []string{".promotion-export-interrupted", "native-boot-verified"} {
		if err := os.Mkdir(filepath.Join(root, name), 0700); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(filepath.Join(root, name, "kernel"), []byte("kernel"), 0600); err != nil {
			t.Fatal(err)
		}
	}
	if err := os.WriteFile(filepath.Join(root, "root.disk"), []byte("user files"), 0600); err != nil {
		t.Fatal(err)
	}
	if err := cleanupVMPromotionStaging(root); err != nil {
		t.Fatal(err)
	}
	if _, err := os.Stat(filepath.Join(root, ".promotion-export-interrupted")); !os.IsNotExist(err) {
		t.Fatal("interrupted export survived cleanup")
	}
	for _, name := range []string{"root.disk", filepath.Join("native-boot-verified", "kernel")} {
		if _, err := os.Stat(filepath.Join(root, name)); err != nil {
			t.Fatalf("cleanup removed %s: %v", name, err)
		}
	}
}

func TestVMBootExportAcceptsImageWithoutMokManager(t *testing.T) {
	data, state := vmExportFixture(t, func(m *vmBootExportManifest, f map[string][]byte) {
		delete(f, "mmx64.efi")
		delete(m.Files, "mmx64.efi")
	})
	root := t.TempDir()
	if _, err := unpackVMBootExport(bytes.NewReader(data), root, state, "0123456789ABCDEF"); err != nil {
		t.Fatal(err)
	}
	if _, err := os.Stat(filepath.Join(root, "mmx64.efi")); !os.IsNotExist(err) {
		t.Fatal("an absent MokManager was invented")
	}
}

func TestVMBootExportRejectsOversizedSecureBootFile(t *testing.T) {
	var body bytes.Buffer
	writer := tar.NewWriter(&body)
	if err := writer.WriteHeader(&tar.Header{Name: "shimx64.efi", Mode: 0600, Size: vmBootChainFileLimit + 1, Typeflag: tar.TypeReg}); err != nil {
		t.Fatal(err)
	}
	if _, err := unpackVMBootExport(bytes.NewReader(body.Bytes()), t.TempDir(), VMState{}, "0123456789ABCDEF"); err == nil {
		t.Fatal("oversized shim accepted")
	}
}

func TestVMBootExportWritesPhase2GrubMenu(t *testing.T) {
	data, state := vmExportFixture(t, nil)
	root := t.TempDir()
	if _, err := unpackVMBootExport(bytes.NewReader(data), root, state, "0123456789abcdef"); err != nil {
		t.Fatal(err)
	}
	menu, err := os.ReadFile(filepath.Join(root, "grub.cfg"))
	if err != nil {
		t.Fatal(err)
	}
	text := string(menu)
	for _, want := range []string{
		"set default=0\n", "set timeout=5\n",
		"linux /EFI/wootc/phase2-vmlinuz root=UUID=87654321-1234-1234-1234-123456789abc rw ostree=/ostree/boot.1/example/0 wootc.host_uuid=0123456789ABCDEF loop=/wootc/disks/root.disk\n",
		"initrd /EFI/wootc/phase2-initramfs.img\n",
		"chainloader /EFI/Microsoft/Boot/bootmgfw.efi",
	} {
		if !strings.Contains(text, want) {
			t.Fatalf("grub.cfg lacks %q:\n%s", want, text)
		}
	}
	if !strings.HasPrefix(text, wootcGrubOwnership) {
		t.Fatal("grub.cfg does not carry the ownership marker")
	}
}

func TestVMPhase2GrubConfigFiltersGenericOptions(t *testing.T) {
	root := "87654321-1234-1234-1234-123456789abc"
	menu, err := vmPhase2GrubConfig("linux /k\ninitrd /i\noptions quiet rhgb root=UUID="+root+" ostree=/ostree/boot.1/a/0 $ignition_firstboot rw\n", root, "0123456789ABCDEF")
	if err != nil {
		t.Fatal(err)
	}
	for _, gone := range []string{"quiet", "rhgb", "$ignition"} {
		if strings.Contains(menu, gone) {
			t.Fatalf("grub.cfg kept %q", gone)
		}
	}
	if _, err := vmPhase2GrubConfig("linux /k\ninitrd /i\noptions root=UUID="+root+" x=\"y;z\"\n", root, "0123456789ABCDEF"); err == nil {
		t.Fatal("an option that GRUB would parse was written into grub.cfg")
	}
}

func goodPromotionHost() vmPromotionHost {
	return vmPromotionHost{Phase: vmStopped, UEFI: true, BitLocker: "off", HostVolumeNTFS: true}
}

func TestVMPromotionPreflightRefusesUnsafeHosts(t *testing.T) {
	if err := vmPromotionPreflight(goodPromotionHost()); err != nil {
		t.Fatal(err)
	}
	cases := map[string]func(*vmPromotionHost){
		"running":      func(h *vmPromotionHost) { h.Phase = vmRunning },
		"launch":       func(h *vmPromotionHost) { h.LaunchErr = fmt.Errorf("unclean") },
		"held":         func(h *vmPromotionHost) { h.ReleasedErr = fmt.Errorf("open") },
		"bios":         func(h *vmPromotionHost) { h.UEFI = false },
		"pending":      func(h *vmPromotionHost) { h.PendingReboot = true },
		"hibernated":   func(h *vmPromotionHost) { h.Hibernated = true },
		"fast-startup": func(h *vmPromotionHost) { h.FastStartup = true },
		"bitlocker-on": func(h *vmPromotionHost) { h.BitLocker = "on" },
		"encrypting":   func(h *vmPromotionHost) { h.BitLocker = "encrypting" },
		"decrypting":   func(h *vmPromotionHost) { h.BitLocker = "decrypting" },
		"locked":       func(h *vmPromotionHost) { h.BitLocker = "locked" },
		"unreadable":   func(h *vmPromotionHost) { h.BitLocker = "" },
		"not-ntfs":     func(h *vmPromotionHost) { h.HostVolumeNTFS = false },
	}
	for name, change := range cases {
		t.Run(name, func(t *testing.T) {
			host := goodPromotionHost()
			change(&host)
			if err := vmPromotionPreflight(host); err == nil {
				t.Fatal("unsafe host accepted")
			}
		})
	}
}

type promotionFixture struct {
	esp, export string
}

func newPromotionFixture(t *testing.T) promotionFixture {
	t.Helper()
	f := promotionFixture{esp: t.TempDir(), export: t.TempDir()}
	for name, content := range map[string]string{"shimx64.efi": "shim", "grubx64.efi": "grub", "mmx64.efi": "mm", "kernel": "kernel", "native-initramfs": "initramfs", "grub.cfg": "# wootc Phase 2\n"} {
		if err := os.WriteFile(filepath.Join(f.export, name), []byte(content), 0600); err != nil {
			t.Fatal(err)
		}
	}
	return f
}

func writeESPFile(t *testing.T, esp, rel, content string) {
	t.Helper()
	path := filepath.Join(esp, filepath.FromSlash(rel))
	if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(path, []byte(content), 0o644); err != nil {
		t.Fatal(err)
	}
}

func espTree(_ *testing.T, esp string) []string {
	var files []string
	_ = filepath.Walk(esp, func(path string, info os.FileInfo, err error) error {
		if err == nil && info.Mode().IsRegular() {
			files = append(files, path)
		}
		return nil
	})
	return files
}

func TestVMPromotionStagesChainAndRefusesForeignBootFiles(t *testing.T) {
	f := newPromotionFixture(t)
	staged, err := stageVMPromotionESP(f.esp, f.export, 64<<20)
	if err != nil {
		t.Fatal(err)
	}
	for _, rel := range []string{"efi/fedora/shimx64.efi", "efi/fedora/grubx64.efi", "efi/fedora/mmx64.efi", "efi/wootc/phase2-vmlinuz", "efi/wootc/phase2-initramfs.img", "efi/fedora/grub.cfg", "efi/redhat/grub.cfg", "efi/wootc/grub.cfg"} {
		if staged[rel] == "" {
			t.Fatalf("%s was not staged: %v", rel, staged)
		}
	}
	// A second run over its own files is a reinstall, not a collision.
	if _, err := stageVMPromotionESP(f.esp, f.export, 64<<20); err != nil {
		t.Fatalf("own files refused: %v", err)
	}
	for _, foreign := range []string{"EFI/fedora/grub.cfg", "EFI/redhat/grub.cfg", "EFI/fedora/shimx64.efi", "EFI/fedora/grubx64.efi", "EFI/fedora/mmx64.efi"} {
		t.Run(foreign, func(t *testing.T) {
			f := newPromotionFixture(t)
			writeESPFile(t, f.esp, foreign, "another operating system")
			if _, err := stageVMPromotionESP(f.esp, f.export, 64<<20); err == nil {
				t.Fatal("foreign boot file overwritten")
			}
			if files := espTree(t, f.esp); len(files) != 1 {
				t.Fatalf("a refusal still wrote to the ESP: %v", files)
			}
		})
	}
}

func TestVMPromotionRefusesSmallESPBeforeWriting(t *testing.T) {
	f := newPromotionFixture(t)
	if _, err := stageVMPromotionESP(f.esp, f.export, vmPromotionESPSlack); err == nil {
		t.Fatal("staging fit into an ESP without room")
	}
	if files := espTree(t, f.esp); len(files) != 0 {
		t.Fatalf("a refusal still wrote to the ESP: %v", files)
	}
}

func promotionEnv(h *txnHarness, esp string) bootChainEnv {
	env := h.env()
	env.hashESP = func(rels []string) map[string]string {
		out := map[string]string{}
		for _, rel := range rels {
			for _, path := range espTree(nil, esp) {
				// The ESP is case-insensitive; the test file system is not.
				if strings.EqualFold(filepath.ToSlash(strings.TrimPrefix(path, esp+string(filepath.Separator))), rel) {
					if hash, err := hashFile(path); err == nil {
						out[rel] = hash
					}
				}
			}
		}
		return out
	}
	return env
}

func TestVMDirectStartArmsStagedChain(t *testing.T) {
	f := newPromotionFixture(t)
	h := newHarness()
	txn, err := armVMDirectStart(f.esp, f.export, 64<<20, func(map[string]string) (bootChainEnv, error) { return promotionEnv(h, f.esp), nil }, nil)
	if err != nil {
		t.Fatal(err)
	}
	if txn.Phase != txnCommitted || h.journal.Phase != txnCommitted || txn.EfiPath != vmDirectStartLoader {
		t.Fatalf("direct start not committed: %+v", txn)
	}
	assertCommittedChain(t, h)
}

func TestVMDirectStartRollsBackWhenStagedFileChanges(t *testing.T) {
	f := newPromotionFixture(t)
	h := newHarness()
	h.bcd.copyInOrder = true
	_, err := armVMDirectStart(f.esp, f.export, 64<<20, func(staged map[string]string) (bootChainEnv, error) {
		// Another program replaces the GRUB between staging and the firmware write.
		writeESPFile(t, f.esp, "EFI/fedora/grubx64.efi", "replaced")
		return promotionEnv(h, f.esp), nil
	}, nil)
	if err == nil {
		t.Fatal("changed ESP file was armed")
	}
	if len(h.bcd.seq) != 0 || len(h.bcd.wootcResidue()) != 0 {
		t.Fatalf("firmware changed: seq=%v residue=%v", h.bcd.seq, h.bcd.wootcResidue())
	}
}

func TestVMDirectStartRollsBackFailedArming(t *testing.T) {
	f := newPromotionFixture(t)
	h := newHarness()
	h.bcd.failOn = func(_ int, args []string) error {
		for _, arg := range args {
			if arg == "bootsequence" {
				return fmt.Errorf("firmware refused the one-shot")
			}
		}
		return nil
	}
	_, err := armVMDirectStart(f.esp, f.export, 64<<20, func(map[string]string) (bootChainEnv, error) { return promotionEnv(h, f.esp), nil }, nil)
	if err == nil {
		t.Fatal("arming failure reported as success")
	}
	assertWindowsOnly(t, h)
}

func TestVMDirectStartStopsBeforeFirmwareWhenRecoveryCannotBeRegistered(t *testing.T) {
	f := newPromotionFixture(t)
	h := newHarness()
	undone := 0
	_, err := armVMDirectStart(f.esp, f.export, 64<<20, func(map[string]string) (bootChainEnv, error) {
		return bootChainEnv{}, fmt.Errorf("task scheduler refused")
	}, func() { undone++ })
	if err == nil || h.bcd.mutations != 0 {
		t.Fatalf("firmware touched without a recovery guard: err=%v mutations=%d", err, h.bcd.mutations)
	}
	if undone != 1 {
		t.Fatalf("undo ran %d times after a failed preparation", undone)
	}
}

func TestVMDirectStartUndoesItsRecordsOnlyWhenTheRollbackIsConfirmed(t *testing.T) {
	failingArm := func(h *txnHarness, blind bool) {
		h.bcd.failOn = func(_ int, args []string) error {
			for _, arg := range args {
				if arg == "bootsequence" {
					h.bcd.enumFails = blind
					return fmt.Errorf("firmware refused the one-shot")
				}
			}
			return nil
		}
	}
	for name, tc := range map[string]struct {
		fail          bool
		blind         bool
		wantUndo      int
		wantErrorFree bool
	}{
		"armed":                {wantUndo: 0, wantErrorFree: true},
		"rolled back":          {fail: true, wantUndo: 1},
		"rollback unconfirmed": {fail: true, blind: true, wantUndo: 0},
	} {
		t.Run(name, func(t *testing.T) {
			f := newPromotionFixture(t)
			h := newHarness()
			if tc.fail {
				failingArm(h, tc.blind)
			}
			undone := 0
			_, err := armVMDirectStart(f.esp, f.export, 64<<20, func(map[string]string) (bootChainEnv, error) { return promotionEnv(h, f.esp), nil }, func() { undone++ })
			if (err == nil) != tc.wantErrorFree {
				t.Fatalf("err = %v", err)
			}
			if undone != tc.wantUndo {
				t.Fatalf("undo ran %d times, want %d", undone, tc.wantUndo)
			}
		})
	}
}

func TestVMPromotionStagesOverAnEarlierWootcGrubConfig(t *testing.T) {
	f := newPromotionFixture(t)
	// setupSignedChain writes these with the marker and no ownership claim.
	writeESPFile(t, f.esp, "EFI/redhat/grub.cfg", "# wootc earlier\n")
	writeESPFile(t, f.esp, "EFI/fedora/grub.cfg", "# wootc earlier\n")
	if _, err := stageVMPromotionESP(f.esp, f.export, 64<<20); err != nil {
		t.Fatalf("an earlier wootc grub.cfg was refused: %v", err)
	}
}

func TestVMPromotionRefusesAnUnreadableVendorGrubConfig(t *testing.T) {
	f := newPromotionFixture(t)
	if err := os.MkdirAll(filepath.Join(f.esp, "EFI", "redhat", "grub.cfg"), 0o755); err != nil {
		t.Fatal(err)
	}
	if _, err := stageVMPromotionESP(f.esp, f.export, 64<<20); err == nil {
		t.Fatal("an unreadable grub.cfg was passed as not foreign")
	}
	if files := espTree(t, f.esp); len(files) != 0 {
		t.Fatalf("a refusal still wrote to the ESP: %v", files)
	}
}

func TestVMHostVolumeKeepsTheColonTheProbesNeed(t *testing.T) {
	if got, err := vmHostVolume(`c:\wootc\vm\root.img`); err != nil || got != "C:" {
		t.Fatalf("volume = %q, %v", got, err)
	}
	for _, path := range []string{`\\host\share\root.img`, `root.img`, ``, `\\?\Volume{1}\root.img`} {
		if got, err := vmHostVolume(path); err == nil {
			t.Fatalf("%q gave %q", path, got)
		}
	}
}
