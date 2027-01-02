//go:build windows

package main

import (
	"context"
	"crypto/rand"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"io/fs"
	"os"
	"os/exec"
	"path/filepath"
	"testing"
	"time"
	"unsafe"

	"golang.org/x/sys/windows"
)

// The amd64 yellowfin:gnome image of 2026-12-19. It must ship the
// org.gnome.shell schema: without it GNOME Shell aborted and the screen of run
// 52946361459 stayed black.
const vmPrepareFixtureImage = "ghcr.io/tuna-os/yellowfin@sha256:c979412420c81f31ceb9bc9737ca875f6d8537b0c321212b1746ea857d55f87f"

// Fixture-only entry point (#953): the app's real helper prepares a persistent
// disk under WHPX, and after a pass that disk is booted. Both guest outcomes are
// report only. The test fails when the harness could not run the helper or QEMU.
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
	receipt := map[string]any{
		"outcome": outcome, "detail": detail, "accelerator": vmWHPXAccelerator, "image": state.Image,
		"run_id": state.RunID, "elapsed_seconds": int(elapsed.Seconds()), "volume_free_bytes_before": free,
		"target_capacity_bytes": plan.Target, "scratch_capacity_bytes": plan.Scratch,
		"target_peak_bytes": used[0], "scratch_peak_bytes": used[1],
		"boot_outcome": "not run",
		// Whether a file of the first boot is there in a second boot of the
		// same disk. This does not prove a direct start of that disk.
		"marker_first_boot": "not run", "marker_second_boot": "not run",
		// Whether QEMU opens a window with the display of the app.
		"window_outcome": "not run",
		// The read-only native boot export of the disk. Not a direct start.
		"export_outcome": "not run",
		// Whether the marker is there when a copy of the disk, on an NTFS volume
		// of a temporary VHD, is started with the exported kernel and native
		// initramfs. Not a direct start: no ESP, firmware or Secure Boot.
		"native_disk_outcome": "not run", "marker_native_disk": "not run",
		// The runner's processor: hosted runners do not all have the same one.
		"host_cpu": os.Getenv("PROCESSOR_IDENTIFIER"),
		// The processor that the accelerator gave the helper's guest.
		"guest_cpu": vmGuestCPU(logs + "-serial.log"),
	}
	writeReceipt := func() []byte {
		data, err := json.MarshalIndent(receipt, "", "  ")
		if err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(receiptPath, data, 0600); err != nil {
			t.Fatal(err)
		}
		return data
	}
	t.Logf("helper preparation %s after %s: %s", outcome, elapsed, writeReceipt())
	// QEMU names a rejected option here, so the job log shows the cause.
	if stderr, err := os.ReadFile(logs + "-builder-error.log"); err == nil && len(stderr) > 0 {
		t.Logf("QEMU stderr:\n%s", stderr[max(0, len(stderr)-4096):])
	}
	if outcome != "passed" {
		for _, suffix := range []string{"-builder.log", "-serial.log"} {
			t.Logf("end of %s:\n%s", suffix[1:], vmLogTail(logs+suffix, hash))
		}
	}
	if outcome == "harness error" {
		t.Fatal(runErr)
	}
	if outcome != "passed" {
		return
	}

	boot := bootPreparedDisk(t, cap, state, logs, "none", vmBootWindow, vmMarkerArgs(state.RunID, state.Username, true), nil)
	receipt["boot_outcome"], receipt["boot_detail"] = boot.outcome, boot.detail
	receipt["boot_elapsed_seconds"], receipt["boot_pictures"] = int(boot.elapsed.Seconds()), boot.pictures
	marker := vmMarkerReport(logs + "-boot-serial.log")
	receipt["marker_first_boot"], receipt["boot_shutdown"] = marker, boot.shutdown
	t.Logf("boot of the prepared disk: %s", writeReceipt())
	reportBootLogs(t, logs, hash)
	if boot.outcome == "harness error" {
		t.Fatal(boot.detail)
	}
	if marker != "written" {
		return
	}

	// The same disk and firmware variables again. The names keep the upload
	// patterns of the workflow.
	again := bootPreparedDisk(t, cap, state, logs+"-second", "none", vmSecondBootWindow, vmMarkerArgs(state.RunID, state.Username, false), nil)
	receipt["second_boot_outcome"], receipt["second_boot_detail"] = again.outcome, again.detail
	receipt["second_boot_elapsed_seconds"], receipt["second_boot_pictures"] = int(again.elapsed.Seconds()), again.pictures
	receipt["second_boot_shutdown"] = again.shutdown
	receipt["marker_second_boot"] = vmMarkerReport(logs + "-second-boot-serial.log")
	t.Logf("second boot of the prepared disk: %s", writeReceipt())
	reportBootLogs(t, logs+"-second", hash)
	if again.outcome == "harness error" {
		t.Fatal(again.detail)
	}
	// Before the window boot: the export needs the clean stop of the second
	// boot, and a window boot that is not shut down would take that away.
	receipt["export_outcome"], receipt["export_detail"] = reportNativeExport(t)
	t.Logf("native boot export: %s", writeReceipt())
	reportDesktopWindow(t, cap, state, logs+"-window", receipt)
	t.Logf("boot with the app's display: %s", writeReceipt())
	reportBootLogs(t, logs+"-window", hash)
	// Last: it needs the export, and the proofs above do not wait for it.
	if receipt["export_outcome"] == "passed" {
		reportNativeDisk(t, cap, state, logs+"-native", receipt)
	} else {
		receipt["native_disk_detail"] = "the native boot export did not pass"
	}
	t.Logf("boot of a copy with the native initramfs: %s", writeReceipt())
	reportBootLogs(t, logs+"-native", hash)
}

