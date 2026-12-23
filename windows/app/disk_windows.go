//go:build windows

package main

import (
	_ "embed"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"strconv"
	"strings"
)

//go:embed partition-policy-data-volume.ps1
var dataPartitionPolicyScript string

// ── Volumes, partitions and the root.disk image ───────────────────────────────

func defragRecommended(vol string) bool {
	out, _ := runCmd("defrag.exe", vol, "/A", "/V")
	return strings.Contains(strings.ToLower(out), "you should defragment this volume")
}

func defragDrive() error {
	out, err := runCmd("defrag.exe", `C:`, "/U", "/V")
	if err != nil {
		return fmt.Errorf("defragmenting C:: %w (output: %s)", err, strings.TrimSpace(out))
	}
	return nil
}

// listDataPartitions enumerates fixed volumes other than C: with their
// free space and encryption state, as candidates for root.disk when C:
// is BitLocker-protected (SPEC §3.5 manual path).
func listDataPartitions() []DataPartition {
	out, err := runPowerShellOutput(
		`Get-Volume | Where-Object { $_.DriveType -eq 'Fixed' -and $_.DriveLetter -and $_.DriveLetter -ne 'C' } | ` +
			`ForEach-Object { $b = (Get-BitLockerVolume -MountPoint ($_.DriveLetter + ':') -ErrorAction SilentlyContinue); ` +
			`'{0}|{1}|{2}|{3}|{4}' -f $_.DriveLetter, $_.FileSystemLabel, [math]::Round($_.SizeRemaining/1GB,1), ` +
			`$(if ($b) { $b.VolumeStatus } else { '' }), $(if ($b) { $b.ProtectionStatus } else { '' }) }`)
	if err != nil {
		return nil
	}
	var parts []DataPartition
	for _, line := range strings.Split(strings.TrimSpace(out), "\n") {
		f := strings.Split(strings.TrimSpace(line), "|")
		if len(f) != 5 || f[0] == "" {
			continue
		}
		free, _ := strconv.ParseFloat(f[2], 64)
		// A clear-key volume (FullyEncrypted, protection Off) is still
		// ciphertext to Linux, so it is no home for root.disk.
		parts = append(parts, DataPartition{
			Letter: f[0], Label: f[1], FreeGB: free,
			Encrypted: classifyBitLockerVolume(f[3], f[4]) != "off",
		})
	}
	return parts
}

// dedicatedVolumeInfo reports whether drive d holds only wootc data (so it
// is safe to remove and fold back into C:) and how much space that frees.
// It verifies ownership and ensures system/EFI volumes or arbitrary drives
// are never identified as wootc-created data partitions.
func dedicatedVolumeInfo(d string) (bool, float64) {
	receipt, err := readStoragePartitionReceipt()
	if err != nil {
		return false, 0
	}
	size, err := assessCreatedPartition(strings.ToUpper(d), receipt)
	return err == nil, size
}

// CreateDataPartition shrinks C: and creates a new unencrypted NTFS
// partition of sizeGB for Linux storage, returning its drive letter.
// C: stays BitLocker-protected — the new volume is created outside the
// encrypted region and holds only root.disk + vault (SPEC §3.5). We never
// decrypt C:. Suspend-BitLocker (RebootCount 1) only relaxes the TPM seal
// so the partition table can be edited; the disk stays encrypted and
// protection auto-resumes on next boot, or at once when C: did not shrink.
func (a *App) CreateDataPartition(sizeGB int) (DataPartition, error) {
	return createDataPartition(sizeGB, func(string) {})
}

// createDataPartition calls changed after the script that shrinks C:, unless
// the script observed that no partition changed.
func createDataPartition(sizeGB int, changed func(string)) (DataPartition, error) {
	if sizeGB < 20 {
		sizeGB = 20
	}
	receiptPath, err := storagePartitionReceiptPath(true)
	if err != nil {
		return DataPartition{}, fmt.Errorf("prepare partition ownership receipt: %w", err)
	}
	if _, err := os.Lstat(receiptPath); err == nil {
		return DataPartition{}, fmt.Errorf("an existing partition creation receipt must be resolved before creating another partition")
	} else if !os.IsNotExist(err) {
		return DataPartition{}, err
	}
	return createDataPartitionWith(receiptPath, func() (string, error) {
		out, err := runPowerShellOutput(partitionPolicyScript + "\n" + dataPartitionPolicyScript + "\n" +
			fmt.Sprintf("New-WootcDataPartition -ShrinkBytes %d", uint64(sizeGB)<<30))
		var result struct {
			RolledBack bool `json:"rolledBack"`
		}
		if err != nil || json.Unmarshal([]byte(lastNonEmptyLine(out)), &result) != nil || !result.RolledBack {
			changed(HostChangeDisk)
		}
		return out, err
	})
}

