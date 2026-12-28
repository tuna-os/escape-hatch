package main

import (
	"errors"
	"maps"
	"path/filepath"
	"strings"
	"testing"
)

const testKernelDir = "usr/lib/modules/7.3.9/"

// dakotaShape is the boot stack of a composefs-native image: systemd-boot, no
// bootupd payload, and an initramfs that goes to the ESP unchanged.
func dakotaShape(initramfsBytes int) []tarFixtureEntry {
	return []tarFixtureEntry{
		{name: testKernelDir + "modules.dep", body: "kernel/drivers/vmd.ko.xz:\n"},
		{name: testKernelDir + "vmlinuz", body: strings.Repeat("k", 100)},
		{name: testKernelDir + "initramfs.img", body: strings.Repeat("i", initramfsBytes)},
		{name: imageSystemdBoot, body: "MZ"},
	}
}

func inspectLayers(t *testing.T, layers ...[]tarFixtureEntry) *TargetKernel {
	t.Helper()
	var blobs [][]byte
	for _, entries := range layers {
		blobs = append(blobs, tarLayer(t, "gzip", entries))
	}
	target, err := inspectOCIBundle(writeOCILayout(t, blobs...))
	if err != nil {
		t.Fatal(err)
	}
	return target
}

func stubESPSpace(t *testing.T, available int64, err error) {
	t.Helper()
	saved := readESPSpace
	t.Cleanup(func() { readESPSpace = saved })
	readESPSpace = func() (int64, error) { return available, err }
}

// The sizes of #715: the initramfs alone is larger than a 200 MiB ESP.
func TestDakotaDoesNotFitA200MiBESP(t *testing.T) {
	target := &TargetKernel{KVersion: "7.3.9", bootFiles: map[string]bootFile{
		testKernelDir + "initramfs.img": {size: 224791268},
		imageSystemdBoot:                {size: 1},
	}}
	cfg := InstallConfig{ImageRef: testImage, Bootloader: "auto"}

	stubESPSpace(t, 200<<20, nil)
	_, err := checkPhase2ESPSpace(cfg, target)
	var refusal *espTooSmallError
	if !errors.As(err, &refusal) {
		t.Fatalf("not refused: %v", err)
	}
	if refusal.Available != 200<<20 || refusal.Need <= 224791268 {
		t.Errorf("refusal = %+v", refusal)
	}
	// The 512 MiB ESP of the E2E, with room taken by Windows.
	stubESPSpace(t, 470<<20, nil)
	if warning, err := checkPhase2ESPSpace(cfg, target); err != nil || warning != "" {
		t.Errorf("512 MiB ESP: %q, %v", warning, err)
	}
}

func TestPhase2ESPSpaceBoundary(t *testing.T) {
	target := inspectLayers(t, dakotaShape(5000))
	fixed := phase2OverlayBytes + phase2DeployerKernelBytes + phase2SignedChainBytes + phase2SlackBytes
	for _, c := range []struct {
		cfg  InstallConfig
		need int64
	}{
		{InstallConfig{}, fixed + 5000},
		{InstallConfig{Bootloader: "systemd-boot"}, fixed + 5000 + 100}, // also the image's kernel
	} {
		stubESPSpace(t, c.need, nil)
		if _, err := checkPhase2ESPSpace(c.cfg, target); err != nil {
			t.Errorf("%q: exactly enough was refused: %v", c.cfg.Bootloader, err)
		}
		stubESPSpace(t, c.need-1, nil)
		var refusal *espTooSmallError
		if _, err := checkPhase2ESPSpace(c.cfg, target); !errors.As(err, &refusal) || refusal.Need != c.need {
			t.Errorf("%q: one byte short: %v", c.cfg.Bootloader, err)
		}
	}
	broken := errors.New("no ESP")
	stubESPSpace(t, 0, broken)
	if _, err := checkPhase2ESPSpace(InstallConfig{}, target); !errors.Is(err, broken) {
		t.Errorf("an ESP that cannot be measured passed: %v", err)
	}
}

func TestUnknownInitramfsSizeIsAWarning(t *testing.T) {
	stubESPSpace(t, 0, nil)
	missing := inspectLayers(t, dakotaShape(5000), []tarFixtureEntry{{name: testKernelDir + ".wh.initramfs.img"}})
	partial := inspectLayers(t, dakotaShape(5000))
	partial.LayersSkipped = 1
	for name, target := range map[string]*TargetKernel{"missing": missing, "partial": partial} {
		if warning, err := checkPhase2ESPSpace(InstallConfig{}, target); err != nil || warning == "" {
			t.Errorf("%s: warning %q, err %v", name, warning, err)
		}
	}
}