// reportNativeExport runs the app's native boot export on the stopped disk.
// Every result is recorded and none fails the test.
func reportNativeExport(t *testing.T) (outcome, detail string) {
	t.Helper()
	state, err := readVMState(vmStatePath(wootcDir()))
	if err != nil {
		return "not run", err.Error()
	}
	if state.Phase != vmStopped {
		return "not run", fmt.Sprintf("the disk is %s, not %s: %s", state.Phase, vmStopped, state.Error)
	}
	// A plain go test has no embedded key.
	oldKey := artifactPublicKey
	t.Cleanup(func() { artifactPublicKey = oldKey })
	artifactPublicKey = os.Getenv("WOOTC_TEST_ARTIFACT_PUBLIC_KEY")
	if err := trustFixtureState(wootcDir()); err != nil {
		return "not run", "make the fixture state folder trusted: " + err.Error()
	}
	if err := NewApp().prepareVMNativeExport(); err != nil {
		return "failed", err.Error()
	}
	return "passed", ""
}

// trustFixtureState gives the fixture's state tree the owner and access rules
// that the app creates it with. The runtime install of the job made it with
// inherited rights, which the app refuses and never repairs.
func trustFixtureState(root string) error {
	sd, err := windows.SecurityDescriptorFromString(stateDirectorySDDL)
	if err != nil {
		return err
	}
	owner, _, err := sd.Owner()
	if err != nil {
		return err
	}
	acl, _, err := sd.DACL()
	if err != nil {
		return err
	}
	return filepath.WalkDir(root, func(path string, _ fs.DirEntry, walkErr error) error {
		if walkErr != nil {
			return walkErr
		}
		return windows.SetNamedSecurityInfo(path, windows.SE_FILE_OBJECT,
			windows.OWNER_SECURITY_INFORMATION|windows.DACL_SECURITY_INFORMATION|windows.PROTECTED_DACL_SECURITY_INFORMATION,
			owner, nil, acl, nil)
	})
}

