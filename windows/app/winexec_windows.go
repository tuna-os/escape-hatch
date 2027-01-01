//go:build windows

package main

import (
	"context"
	"os/exec"
	"strings"
	"sync"
	"syscall"
	"time"
)

// ── Helpers ───────────────────────────────────────────────────────────────────

func runCmd(name string, args ...string) (string, error) {
	cmd := exec.Command(name, args...)
	cmd.SysProcAttr = &syscall.SysProcAttr{HideWindow: true}
	out, err := cmd.CombinedOutput()
	return string(out), err
}

func runPowerShell(script string) error {
	_, err := runPowerShellReporting(script)
	return err
}

// runPowerShellReporting is runPowerShellOutput for a script that stops on its
// first error: the returned error carries PowerShell's own message.
func runPowerShellReporting(script string) (string, error) {
	out, err := runPowerShellOutput(powerShellReportingScript(script))
	return out, powerShellFailure(out, err)
}

func runPowerShellOutput(script string) (string, error) {
	return runCmd("powershell", "-NoProfile", "-NonInteractive",
		"-ExecutionPolicy", "Bypass", "-Command", script)
}

// runPowerShellContext is runPowerShellOutput with a process that ctx ends.
func runPowerShellContext(ctx context.Context, script string) (string, error) {
	cmd := exec.CommandContext(ctx, "powershell", "-NoProfile", "-NonInteractive",
		"-ExecutionPolicy", "Bypass", "-Command", script)
	cmd.SysProcAttr = &syscall.SysProcAttr{HideWindow: true}
	// A child of PowerShell can keep the output open after the process ends.
	cmd.WaitDelay = time.Second
	out, err := cmd.CombinedOutput()
	return string(out), err
}

func restrictFileACL(path string) error {
	// icacls: grant only SYSTEM and Administrators, remove all others
	_, err := runCmd("icacls", path,
		"/inheritance:r",
		"/grant:r", `NT AUTHORITY\SYSTEM:(R,W)`,
		"/grant:r", `BUILTIN\Administrators:(R,W)`,
	)
	return err
}

// wootcDir returns the Windows installation directory.
// storageDrive is the drive letter (no colon) where root.disk + vault
// live; empty means C:. Set from InstallConfig.StorageDrive so BitLocker
// installs can place them on an unencrypted volume (SPEC §3.5).
var (
	storageDriveMu sync.RWMutex
	storageDrive   = ""
)

func setStorageDrive(letter string) {
	storageDriveMu.Lock()
	defer storageDriveMu.Unlock()
	storageDrive = strings.TrimSuffix(strings.ToUpper(strings.TrimSpace(letter)), ":")
}

func wootcDir() string {
	storageDriveMu.RLock()
	d := storageDrive
	storageDriveMu.RUnlock()
	if d == "" {
		d = "C"
	}
	return d + `:\wootc`
}
