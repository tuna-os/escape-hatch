package main

import (
	"errors"
	"io/fs"
	"maps"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"
)

// espFiles returns the content of every file and the name of every folder.
func espFiles(t *testing.T, esp string) map[string]string {
	t.Helper()
	files := map[string]string{}
	if err := filepath.WalkDir(esp, func(path string, entry fs.DirEntry, err error) error {
		if err != nil || path == esp {
			return err
		}
		rel, err := filepath.Rel(esp, path)
		if err != nil {
			return err
		}
		if entry.IsDir() {
			files[filepath.ToSlash(rel)+"/"] = ""
			return nil
		}
		data, err := os.ReadFile(path)
		files[filepath.ToSlash(rel)] = string(data)
		return err
	}); err != nil {
		t.Fatal(err)
	}
	return files
}

// systemdBootFixture makes everything that stageSystemdBoot copies, so only a
// guard can refuse.
func systemdBootFixture(t *testing.T, trusted bool) (installDir string, asset systemdBootAssets) {
	t.Helper()
	installDir = t.TempDir()
	for _, name := range []string{"deployer-vmlinuz", "deployer-initramfs.img", "loader.efi", "shim.efi"} {
		writeFile(t, filepath.Join(installDir, name), name)
	}
	asset = systemdBootAssets{loader: filepath.Join(installDir, "loader.efi")}
	if trusted {
		asset.shim, asset.trustedChain = filepath.Join(installDir, "shim.efi"), true
	}
	return installDir, asset
}

// #614: a step that a guard refuses changed nothing, and must not report that
// it did.
func TestSystemdBootOverAnotherSystemReportsNoHostChange(t *testing.T) {
	for _, foreign := range []string{
		"loader/loader.conf",
		"EFI/systemd/shimx64.efi",
		"EFI/systemd/grubx64.efi",
		"EFI/systemd/systemd-bootx64.efi",
	} {
		t.Run(foreign, func(t *testing.T) {
			esp := t.TempDir()
			writeFile(t, filepath.Join(esp, filepath.FromSlash(foreign)), "another system")
			before := espFiles(t, esp)
			installDir, asset := systemdBootFixture(t, false)
			var changes []string
			err := stageSystemdBoot(esp, installDir, asset, "entry", func(change string) { changes = append(changes, change) })
			var refusal *foreignStartupFilesError
			if !errors.As(err, &refusal) {
				t.Fatalf("not refused as the files of another system: %v", err)
			}
			if len(changes) != 0 {
				t.Errorf("a refused step reported %v", changes)
			}
			if after := espFiles(t, esp); !maps.Equal(before, after) {
				t.Errorf("a refused step changed the ESP: %v, then %v", before, after)
			}
		})
	}
}

// The report comes before the first write, so a copy that fails halfway is
// reported too.
func TestSystemdBootReportsTheChangeBeforeItWrites(t *testing.T) {
	for name, tc := range map[string]struct {
		trusted bool
		missing string
		want    []string
	}{
		"signed chain":   {true, "", []string{"EFI/systemd/shimx64.efi", "EFI/systemd/grubx64.efi"}},
		"unsigned chain": {false, "", []string{"EFI/systemd/systemd-bootx64.efi"}},
		"failed copy":    {false, "deployer-initramfs.img", nil},
	} {
		t.Run(name, func(t *testing.T) {
			esp := t.TempDir()
			installDir, asset := systemdBootFixture(t, tc.trusted)
			if tc.missing != "" {
				if err := os.Remove(filepath.Join(installDir, tc.missing)); err != nil {
					t.Fatal(err)
				}
			}
			var changes []string
			err := stageSystemdBoot(esp, installDir, asset, "entry", func(change string) {
				changes = append(changes, change)
				if written := espFiles(t, esp); len(written) != 0 {
					t.Errorf("written before the report: %v", written)
				}
			})
			if (err != nil) != (tc.missing != "") {
				t.Fatalf("stageSystemdBoot() error = %v", err)
			}
			if !slices.Equal(changes, []string{HostChangeStartupFiles}) {
				t.Errorf("reported %v", changes)
			}
			files := espFiles(t, esp)
			for _, rel := range tc.want {
				if files[rel] == "" {
					t.Errorf("%s was not written", rel)
				}
			}
			if err == nil && (files["loader/entries/wootc-deployer.conf"] != "entry" || !strings.Contains(files["loader/loader.conf"], wootcGrubOwnership)) {
				t.Errorf("loader configuration = %v", files)
			}
		})
	}
}
