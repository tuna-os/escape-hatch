package main

import (
	"fmt"
	"os"
	"path/filepath"
	"strings"
)

// deployerLoaderConf is the loader.conf of the installer chain.
const deployerLoaderConf = "# wootc\ndefault wootc-deployer.conf\ntimeout 5\nconsole-mode keep\n"

type systemdBootAssets struct {
	loader       string
	shim         string
	trustedChain bool
}

// stageSystemdBoot writes the systemd-boot chain and its loader entry to the
// ESP. It has no Windows calls, so its guards are tested on every system.
// changed is called after the last guard, just before the first write.
func stageSystemdBoot(espPath, installDir string, asset systemdBootAssets, entry string, changed func(string)) error {
	// D3 guard (#52): a machine with an existing systemd-boot installation
	// owns loader/loader.conf and EFI/systemd/. Overwriting them would break
	// that OS. Refuse unless the existing config is ours (reinstall).
	loaderConf := filepath.Join(espPath, "loader", "loader.conf")
	if data, err := os.ReadFile(loaderConf); err == nil {
		if !strings.Contains(string(data), wootcGrubOwnership) {
			return foreignStartupFiles("this PC already has a systemd-boot installation — "+
				"installing with %s would break it. Dual-boot is not supported yet", productName())
		}
	}
	if err := guardESPDestinations(espPath, []string{
		filepath.Join("EFI", "systemd", "shimx64.efi"),
		filepath.Join("EFI", "systemd", "grubx64.efi"),
		filepath.Join("EFI", "systemd", "systemd-bootx64.efi"),
		filepath.Join("EFI", "wootc", "deployer-vmlinuz"),
		filepath.Join("EFI", "wootc", "deployer-initramfs.img"),
	}); err != nil {
		return err
	}

	sdEFI := filepath.Join(espPath, "EFI", "systemd")
	changed(HostChangeStartupFiles)
	if err := os.MkdirAll(sdEFI, 0o755); err != nil {
		return err
	}
	loaderEntries := filepath.Join(espPath, "loader", "entries")
	if err := os.MkdirAll(loaderEntries, 0o755); err != nil {
		return err
	}
	wootcEFI := filepath.Join(espPath, "EFI", "wootc")
	if err := os.MkdirAll(wootcEFI, 0o755); err != nil {
		return err
	}

	// EFI\wootc is our own namespace — copy directly.
	for _, name := range []string{"deployer-vmlinuz", "deployer-initramfs.img"} {
		if err := copyFile(filepath.Join(installDir, name), filepath.Join(wootcEFI, name)); err != nil {
			return fmt.Errorf("stage %s: %w", name, err)
		}
	}

	// EFI\systemd is a shared vendor directory. Stage through the ownership
	// guard so the manifest is written before the file (#52).
	if asset.trustedChain {
		// Debian shim's built-in next-stage filename is grubx64.efi. The
		// Debian-signed systemd-boot binary is deliberately staged under that
		// name so shim verifies it with its embedded Debian certificate.
		for _, s := range []struct{ src, rel string }{
			{asset.shim, filepath.Join("EFI", "systemd", "shimx64.efi")},
			{asset.loader, filepath.Join("EFI", "systemd", "grubx64.efi")},
		} {
			if err := stageESPFile(espPath, s.rel, func() error {
				return copyFile(s.src, filepath.Join(espPath, s.rel))
			}); err != nil {
				return err
			}
		}
	} else {
		rel := filepath.Join("EFI", "systemd", "systemd-bootx64.efi")
		if err := stageESPFile(espPath, rel, func() error {
			return copyFile(asset.loader, filepath.Join(espPath, rel))
		}); err != nil {
			return err
		}
	}
	if err := os.WriteFile(filepath.Join(espPath, "loader", "loader.conf"), []byte(deployerLoaderConf), 0o644); err != nil {
		return err
	}
	return os.WriteFile(filepath.Join(loaderEntries, "wootc-deployer.conf"), []byte(entry), 0o644)
}
