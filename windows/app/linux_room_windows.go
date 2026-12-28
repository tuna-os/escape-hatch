//go:build windows

package main

import (
	_ "embed"
	"encoding/json"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strings"
)

//go:embed partition-policy-linux-room.ps1
var linuxRoomPolicyScript string

// linuxRoomScript loads the shared partition helpers, then the Linux room
// policy, then the caller's statements.
func linuxRoomScript(body string) string {
	return partitionPolicyScript + "\n" + linuxRoomPolicyScript + "\n" + body
}

// linuxRoomReceiptPath is the authority for the Linux room, in the same
// protected ProgramData directory as the data-partition receipt. A failed
// uninstall never removes it, so a removal can always be retried.
func linuxRoomReceiptPath(create bool) (string, error) {
	path, err := storagePartitionReceiptPath(create)
	if err != nil {
		return "", err
	}
	return filepath.Join(filepath.Dir(path), linuxRoomReceiptName), nil
}

// linuxRoomRecorded reports whether any Linux room record exists: a receipt,
// an unfinished creation or an unfinished removal. Each one blocks a new room.
func linuxRoomRecorded() (bool, error) {
	path, err := linuxRoomReceiptPath(false)
	if err != nil {
		if os.IsNotExist(err) {
			return false, nil
		}
		return false, err
	}
	for _, suffix := range []string{"", ".pending", ".removal", ".deleted", ".complete", linuxGraduationArmedMark, linuxGraduatedMark} {
		if _, err := os.Lstat(path + suffix); err == nil {
			return true, nil
		} else if !os.IsNotExist(err) {
			return false, err
		}
	}
	return false, nil
}

func readLinuxRoomReceiptFile(path string) (LinuxRoomReceipt, error) {
	if err := inspectStateObject(path, false); err != nil {
		return LinuxRoomReceipt{}, err
	}
	f, err := os.Open(path)
	if err != nil {
		return LinuxRoomReceipt{}, err
	}
	defer f.Close()
	st, err := f.Stat()
	if err != nil || !st.Mode().IsRegular() {
		return LinuxRoomReceipt{}, fmt.Errorf("Linux room receipt is not a regular file")
	}
	data, err := io.ReadAll(io.LimitReader(f, 4097))
	if err != nil {
		return LinuxRoomReceipt{}, err
	}
	return decodeLinuxRoomReceipt(data)
}

// readLinuxRoomReceipt returns the creation receipt, or the completion
// receipt of a removal whose record cleanup did not finish.
func readLinuxRoomReceipt() (LinuxRoomReceipt, error) {
	path, err := linuxRoomReceiptPath(false)
	if err != nil {
		return LinuxRoomReceipt{}, err
	}
	receipt, err := readLinuxRoomReceiptFile(path)
	if os.IsNotExist(err) {
		return readLinuxRoomReceiptFile(path + ".complete")
	}
	return receipt, err
}

// cDriveBitLockerState is the encryption state of C: (bitlockerState).
func cDriveBitLockerState() string { return bitlockerState("C:") }

// makeLinuxRoom shrinks C: and creates the two empty Linux partitions of
// "Replace Windows" (linux_room.go). makeLinuxRoomWith keeps its records and
// reports the change to drive C:.
func makeLinuxRoom(diskSizeGB int, changed func(string)) error {
	if diskSizeGB < 20 {
		return fmt.Errorf("the Linux disk size is invalid")
	}
	path, err := linuxRoomReceiptPath(true)
	if err != nil {
		return fmt.Errorf("prepare the record of space set aside for Linux: %w", err)
	}
	if recorded, err := linuxRoomRecorded(); err != nil {
		return err
	} else if recorded {
		return linuxRoomAlreadySetAside()
	}
	rootBytes := uint64(diskSizeGB) * (uint64(1) << 30)
	return makeLinuxRoomWith(path, rootBytes, func() (string, error) {
		return runPowerShellOutput(linuxRoomScript(fmt.Sprintf("New-WootcLinuxRoom -BootBytes %d -RootBytes %d -SlackBytes %d",
			linuxRoomBootBytes, rootBytes, linuxRoomSlackBytes)))
	}, writeLinuxRoomHandoff, changed)
}

func writeLinuxRoomHandoff(receipt LinuxRoomReceipt) error {
	data, err := json.Marshal(receipt)
	if err != nil {
		return err
	}
	return os.WriteFile(filepath.Join(wootcDir(), "install", linuxRoomHandoffName), data, 0o600)
}

// assessLinuxRoom re-enumerates the Windows disk and binds each partition to
// its receipt GUID, type, size and position. It reports which partitions are
// still present; any identity mismatch is an error, never "absent".
func assessLinuxRoom(receipt LinuxRoomReceipt) (bootPresent, rootPresent bool, err error) {
	declaration, err := linuxRoomReceiptPowerShell(receipt)
	if err != nil {
		return false, false, err
	}
	out, err := runPowerShellOutput(linuxRoomScript(declaration + linuxRoomLocationCall(linuxRoomGrowthAllowed(receipt)) + `
Write-Output ('linux-room|{0}|{1}' -f [int]($null -ne $location.Boot), [int]($null -ne $location.Root))`))
	if err != nil {
		return false, false, fmt.Errorf("the space set aside for Linux could not be verified: %w (output: %s)", err, strings.TrimSpace(out))
	}
	switch strings.TrimSpace(out) {
	case "linux-room|1|1":
		return true, true, nil
	case "linux-room|1|0":
		return true, false, nil
	case "linux-room|0|1":
		return false, true, nil
	case "linux-room|0|0":
		return false, false, nil
	}
	return false, false, fmt.Errorf("the space set aside for Linux was not positively observed")
}

