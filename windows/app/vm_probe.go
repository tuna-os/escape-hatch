package main

import (
	"context"
	_ "embed"
	"fmt"
	"io"
	"os"
	"os/exec"
	"strings"
	"time"
)

//go:embed vmprobe/serial-boot.img
var vmProbeBootSector []byte

const vmProbeMarker = "WOOTC_WHPX_BOOTSECTOR_EXECUTED"

const vmWHPXAccelerator = "whpx,kernel-irqchip=off"

// newVMProbeCommand keeps the guest runtime in its authenticated bundle but
// runs QEMU from disposable state. Windows may write compatibility caches
// relative to the current directory; those files must not land in qemuDir().
func newVMProbeCommand(qemuPath, workingDir string, args ...string) *exec.Cmd {
	cmd := exec.Command(qemuPath, args...)
	cmd.Dir = workingDir
	return cmd
}

// vmProbeFailureReason explains in plain language why the Linux window cannot
// run, from what QEMU printed as it stopped.
func vmProbeFailureReason(stderr string) string {
	lower := strings.ToLower(stderr)
	switch {
	case strings.Contains(lower, "whpx") || strings.Contains(lower, "hypervisor"):
		return "Linux cannot run in a window because Windows virtualization is turned off or blocked on this PC. Turn on \"Windows Hypervisor Platform\" in Windows Features and virtualization in the PC firmware settings, or install with the restart option instead."
	case strings.Contains(lower, "memory") || strings.Contains(lower, "alloc"):
		return "Linux cannot run in a window because this PC has too little free memory right now. Close other apps and try again, or install with the restart option instead."
	}
	return "Linux stopped before it could start in a window on this PC. You can still install with the restart option."
}

type vmExecutionProbeResult struct {
	Status      string
	Detail      string
	Accelerator string
}

// Read guest serial from a newly created file, never process liveness or an
// old diagnostic log. The image is a read-only 512-byte program with no OS or
// user data. Terminating this probe cannot interrupt a writable filesystem.
func runVMExecutionProbe(ctx context.Context, cmd *exec.Cmd, serialPath string, own func(*exec.Cmd) (io.Closer, error)) vmExecutionProbeResult {
	result := vmExecutionProbeResult{Status: "failed"}
	serial, err := os.OpenFile(serialPath, os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0600)
	if err != nil {
		result.Detail = "Linux in a window could not be checked on this PC. You can still install with the restart option."
		return result
	}
	serial.Close()
	if err = cmd.Start(); err != nil {
		result.Detail = fmt.Sprintf("Linux in a window could not be started to check this PC (%v). You can still install with the restart option.", err)
		return result
	}
	job, err := own(cmd)
	if err != nil {
		cmd.Process.Kill()
		cmd.Wait()
		result.Detail = "Linux in a window could not be checked safely on this PC. You can still install with the restart option."
		return result
	}
	done := make(chan error, 1)
	go func() { done <- cmd.Wait() }()
	defer func() { _ = cmd.Process.Kill(); _ = job.Close(); <-done }()
	ticker := time.NewTicker(100 * time.Millisecond)
	defer ticker.Stop()
	for {
		select {
		case <-ctx.Done():
			result.Status = "timed_out"
			result.Detail = "Checking whether Linux can run in a window took too long. A slow or busy PC, or too little free memory, can cause this; it does not mean this PC is unsupported. Close other apps and try again, or install with the restart option."
			return result
		case err := <-done:
			done <- err // leave the single completion for the cleanup barrier
			result.Detail = "Linux in a window stopped before it could start on this PC. You can still install with the restart option."
			return result
		case <-ticker.C:
			data, err := readLocalMetadata(serialPath, 8192)
			if err == nil && strings.Contains(string(data), vmProbeMarker) {
				result.Status = "passed"
				return result
			}
		}
	}
}