// reportDesktopWindow boots the same disk once more with the display of the
// app, and takes pictures of the Windows screen. A hosted runner may have no
// usable desktop session, so every result is recorded and none fails the test.
func reportDesktopWindow(t *testing.T, cap VMCapability, state VMState, logs string, receipt map[string]any) {
	t.Helper()
	var seen []vmHostWindow
	pictures, screenError := 0, ""
	boot := bootPreparedDisk(t, cap, state, logs, vmDesktopDisplay, vmWindowBootWindow, nil, func(n, pid int) {
		windowsNow, err := vmProcessWindows(uint32(pid))
		if err != nil {
			t.Logf("windows of QEMU: %v", err)
		}
		seen = append(seen, windowsNow...)
		// The name matches the picture pattern of the workflow upload.
		if err := saveHostScreen(fmt.Sprintf("%s-boot-screen-%02d.png", logs, n)); err != nil {
			screenError = err.Error()
			t.Logf("Windows screen picture %d: %v", n, err)
		} else {
			pictures++
		}
	})
	stderr, _ := os.ReadFile(logs + "-boot-error.log")
	receipt["window_outcome"], receipt["window_detail"] = vmWindowReport(seen, boot.detail, string(stderr))
	receipt["window_elapsed_seconds"], receipt["window_guest_pictures"] = int(boot.elapsed.Seconds()), boot.pictures
	receipt["window_screen_pictures"], receipt["window_screen_error"] = pictures, screenError
	receipt["window_shutdown"] = boot.shutdown
}

// vmProcessWindows lists the top-level windows that a process owns.
func vmProcessWindows(pid uint32) ([]vmHostWindow, error) {
	getRect := windows.NewLazySystemDLL("user32.dll").NewProc("GetWindowRect")
	var out []vmHostWindow
	each := windows.NewCallback(func(hwnd windows.HWND, _ uintptr) uintptr {
		var owner uint32
		if _, err := windows.GetWindowThreadProcessId(hwnd, &owner); err != nil || owner != pid {
			return 1
		}
		var class [256]uint16
		_, _ = windows.GetClassName(hwnd, &class[0], int32(len(class)))
		var rect windows.Rect
		_, _, _ = getRect.Call(uintptr(hwnd), uintptr(unsafe.Pointer(&rect)))
		out = append(out, vmHostWindow{Class: windows.UTF16ToString(class[:]), Visible: windows.IsWindowVisible(hwnd),
			Width: int(rect.Right - rect.Left), Height: int(rect.Bottom - rect.Top)})
		return 1
	})
	err := windows.EnumWindows(each, nil)
	return out, err
}