func verifyLinuxRoomMarker(receipt LinuxRoomReceipt, suffix string) error {
	path, err := linuxRoomReceiptPath(false)
	if err != nil {
		return err
	}
	recorded, err := readLinuxRoomReceiptFile(path + suffix)
	if err != nil {
		return err
	}
	if recorded != receipt {
		return fmt.Errorf("Linux room marker does not match the creation receipt")
	}
	return nil
}

// markLinuxRoomRemoval records the explicit choice to give the space back
// before anything is removed. The creation receipt stays unchanged.
func markLinuxRoomRemoval(receipt LinuxRoomReceipt) error {
	path, err := linuxRoomReceiptPath(false)
	if err != nil {
		return err
	}
	if _, err := os.Lstat(path + ".removal"); err == nil {
		return verifyLinuxRoomMarker(receipt, ".removal")
	} else if !os.IsNotExist(err) {
		return err
	}
	return persistNewLinuxRoomReceipt(path+".removal", receipt)
}

// removeLinuxRoomAndExtendC deletes the two Linux partitions and gives C: its
// space back. It needs the recorded removal choice. The deletion is recorded
// only after it was observed, so the extension can be retried alone.
func removeLinuxRoomAndExtendC(receipt LinuxRoomReceipt) error {
	if err := verifyLinuxRoomMarker(receipt, ".removal"); err != nil {
		return fmt.Errorf("explicit removal record required: %w", err)
	}
	declaration, err := linuxRoomReceiptPowerShell(receipt)
	if err != nil {
		return err
	}
	if err := verifyLinuxRoomMarker(receipt, ".deleted"); err != nil {
		if !os.IsNotExist(err) {
			return fmt.Errorf("deletion record is unsafe or mismatched: %w", err)
		}
		out, removalErr := runPowerShellOutput(linuxRoomScript(declaration + linuxRoomRemovalCall(true, linuxRoomGrowthAllowed(receipt))))
		if removalErr != nil {
			return fmt.Errorf("removing the space set aside for Linux was not verified: %w (output: %s)", removalErr, strings.TrimSpace(out))
		}
		if strings.TrimSpace(out) != "linux-room-removal-observed" {
			return fmt.Errorf("removing the space set aside for Linux was not positively observed")
		}
		path, err := linuxRoomReceiptPath(false)
		if err != nil {
			return err
		}
		if err := persistNewLinuxRoomReceipt(path+".deleted", receipt); err != nil {
			return fmt.Errorf("the space for Linux was removed but the record of it could not be saved: %w", err)
		}
	}
	out, err := runPowerShellOutput(linuxRoomScript(declaration + linuxRoomRemovalCall(false, linuxRoomGrowthAllowed(receipt))))
	if err != nil {
		return fmt.Errorf("giving the space back to drive C: was not verified: %w (output: %s)", err, strings.TrimSpace(out))
	}
	if strings.TrimSpace(out) != "linux-room-removal-and-extension-verified" {
		return fmt.Errorf("giving the space back to drive C: was not positively observed")
	}
	return nil
}

func clearCompletedLinuxRoomRemoval(receipt LinuxRoomReceipt) error {
	path, err := linuxRoomReceiptPath(false)
	if err != nil {
		return err
	}
	return finalizeLinuxRoomRemoval(path, receipt, readLinuxRoomReceiptFile, os.Remove)
}

// fillLinuxRoomInfo adds the Linux room to the uninstall facts. A room that
// outlives its installation still makes the PC show the uninstall screen, so
// the person can always give the space back.
func fillLinuxRoomInfo(info *UninstallInfo) {
	receipt, err := readLinuxRoomReceipt()
	if err != nil && os.IsNotExist(err) {
		return
	}
	if !info.Found {
		info.Found, info.Orphaned, info.StorageDrive = true, true, "C"
	}
	if err != nil {
		info.LinuxRoomReason = "Space set aside for Linux is kept: its record could not be verified. " + err.Error()
		return
	}
	info.LinuxInRoom = linuxRunsFromRoom(receipt)
	if _, _, err := assessLinuxRoom(receipt); err != nil {
		info.LinuxRoomReason = "Space set aside for Linux is kept: it could not be verified. " + err.Error()
		return
	}
	info.LinuxRoom = true
	info.LinuxRoomGB = receipt.roomGiB()
}

// prepareLinuxRoomRemoval runs before uninstall deletes anything. It returns
// done=true when an earlier removal already finished and only its records
// remain. A partly missing room is accepted only after a recorded removal.
func prepareLinuxRoomRemoval(receipt LinuxRoomReceipt) (done bool, err error) {
	if err := verifyLinuxRoomMarker(receipt, ".complete"); err == nil {
		boot, root, err := assessLinuxRoom(receipt)
		if err != nil {
			return false, err
		}
		if boot || root {
			return false, fmt.Errorf("space for Linux that was already given back exists again; preserving it")
		}
		return true, nil
	} else if !os.IsNotExist(err) {
		return false, err
	}
	boot, root, err := assessLinuxRoom(receipt)
	if err != nil {
		return false, err
	}
	if !boot || !root {
		if err := verifyLinuxRoomMarker(receipt, ".removal"); err != nil {
			return false, fmt.Errorf("space for Linux is partly missing without a recorded removal; preserving it: %w", err)
		}
		return false, nil
	}
	return false, markLinuxRoomRemoval(receipt)
}
