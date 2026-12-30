//go:build windows

package main

import (
	"bytes"
	"context"
	"encoding/json"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"testing"
	"time"
)

// Explicit fixture-only entry point. Production has no environment-selected
// runtime, public key, or TCG fallback. Corral supplies its isolated signed tree.
func TestVMExecutionProbeRealQEMU(t *testing.T) {
	result, stderr := runFixtureProbe(t, "tcg")
	if result.Status != "passed" {
		t.Fatalf("probe: %+v\nQEMU stderr: %s", result, stderr)
	}
}

// Report only: not every host can run WHPX, so CI records the answer. The test
// fails only when the harness could not run the probe at all.
func TestVMExecutionProbeRealQEMUWHPX(t *testing.T) {
	result, stderr := runFixtureProbe(t, vmWHPXAccelerator)
	t.Logf("WHPX %s: %s\nQEMU stderr: %s", result.Status, result.Detail, stderr)
	path := os.Getenv("WOOTC_TEST_WHPX_RECEIPT")
	if path == "" {
		return
	}
	data, err := json.Marshal(map[string]string{"status": result.Status, "detail": result.Detail, "accelerator": vmWHPXAccelerator, "qemu_stderr": stderr})
	if err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(path, data, 0600); err != nil {
		t.Fatal(err)
	}
}

// runFixtureProbe boots the probe boot sector with the signed fixture runtime.
func runFixtureProbe(t *testing.T, accelerator string) (vmExecutionProbeResult, string) {
	t.Helper()
	runtimeDir := os.Getenv("WOOTC_TEST_QEMU_RUNTIME")
	if runtimeDir == "" {
		t.Skip("requires isolated signed QEMU fixture")
	}
	if err := verifyVMRuntime(runtimeDir, os.Getenv("WOOTC_TEST_ARTIFACT_PUBLIC_KEY")); err != nil {
		t.Fatal(err)
	}
	dir := t.TempDir()
	disk := filepath.Join(dir, "probe.raw")
	serial := filepath.Join(dir, "serial.log")
	if err := os.WriteFile(disk, vmProbeBootSector, 0600); err != nil {
		t.Fatal(err)
	}
	// As the app does, run outside the signed tree: a file that Windows writes
	// there would fail the next verification.
	cmd := newVMProbeCommand(filepath.Join(runtimeDir, "qemu-system-x86_64.exe"), dir, "-machine", "q35", "-accel", accelerator, "-cpu", "max", "-smp", "1", "-m", "128", "-display", "none", "-monitor", "none", "-serial", "file:"+serial, "-drive", "file="+qemuEscape(disk)+",format=raw,if=floppy,readonly=on", "-boot", "a")
	cmd.Env = vmProcessEnvironment(runtimeDir, dir)
	cmd.SysProcAttr = vmProcessAttributes()
	var stderr bytes.Buffer
	cmd.Stderr = &stderr
	owned := false
	own := func(cmd *exec.Cmd) (io.Closer, error) {
		job, err := ownVMProcess(cmd)
		owned = err == nil
		return job, err
	}
	ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
	defer cancel()
	start := time.Now()
	result := runVMExecutionProbe(ctx, cmd, serial, own)
	t.Logf("Actual Windows QEMU q35/%s execution: %s in %s", accelerator, result.Status, time.Since(start))
	if !owned {
		t.Fatalf("could not run the probe: %+v", result)
	}
	// The probe waited for QEMU to exit, so stderr is complete.
	return result, stderr.String()
}