// saveHostScreen writes a picture of the Windows screen.
func saveHostScreen(path string) error {
	const script = `$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Windows.Forms, System.Drawing
$area = [System.Windows.Forms.SystemInformation]::VirtualScreen
$image = New-Object System.Drawing.Bitmap $area.Width, $area.Height
[System.Drawing.Graphics]::FromImage($image).CopyFromScreen($area.Location, [System.Drawing.Point]::Empty, $area.Size)
$image.Save($env:WOOTC_SCREEN_PATH, [System.Drawing.Imaging.ImageFormat]::Png)`
	ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
	defer cancel()
	cmd := exec.CommandContext(ctx, "powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script)
	cmd.Env = append(os.Environ(), "WOOTC_SCREEN_PATH="+path)
	if out, err := cmd.CombinedOutput(); err != nil {
		return fmt.Errorf("%w: %s", err, out[:min(len(out), 1024)])
	}
	return nil
}

func reportBootLogs(t *testing.T, logs, hash string) {
	t.Helper()
	if stderr, err := os.ReadFile(logs + "-boot-error.log"); err == nil && len(stderr) > 0 {
		t.Logf("QEMU boot stderr:\n%s", stderr[max(0, len(stderr)-4096):])
	}
	t.Logf("end of %s:\n%s", filepath.Base(logs+"-boot-serial.log"), vmLogTail(logs+"-boot-serial.log", hash))
}

const (
	vmBootWindow          = 10 * time.Minute
	vmSecondBootWindow    = 5 * time.Minute
	vmWindowBootWindow    = 3 * time.Minute
	vmShutdownWait        = 2 * time.Minute
	vmBootPictureInterval = 30 * time.Second
)

type vmBootResult struct {
	outcome, detail string
	elapsed         time.Duration
	pictures        int
	// How a QEMU that ran for the whole window was stopped.
	shutdown string
}

// bootPreparedDisk boots the disk as launchManagedDesktop does, with the given
// display, a serial log and the diagnostics unit, and takes a picture of the
// guest screen at intervals. onPicture, if set, also gets each interval. After the window it asks the guest to shut down, and
// stops QEMU if the guest does not.
func bootPreparedDisk(t *testing.T, cap VMCapability, state VMState, logs, display string, window time.Duration, credentials []string, onPicture func(n, pid int)) vmBootResult {
	t.Helper()
	serialPath := logs + "-boot-serial.log"
	failed := func(err error) vmBootResult {
		return vmBootResult{outcome: vmBootOutcome(err, false, 0, serialPath), detail: err.Error()}
	}
	release, err := acquireVMLock(managedVMRootDisk())
	if err != nil {
		return failed(err)
	}
	// The session releases the lock when QEMU exits, once it has started.
	started := false
	defer func() {
		if !started {
			release()
		}
	}()
	state.Phase = vmReady
	if err := vmLaunchAllowed(state, managedVMRootDisk()); err != nil {
		return failed(err)
	}
	if err := verifyVMDiskReleased(state.DiskPath); err != nil {
		return failed(err)
	}
	if err := createVMVars(); err != nil {
		return failed(err)
	}
	extra := append([]string{"-serial", "file:" + serialPath}, vmBootDiagnosticArgs()...)
	extra = append(extra, credentials...)
	cmd, err := vmDesktopCommand(cap, state.DiskPath, display, extra...)
	if err != nil {
		return failed(err)
	}
	stderr, err := os.OpenFile(logs+"-boot-error.log", os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0600)
	if err != nil {
		return failed(err)
	}
	defer stderr.Close()
	cmd.Stderr = stderr
	session, err := startManagedVM(cmd, vmStatePath(wootcDir()), state, release, ownVMProcess)
	if err != nil {
		return failed(err)
	}
	started = true
	defer func() { _ = session.force() }()

	start := time.Now()
	ticker := time.NewTicker(vmBootPictureInterval)
	defer ticker.Stop()
	end := time.After(window)
	var result vmBootResult
	exited := false
	for n, done := 1, false; !done; {
		select {
		case <-session.done:
			exited, done = true, true
			result.detail = session.snapshot().Error
		case <-end:
			done = true
		case <-ticker.C:
			if err := saveVMScreen(session, fmt.Sprintf("%s-boot-%02d", logs, n)); err != nil {
				result.detail = err.Error()
				t.Logf("picture %d: %v", n, err)
			} else {
				result.pictures++
			}
			if onPicture != nil {
				onPicture(n, cmd.Process.Pid)
			}
			n++
		}
	}
	result.elapsed = time.Since(start)
	result.outcome = vmBootOutcome(nil, exited, result.pictures, serialPath)
	if !exited {
		ctx, cancel := context.WithTimeout(context.Background(), vmShutdownWait)
		defer cancel()
		result.shutdown = "clean"
		if err := session.stop(ctx); err != nil {
			// The marker unit ran sync, so its file does not need a shutdown:
			// the deferred force stops a QEMU that still runs.
			result.shutdown = "not clean: " + err.Error()
		}
	}
	return result
}

// saveVMScreen writes the guest screen to base.png.
func saveVMScreen(session *vmSession, base string) error { return saveQMPScreen(session.qmp, base) }

func saveQMPScreen(qmp *qmpClient, base string) error {
	ppm := base + ".ppm"
	defer os.Remove(ppm)
	if _, err := qmp.request(context.Background(), "screendump", map[string]string{"filename": ppm}); err != nil {
		return err
	}
	data, err := os.ReadFile(ppm)
	if err != nil {
		return err
	}
	picture, err := vmScreenPNG(data)
	if err != nil {
		return err
	}
	return os.WriteFile(base+".png", picture, 0600)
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
