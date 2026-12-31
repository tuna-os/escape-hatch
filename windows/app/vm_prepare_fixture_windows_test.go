//go:build windows

package main

import (
	"context"
	"crypto/rand"
	"encoding/hex"
	"encoding/json"
	"os"
	"path/filepath"
	"testing"
	"time"
	"unsafe"

	"golang.org/x/sys/windows"
)

// The image that docs/experiments/vm-helper-2026-09-26.md records as passing.
const vmPrepareFixtureImage = "ghcr.io/tuna-os/yellowfin@sha256:ed95623a4943a75b5ea61edb914de5a9b6033c4fb2ddb9de60fa14d88861520d"

// Fixture-only entry point (#953): the app's real helper prepares a persistent
// disk under WHPX. The guest outcome is report only. The test fails when the
// harness could not run the helper at all.
func TestVMPrepareRealHelperWHPX(t *testing.T) {
	drive := os.Getenv("WOOTC_TEST_PREPARE_DRIVE")
	receiptPath := os.Getenv("WOOTC_TEST_PREPARE_RECEIPT")
	if drive == "" || receiptPath == "" {
		t.Skip("requires an installed test-signed runtime on a disposable volume")
	}
	setStorageDrive(drive)
	t.Cleanup(func() { setStorageDrive("") })
	if err := verifyVMRuntime(qemuDir(), os.Getenv("WOOTC_TEST_ARTIFACT_PUBLIC_KEY")); err != nil {
		t.Fatal(err)
	}
	for _, dir := range []string{previewDir(), filepath.Dir(managedVMRootDisk())} {
		if err := os.MkdirAll(dir, 0700); err != nil {
			t.Fatal(err)
		}
	}

	// The default disks when they fit, else the helper's own minimums. Either
	// way createVMImageFiles applies the production admission check.
	plan, minimums, err := currentVMStoragePlan()
	if err != nil {
		t.Fatal(err)
	}
	free, err := vmFreeBytes(wootcDir())
	if err != nil {
		t.Fatal(err)
	}
	if plan.admit(minimums, free) != nil {
		plan.Target, plan.Scratch = minimums.Target, minimums.Scratch
	}
	if err := createVMImageFiles(vmStorageSelection{Plan: plan, Minimums: minimums}); err != nil {
		t.Fatal(err)
	}

	secret := make([]byte, 20)
	if _, err := rand.Read(secret); err != nil {
		t.Fatal(err)
	}
	hash, err := hashPassword(hex.EncodeToString(secret[4:]))
	if err != nil {
		t.Fatal(err)
	}
	state := VMState{SchemaVersion: 1, InstallID: newVMID(), RunID: newVMID(), Image: vmPrepareFixtureImage, DiskPath: managedVMRootDisk(), Phase: vmPreparing, Username: "t" + hex.EncodeToString(secret[:4]), AccountOutcome: "created"}

	ctx, cancel := context.WithTimeout(context.Background(), 60*time.Minute)
	defer cancel()
	stop := make(chan struct{})
	peak := make(chan [2]uint64, 1)
	go func() {
		var most [2]uint64
		ticker := time.NewTicker(5 * time.Second)
		defer ticker.Stop()
		for done := false; !done; {
			select {
			case <-stop:
				done = true
			case <-ticker.C:
			}
			for i, path := range []string{managedVMRootDisk(), filepath.Join(previewDir(), "scratch.disk")} {
				most[i] = max(most[i], vmAllocatedBytes(path))
			}
		}
		peak <- most
	}()

	start := time.Now()
	cap := VMCapability{Available: true, Accelerator: vmWHPXAccelerator, QEMUPath: qemuExe()}
	runErr := NewApp().runBuilderVM(ctx, cap, &state, hash)
	elapsed := time.Since(start)
	close(stop)
	used := <-peak

	logs := filepath.Join(previewDir(), state.RunID)
	outcome, detail := vmPrepareOutcome(runErr, logs+"-builder.log", logs+"-serial.log"), ""
	if runErr != nil {
		detail = runErr.Error()
	}
	data, err := json.MarshalIndent(map[string]any{
		"outcome": outcome, "detail": detail, "accelerator": vmWHPXAccelerator, "image": state.Image,
		"run_id": state.RunID, "elapsed_seconds": int(elapsed.Seconds()), "volume_free_bytes_before": free,
		"target_capacity_bytes": plan.Target, "scratch_capacity_bytes": plan.Scratch,
		"target_peak_bytes": used[0], "scratch_peak_bytes": used[1],
	}, "", "  ")
	if err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(receiptPath, data, 0600); err != nil {
		t.Fatal(err)
	}
	t.Logf("helper preparation %s after %s: %s", outcome, elapsed, data)
	// QEMU names a rejected option here, so the job log shows the cause.
	if stderr, err := os.ReadFile(logs + "-builder-error.log"); err == nil && len(stderr) > 0 {
		t.Logf("QEMU stderr:\n%s", stderr[max(0, len(stderr)-4096):])
	}
	if outcome == "harness error" {
		t.Fatal(runErr)
	}
}

// vmAllocatedBytes is the space a sparse file takes, not its capacity.
func vmAllocatedBytes(path string) uint64 {
	name, err := windows.UTF16PtrFromString(path)
	if err != nil {
		return 0
	}
	var high uint32
	low, _, callErr := windows.NewLazySystemDLL("kernel32.dll").NewProc("GetCompressedFileSizeW").Call(uintptr(unsafe.Pointer(name)), uintptr(unsafe.Pointer(&high)))
	if uint32(low) == 0xffffffff && callErr != windows.ERROR_SUCCESS {
		return 0
	}
	return uint64(high)<<32 | uint64(uint32(low))
}
