//go:build windows

package main

import (
	"context"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"golang.org/x/sys/windows"
)

const (
	vmNativeDiskBootWindow = 8 * time.Minute
	vmNativeDiskSlack      = 2 << 30
)

// reportNativeDisk copies the stopped disk to an NTFS volume of a temporary
// VHD, detaches it and starts QEMU with the exported kernel and native
// initramfs, that volume and nothing else as the disk. The fixture's marker
// unit reports whether the file of the first boot is there. It writes no disk,
// ESP, boot entry or firmware of the runner beyond that VHD, and it is not a
// direct start. Every result is recorded and none fails the test.
func reportNativeDisk(t *testing.T, cap VMCapability, state VMState, logs string, receipt map[string]any) {
	t.Helper()
	outcome, detail := "not run", ""
	defer func() {
		receipt["native_disk_outcome"], receipt["native_disk_detail"] = outcome, detail
	}()
	// Counts from before the VHD is made: the VHD, the copy and the boot.
	start := time.Now()
	boot, err := bootNativeDiskCopy(t, cap, state, logs)
	receipt["native_disk_elapsed_seconds"] = int(time.Since(start).Seconds())
	receipt["native_disk_pictures"], receipt["native_disk_shutdown"] = boot.pictures, boot.shutdown
	marker := vmMarkerReport(logs + "-boot-serial.log")
	receipt["marker_native_disk"] = marker
	switch {
	case err != nil:
		detail = err.Error()
	case marker == "present":
		outcome = "passed"
	default:
		outcome, detail = "failed", "the marker report is "+marker
	}
}

func bootNativeDiskCopy(t *testing.T, cap VMCapability, state VMState, logs string) (vmBootResult, error) {
	var result vmBootResult
	exports, err := filepath.Glob(filepath.Join(previewDir(), "native-boot-*"))
	if err != nil || len(exports) != 1 {
		return result, fmt.Errorf("expected one published native boot export, found %d", len(exports))
	}
	entry, err := os.ReadFile(filepath.Join(exports[0], "native-entry.conf"))
	if err != nil {
		return result, err
	}
	info, err := os.Stat(state.DiskPath)
	if err != nil {
		return result, err
	}
	if free, err := vmFreeBytes(previewDir()); err != nil || free < vmAllocatedBytes(state.DiskPath)+vmNativeDiskSlack+vmWindowsReserveBytes {
		return result, fmt.Errorf("not enough free space for a copy of the disk")
	}

	vhd := filepath.Join(previewDir(), "native-disk.vhd")
	_ = os.Remove(vhd)
	defer os.Remove(vhd)
	letter, err := freeDriveLetter()
	if err != nil {
		return result, err
	}
	defer runDiskpart("select vdisk file=\""+vhd+"\"\ndetach vdisk\n", "detach")
	megabytes := info.Size()>>20 + 1024
	script := fmt.Sprintf("create vdisk file=\"%s\" maximum=%d type=expandable\nattach vdisk\ncreate partition primary\n"+
		"format fs=ntfs quick label=WOOTCNATIVE\nremove all noerr\nassign letter=%s\n", vhd, megabytes, letter)
	if err := runDiskpart(script, "create"); err != nil {
		return result, err
	}
	hostUUID, err := ntfsHostUUID(letter)
	if err != nil {
		return result, err
	}
	options, loop, err := vmNativeDiskOptions(string(entry), hostUUID)
	if err != nil {
		return result, err
	}
	target := filepath.Join(letter+":\\", filepath.FromSlash(loop))
	if err := os.MkdirAll(filepath.Dir(target), 0700); err != nil {
		return result, err
	}
	if err := copySparseDisk(target, state.DiskPath, info.Size()); err != nil {
		return result, fmt.Errorf("copy the disk: %w", err)
	}
	// QEMU needs the file closed by Windows.
	if err := runDiskpart("select vdisk file=\""+vhd+"\"\ndetach vdisk\n", "detach"); err != nil {
		return result, err
	}

	memory, cpus, err := vmResourceBudget(getSystemInfo().RAMGB)
	if err != nil {
		return result, err
	}
	serialPath := logs + "-boot-serial.log"
	args := []string{"-accel", cap.Accelerator, "-machine", "q35", "-cpu", "max", "-m", fmt.Sprint(memory), "-smp", fmt.Sprint(cpus),
		"-kernel", filepath.Join(exports[0], "kernel"), "-initrd", filepath.Join(exports[0], "native-initramfs"), "-append", options,
		"-drive", "file=" + qemuEscape(vhd) + ",format=vpc,if=none,id=native", "-device", "virtio-blk-pci,drive=native,serial=wootc-native",
		"-nic", "none", "-display", "none", "-qmp", "stdio", "-monitor", "none", "-serial", "file:" + serialPath}
	args = append(args, vmBootDiagnosticArgs()...)
	args = append(args, vmMarkerArgs(state.RunID, state.Username, false)...)
	cmd := exec.Command(cap.QEMUPath, args...)
	cmd.Dir = filepath.Dir(cap.QEMUPath)
	cmd.Env = vmProcessEnvironment(cmd.Dir, previewDir())
	cmd.SysProcAttr = vmProcessAttributes()
	stderr, err := os.OpenFile(logs+"-boot-error.log", os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0600)
	if err != nil {
		return result, err
	}
	defer stderr.Close()
	cmd.Stderr = stderr
	childInput, input, err := os.Pipe()
	if err != nil {
		return result, err
	}
	output, childOutput, err := os.Pipe()
	if err != nil {
		childInput.Close()
		input.Close()
		return result, err
	}
	cmd.Stdin, cmd.Stdout = childInput, childOutput
	err = cmd.Start()
	childInput.Close()
	childOutput.Close()
	if err != nil {
		input.Close()
		output.Close()
		return result, err
	}
	job, err := ownVMProcess(cmd)
	if err != nil {
		_ = cmd.Process.Kill()
		_ = cmd.Wait()
		input.Close()
		output.Close()
		return result, err
	}
	defer job.Close()
	exited := make(chan struct{})
	go func() { _ = cmd.Wait(); close(exited) }()
	defer func() {
		_ = cmd.Process.Kill()
		<-exited
		input.Close()
		output.Close()
	}()
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	qmp, err := connectQMP(ctx, input, output)
	cancel()
	if err != nil {
		return result, fmt.Errorf("control the VM: %w", err)
	}

	began := time.Now()
	ticker := time.NewTicker(vmBootPictureInterval / 3)
	defer ticker.Stop()
	end := time.After(vmNativeDiskBootWindow)
	ended := false
	for n, done := 1, false; !done; {
		select {
		case <-exited:
			ended, done = true, true
		case <-end:
			done = true
		case <-ticker.C:
			if err := saveQMPScreen(qmp, fmt.Sprintf("%s-boot-%02d", logs, n)); err != nil {
				result.detail = err.Error()
			} else {
				result.pictures++
			}
			n++
			if vmMarkerReport(serialPath) != "no report" {
				done = true
			}
		}
	}
	result.elapsed = time.Since(began)
	if !ended {
		result.shutdown = "clean"
		ctx, cancel := context.WithTimeout(context.Background(), vmShutdownWait)
		defer cancel()
		if err := qmp.command(ctx, "system_powerdown"); err != nil {
			result.shutdown = "not clean: " + err.Error()
		} else {
			select {
			case <-exited:
			case <-ctx.Done():
				result.shutdown = "not clean: the guest did not stop"
			}
		}
	}
	result.outcome = vmBootOutcome(nil, ended, result.pictures, serialPath)
	return result, nil
}