// removePartitionAndExtendC deletes the wootc data partition and grows C:
// into the freed space (SPEC §5.2). Only called when the volume is
// confirmed wootc-created and holds no other data.
func removePartitionAndExtendC(drive string, receipt StoragePartitionReceipt) error {
	if err := verifyStoragePartitionRemoval(receipt); err != nil {
		return fmt.Errorf("explicit removal receipt required: %w", err)
	}
	declaration, err := partitionReceiptPowerShell(receipt)
	if err != nil {
		return err
	}
	if drive != "" && (len(drive) != 1 || drive[0] < 'A' || drive[0] > 'Z' || drive == "C") {
		return fmt.Errorf("invalid partition removal drive")
	}
	// A request/intent is not proof of deletion. Persist a second receipt only
	// after the actual helper has positively observed the bound GUID disappear.
	if err := verifyPartitionRemovalMarker(receipt, ".deleted"); err != nil {
		if !os.IsNotExist(err) {
			return fmt.Errorf("deletion receipt is unsafe or mismatched: %w", err)
		}
		out, removalErr := runPowerShellOutput(partitionPolicyScript + "\n" + declaration + "Remove-WootcCreatedPartition -Drive '" + drive + "' -Receipt $receipt -ExplicitRemoval -DeferExtension")
		if removalErr != nil {
			return fmt.Errorf("partition deletion not verified: %w (output: %s)", removalErr, strings.TrimSpace(out))
		}
		if strings.TrimSpace(out) != "partition-removal-observed" {
			return fmt.Errorf("partition deletion was not positively observed")
		}
		path, err := storagePartitionReceiptPath(false)
		if err != nil {
			return err
		}
		if err := persistNewStoragePartitionReceipt(path+".deleted", receipt); err != nil {
			return fmt.Errorf("partition deleted but durable deletion observation could not be retained: %w", err)
		}
	}
	out, err := runPowerShellOutput(partitionPolicyScript + "\n" + declaration + "Remove-WootcCreatedPartition -Drive '' -Receipt $receipt -ExplicitRemoval -AllowExtensionRetry")
	if err != nil {
		return fmt.Errorf("%w (output: %s)", err, strings.TrimSpace(out))
	}
	if strings.TrimSpace(out) != "partition-removal-and-extension-verified" {
		return fmt.Errorf("partition deletion and Windows extension were not positively observed")
	}

	return nil
}

// ── Raw root.disk creation ────────────────────────────────────────────────────

// createRootDisk creates the RAW root.disk image the deployer partitions and
// Phase 2 attaches with `losetup --partscan`. Raw replaced VHDX in 8136ae6:
// target bootc images ship losetup but not qemu-nbd, so VHDX forced a
// foreign qemu-nbd + 26-library closure into the Phase-2 initramfs (soname
// mismatches, silent staging deaths, QEMU VHDX-corruption reports). This
// function had not been ported and still made a VHDX no Phase 2 could
// attach (found by the GUI-driven E2E, run 20260723T1144).
//
// Two Windows-specific requirements, mirrored from setup-wootc.ps1:
//   - allocate with SetLength (sparse on NTFS, instant), and
//   - extend the Valid Data Length with `fsutil file setvaliddata` —
//     without it the Linux ntfs3 driver EIOs on every loop0 write past VDL.
func requireNewInstallRootDisk() error {
	return requireNewRootDiskPath(filepath.Join(wootcDir(), "disks", "root.disk"))
}

func createRootDisk(sizeGB int) error {
	if sizeGB <= 0 || int64(sizeGB) > (int64(1<<63-1)/(1024*1024*1024)) {
		return fmt.Errorf("root.disk size is invalid")
	}
	path := filepath.Join(wootcDir(), "disks", "root.disk")
	sizeBytes := int64(sizeGB) * 1024 * 1024 * 1024
	return allocateNewRootDiskFile(path, sizeBytes, func(path string) error {
		if out, err := runCmd("fsutil", "file", "setvaliddata", path, fmt.Sprintf("%d", sizeBytes)); err != nil {
			return fmt.Errorf("fsutil setvaliddata (VDL extension): %w: %s", err, strings.TrimSpace(out))
		}
		return nil
	})
}
