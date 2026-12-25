package main

import (
	"errors"
	"path/filepath"
	"strings"
	"testing"
)

// stageInstall is a wootc directory with the files that wootc-cfs-boot writes
// for the small startup stage (ADR 0007), beside files that uninstall keeps.
func stageInstall(t *testing.T) string {
	t.Helper()
	wDir := filepath.Join(t.TempDir(), "wootc")
	digest := strings.Repeat("ab", 32)
	for _, name := range []string{
		"stage/overlay-" + digest + ".cpio", "stage/initrd-" + digest + ".img",
		"stage/initrd-" + digest + ".img.new", "disks/root.disk", "vm/state.json",
	} {
		writeFile(t, filepath.Join(wDir, filepath.FromSlash(name)), "fixture")
	}
	return wDir
}

func TestUninstallRemovesStageFolderAfterESPCleanup(t *testing.T) {
	first, second := stageInstall(t), stageInstall(t)
	absent := filepath.Join(t.TempDir(), "wootc")
	stageErrs, err := cleanupBootFiles(func() error {
		// The menu on the ESP names these files until this returns.
		if !pathExists(filepath.Join(first, "stage")) {
			t.Fatal("the stage folder went before the ESP files")
		}
		return nil
	}, []string{first, second, absent})
	if err != nil || len(stageErrs) != 0 {
		t.Fatal(err, stageErrs)
	}
	for _, wDir := range []string{first, second} {
		if pathExists(filepath.Join(wDir, "stage")) {
			t.Fatalf("stage folder remains in %s", wDir)
		}
		for _, kept := range []string{"disks/root.disk", "vm/state.json"} {
			if !pathExists(filepath.Join(wDir, filepath.FromSlash(kept))) {
				t.Fatalf("%s was removed", kept)
			}
		}
	}
	if pathExists(absent) {
		t.Fatal("cleanup made a directory")
	}
}

func TestUninstallKeepsStageFolderWhenESPCleanupFails(t *testing.T) {
	wDir := stageInstall(t)
	failure := errors.New("ESP is not reachable")
	_, err := cleanupBootFiles(func() error { return failure }, []string{wDir})
	if !errors.Is(err, failure) {
		t.Fatalf("ESP failure was not returned: %v", err)
	}
	if !pathExists(filepath.Join(wDir, "stage")) {
		t.Fatal("the stage folder went although the boot menu may still name its files")
	}
}

func TestUninstallReportsLeftoverStageFolder(t *testing.T) {
	wDir := stageInstall(t)
	absent := filepath.Join(t.TempDir(), "wootc")
	got := leftoverStageFolders([]string{wDir, absent})
	want := filepath.Join(wDir, "stage") + " was not removed"
	if len(got) != 1 || got[0] != want {
		t.Fatalf("got %v, want %q", got, want)
	}
}

func TestESPCleanupRemovesStageImage(t *testing.T) {
	root := t.TempDir()
	installOwnedWootcFiles(t, root)
	const image = "EFI/wootc/stage1-initramfs.img"
	writeFile(t, filepath.Join(root, filepath.FromSlash(image)), "stage image")
	if err := recordESPOwnership(root, []string{image}); err != nil {
		t.Fatal(err)
	}
	if err := cleanupESPOwnedFiles(root); err != nil {
		t.Fatal(err)
	}
	if espExists(t, root, image) {
		t.Fatal("the stage image remains on the ESP")
	}
}