func TestInitramfsSizeFollowsLayersAndHardlinks(t *testing.T) {
	const object = "sysroot/ostree/repo/objects/aa/object.file"
	const conf = "sysroot/ostree/repo/objects/bb/object.file"
	target := inspectLayers(t, dakotaShape(5000), []tarFixtureEntry{
		{name: object, body: strings.Repeat("i", 7000)},
		{name: testKernelDir + "initramfs.img", linkname: object},
		{name: conf, body: "[composefs]\nenabled = yes\n"},
		{name: prepareRootConf, linkname: conf},
	})
	if got := target.bootFiles[testKernelDir+"initramfs.img"].size; got != 7000 {
		t.Errorf("initramfs size = %d, want the 7000 of the upper layer", got)
	}
	if got := string(target.bootFiles[prepareRootConf].data); !strings.Contains(got, "enabled = yes") {
		t.Errorf("hard-linked prepare-root.conf = %q", got)
	}
}

// The same decisions as the backend probe of payload/deployer/deploy.sh.
func TestUsesComposefsFollowsTheDeployer(t *testing.T) {
	kernel := tarFixtureEntry{name: testKernelDir + "modules.dep", body: "\n"}
	systemdBoot := tarFixtureEntry{name: imageSystemdBoot, body: "MZ"}
	sealed := tarFixtureEntry{name: prepareRootConf, body: "[root]\n[composefs]\n# note\nEnabled = signed\n"}
	unsealed := tarFixtureEntry{name: prepareRootConf, body: "[composefs]\nenabled = no\n"}
	updatesGrub := tarFixtureEntry{name: "usr/lib/bootupd/updates/EFI/fedora/grubx64.efi", body: "MZ"}
	updatesJSON := tarFixtureEntry{name: "usr/lib/bootupd/updates/EFI.json", body: "{}"}
	grub := tarFixtureEntry{name: "usr/lib/efi/grub2/2.12/EFI/fedora/grubx64.efi", body: "MZ"}
	shim := tarFixtureEntry{name: "usr/lib/efi/shim/15.8/EFI/fedora/shimx64.efi", body: "MZ"}
	for name, c := range map[string]struct {
		cfg   InstallConfig
		files []tarFixtureEntry
		want  bool
	}{
		"systemd-boot only":        {files: []tarFixtureEntry{systemdBoot}, want: true},
		"sealed without bootupd":   {files: []tarFixtureEntry{sealed}, want: true},
		"sealed ostree":            {files: []tarFixtureEntry{sealed, systemdBoot, updatesGrub}},
		"sealed ostree, new paths": {files: []tarFixtureEntry{sealed, updatesJSON, grub, shim}},
		"no shim payload":          {files: []tarFixtureEntry{sealed, updatesJSON, grub}, want: true},
		"composefs off":            {files: []tarFixtureEntry{unsealed}},
		"nothing":                  {},
		"plan says grub2":          {cfg: InstallConfig{Bootloader: "grub2"}, files: []tarFixtureEntry{systemdBoot}},
		"plan says composefs":      {cfg: InstallConfig{Bootloader: "systemd-boot", ComposeFS: true}, want: true},
	} {
		t.Run(name, func(t *testing.T) {
			target := inspectLayers(t, append([]tarFixtureEntry{kernel}, c.files...))
			if got := usesComposefs(c.cfg, target); got != c.want {
				t.Errorf("usesComposefs = %v, want %v", got, c.want)
			}
		})
	}
}

func TestPhase2AvailableCountsWhatTheDeployerReplaces(t *testing.T) {
	esp := t.TempDir()
	writeFile(t, filepath.Join(esp, "EFI", "wootc", "deployer-initramfs.img"), strings.Repeat("x", 300))
	writeFile(t, filepath.Join(esp, "EFI", "fedora", "shimx64.efi"), strings.Repeat("x", 20))
	writeFile(t, filepath.Join(esp, "EFI", "Microsoft", "Boot", "bootmgfw.efi"), strings.Repeat("x", 1000))
	before := espFiles(t, esp)
	if got := phase2Available(esp, 5); got != 325 {
		t.Errorf("available = %d, want 325", got)
	}
	if after := espFiles(t, esp); !maps.Equal(before, after) {
		t.Errorf("measuring changed the ESP: %v, then %v", before, after)
	}
}
