package main

import (
	"bufio"
	"encoding/json"
	"fmt"
	"io"
	"strings"
)

// builderResult distinguishes a guest's explicit completion from QEMU exiting.
// A preallocated target file exists even when the guest never installed it.
type builderResult struct {
	complete bool
	failure  string
	readErr  error
}

func readBuilderProgress(input io.Reader, emit func(VMEvent)) builderResult {
	var result builderResult
	scanner := bufio.NewScanner(input)
	for scanner.Scan() {
		line := scanner.Text()
		if line == "STATUS=SUCCESS" {
			result.complete = true
			continue
		}
		var msg struct {
			Step    string  `json:"step"`
			Pct     float64 `json:"pct"`
			Message string  `json:"msg"`
		}
		if json.Unmarshal([]byte(line), &msg) != nil || msg.Step == "" {
			continue
		}
		if msg.Step == "error" {
			result.failure = msg.Message
			if result.failure == "" {
				result.failure = "builder reported failure"
			}
		}
		emit(VMEvent{Stage: msg.Step, Percent: msg.Pct, Message: builderStepMessage(msg.Step)})
	}
	result.readErr = scanner.Err()
	return result
}

func (r builderResult) verify(processErr error) error {
	if processErr != nil {
		return fmt.Errorf("builder process failed: %w", processErr)
	}
	if r.readErr != nil {
		return fmt.Errorf("read builder result: %w", r.readErr)
	}
	if r.failure != "" {
		return fmt.Errorf("builder failed: %s", r.failure)
	}
	if !r.complete {
		return fmt.Errorf("builder exited without an explicit success result; disk is not ready")
	}
	return nil
}

func vmDiskDrive(path string) string {
	// QEMU keyval syntax escapes commas by doubling them.
	return "file=" + strings.ReplaceAll(path, ",", ",,") + ",format=raw,if=virtio"
}

// vmDesktopDisplay is the window that shows the desktop on Windows.
const vmDesktopDisplay = "gtk,window-close=off,show-menubar=off"

// Windows process creation flags for QEMU (CREATE_SUSPENDED, CREATE_NO_WINDOW).
const (
	vmCreateSuspended = 0x00000004
	vmCreateNoWindow  = 0x08000000
)

// vmStartup is how Windows starts a QEMU process.
type vmStartup struct {
	HideWindow    bool
	CreationFlags uint32
}

// vmHelperStartup is for a QEMU that must show nothing.
func vmHelperStartup() vmStartup {
	return vmStartup{HideWindow: true, CreationFlags: vmCreateSuspended}
}

// vmDesktopStartup is for the QEMU that opens the desktop window.
// CREATE_NO_WINDOW keeps a console window away and does not hide the GTK one.
func vmDesktopStartup() vmStartup {
	return vmStartup{CreationFlags: vmCreateSuspended | vmCreateNoWindow}
}

// vmDesktop is one boot of the installed disk. The app and the CI boot of a
// prepared disk (#953) both build QEMU's arguments from it.
type vmDesktop struct {
	Accelerator      string
	MemoryMiB, CPUs  int
	Disk, Code, Vars string
	Display, Name    string
}

func (d vmDesktop) args() []string {
	return []string{"-accel", d.Accelerator, "-machine", "q35", "-cpu", "max", "-m", fmt.Sprint(d.MemoryMiB), "-smp", fmt.Sprint(d.CPUs),
		"-drive", vmDiskDrive(d.Disk),
		"-drive", "if=pflash,format=raw,readonly=on,file=" + qemuEscape(d.Code),
		"-drive", "if=pflash,format=raw,file=" + qemuEscape(d.Vars),
		"-nic", "user", "-display", d.Display, "-qmp", "stdio", "-monitor", "none",
		"-name", qemuEscape(d.Name)}
}

// vmSerialDiskArgs attaches a raw disk that the helper finds by its serial.
func vmSerialDiskArgs(id, path, serial string, readOnly bool) []string {
	drive := "file=" + qemuEscape(path) + ",format=raw,if=none,id=" + id
	if readOnly {
		drive += ",readonly=on"
	}
	return []string{"-drive", drive, "-device", "virtio-blk-pci,drive=" + id + ",serial=" + serial}
}

func builderStepMessage(step string) string {
	switch step {
	case "pulling":
		return "Downloading the operating system image…"
	case "installing":
		return "Installing onto the Linux disk…"
	case "finalizing":
		return "Finishing up…"
	}
	return step
}