// freeDriveLetter is the last drive letter that no volume uses.
func freeDriveLetter() (string, error) {
	for letter := 'Z'; letter >= 'E'; letter-- {
		if _, err := os.Stat(string(letter) + `:\`); os.IsNotExist(err) {
			return string(letter), nil
		}
	}
	return "", fmt.Errorf("no free drive letter")
}

// runDiskpart runs a script of the DiskPart tool, which makes VHDs without the
// Hyper-V module.
func runDiskpart(script, name string) error {
	file, err := os.CreateTemp("", "wootc-diskpart-*.txt")
	if err != nil {
		return err
	}
	defer os.Remove(file.Name())
	_, err = file.WriteString(script)
	if closeErr := file.Close(); err == nil {
		err = closeErr
	}
	if err != nil {
		return err
	}
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Minute)
	defer cancel()
	if out, err := exec.CommandContext(ctx, "diskpart.exe", "/s", file.Name()).CombinedOutput(); err != nil {
		return fmt.Errorf("diskpart %s: %w: %s", name, err, strings.TrimSpace(string(out[max(0, len(out)-1024):])))
	}
	return nil
}

// copySparseDisk copies the disk into a sparse file, as the VM path keeps it.
func copySparseDisk(target, source string, size int64) error {
	src, err := os.Open(source)
	if err != nil {
		return err
	}
	defer src.Close()
	dst, err := os.OpenFile(target, os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0600)
	if err != nil {
		return err
	}
	defer dst.Close()
	var returned uint32
	const fsctlSetSparse = 0x000900C4
	if err := windows.DeviceIoControl(windows.Handle(dst.Fd()), fsctlSetSparse, nil, 0, nil, 0, &returned, nil); err != nil {
		return fmt.Errorf("mark the copy sparse: %w", err)
	}
	if err := dst.Truncate(size); err != nil {
		return err
	}
	if _, err := copyNonZero(dst, src, size); err != nil {
		return err
	}
	return dst.Sync()
}
