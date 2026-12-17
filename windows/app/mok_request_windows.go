//go:build windows

package main

import (
	"errors"
	"fmt"
	"path/filepath"
	"unsafe"

	"golang.org/x/sys/windows"
)

var (
	procGetFirmwareEnvironmentVariableExW = windows.NewLazySystemDLL("kernel32.dll").NewProc("GetFirmwareEnvironmentVariableExW")
	procSetFirmwareEnvironmentVariableExW = windows.NewLazySystemDLL("kernel32.dll").NewProc("SetFirmwareEnvironmentVariableExW")
)

// firmwareMokStore reads and writes the shim GUID's variables through
// Get/SetFirmwareEnvironmentVariableExW. Both need SeSystemEnvironmentPrivilege
// enabled in the token: an elevated administrator and SYSTEM hold it, but
// disabled.
type firmwareMokStore struct{}

func enableSystemEnvironmentPrivilege() error {
	var token windows.Token
	if err := windows.OpenProcessToken(windows.CurrentProcess(), windows.TOKEN_ADJUST_PRIVILEGES|windows.TOKEN_QUERY, &token); err != nil {
		return fmt.Errorf("opening the process token: %w", err)
	}
	defer token.Close()
	var luid windows.LUID
	if err := windows.LookupPrivilegeValue(nil, windows.StringToUTF16Ptr("SeSystemEnvironmentPrivilege"), &luid); err != nil {
		return fmt.Errorf("looking up SeSystemEnvironmentPrivilege: %w", err)
	}
	tp := windows.Tokenprivileges{PrivilegeCount: 1}
	tp.Privileges[0] = windows.LUIDAndAttributes{Luid: luid, Attributes: windows.SE_PRIVILEGE_ENABLED}
	if err := windows.AdjustTokenPrivileges(token, false, &tp, 0, nil, nil); err != nil {
		return fmt.Errorf("enabling SeSystemEnvironmentPrivilege: %w", err)
	}
	// AdjustTokenPrivileges succeeds with ERROR_NOT_ALL_ASSIGNED when the
	// token does not hold the privilege at all.
	if errors.Is(windows.GetLastError(), windows.ERROR_NOT_ALL_ASSIGNED) {
		return fmt.Errorf("this account does not hold SeSystemEnvironmentPrivilege")
	}
	return nil
}

func (firmwareMokStore) Get(name string) ([]byte, uint32, bool, error) {
	n, err := windows.UTF16PtrFromString(name)
	if err != nil {
		return nil, 0, false, err
	}
	g, _ := windows.UTF16PtrFromString(shimLockGUID)
	for size := 64 * 1024; size <= 4*1024*1024; size *= 4 {
		buf := make([]byte, size)
		var attrs uint32
		r, _, callErr := procGetFirmwareEnvironmentVariableExW.Call(
			uintptr(unsafe.Pointer(n)), uintptr(unsafe.Pointer(g)),
			uintptr(unsafe.Pointer(&buf[0])), uintptr(size), uintptr(unsafe.Pointer(&attrs)))
		if r != 0 {
			return buf[:r], attrs, true, nil
		}
		switch {
		case errors.Is(callErr, windows.ERROR_ENVVAR_NOT_FOUND):
			return nil, 0, false, nil
		case errors.Is(callErr, windows.ERROR_INSUFFICIENT_BUFFER):
			continue
		default:
			return nil, 0, false, fmt.Errorf("reading %s: %w", name, callErr)
		}
	}
	return nil, 0, false, fmt.Errorf("reading %s: larger than 4 MiB", name)
}

func (firmwareMokStore) Set(name string, data []byte, attrs uint32) error {
	n, err := windows.UTF16PtrFromString(name)
	if err != nil {
		return err
	}
	g, _ := windows.UTF16PtrFromString(shimLockGUID)
	var p uintptr
	if len(data) > 0 {
		p = uintptr(unsafe.Pointer(&data[0]))
	}
	r, _, callErr := procSetFirmwareEnvironmentVariableExW.Call(
		uintptr(unsafe.Pointer(n)), uintptr(unsafe.Pointer(g)), p, uintptr(len(data)), uintptr(attrs))
	if r == 0 {
		// Deleting a variable that does not exist is not a failure.
		if len(data) == 0 && errors.Is(callErr, windows.ERROR_ENVVAR_NOT_FOUND) {
			return nil
		}
		return callErr
	}
	return nil
}

// readESPGrubEnv returns EFI\wootc\grubenv from this PC's ESP, and the ESP
// root so the caller can write it back. The caller releases the letter.
func readESPGrubEnv() (string, []byte, error) {
	esp, err := findESP()
	if err != nil {
		return "", nil, err
	}
	data, err := readBoundedFile(filepath.Join(esp, "EFI", "wootc", "grubenv"), grubEnvSize)
	if err != nil {
		return esp, nil, err
	}
	return esp, data, nil
}

// observeMok reads the firmware and the ESP. It changes nothing.
func observeMok(root string, needsMok bool) (MokObservation, savedMokRequest) {
	var store mokVarStore
	if enableSystemEnvironmentPrivilege() == nil {
		store = firmwareMokStore{}
	}
	_, grubenv, _ := readESPGrubEnv()
	releaseESPLetter()
	return observeMokWith(store, root, grubenv, needsMok)
}

// writeMokObservationAtStartup records the facts for the verdict and the
// E2E harness. It runs from the SYSTEM startup task, only while the first
// boot of an image that needs the key is pending.
func writeMokObservationAtStartup(root string, needsMok bool) {
	clearMokObservationIn(root)
	if !needsMok {
		return
	}
	o, _ := observeMok(root, needsMok)
	_ = marshalJSONToFile(mokObservationPathIn(root), o)
}

// prepareMokRetry runs from Continue before the one-shot is armed. It
// returns true when it asked for the key again; the restart then does not
// count toward maxFirstBootResumes. It returns an error, and arms nothing,
// when a request was needed and could not be written.
func prepareMokRetry(root, imageRef string) (bool, error) {
	needsMok := imageNeedsMok(imageRef)
	if !needsMok {
		return false, nil
	}
	// Without the privilege the firmware cannot be read: observeMokWith
	// then refuses to guess, and a refused start reads as "cannot".
	var store mokVarStore
	if enableSystemEnvironmentPrivilege() == nil {
		store = firmwareMokStore{}
	}
	esp, grubenv, _ := readESPGrubEnv()
	defer releaseESPLetter()
	o, saved := observeMokWith(store, root, grubenv, needsMok)
	_ = marshalJSONToFile(mokObservationPathIn(root), o)
	switch o.Action {
	case mokActionNone:
		return false, nil
	case mokActionLimit:
		return false, fmt.Errorf("the blue screen timed out %d times, so the app does not show it again. Windows starts normally. Uninstall %s, or reinstall it",
			o.Retries, installedSystemName())
	case mokActionCannot:
		return false, fmt.Errorf("the blue screen timed out, and the app cannot show it again (%s). Windows starts normally. Uninstall %s, or reinstall it",
			o.Reason, installedSystemName())
	}
	// Count before anything is written, as recordFirstBootResume does: a
	// restart that never comes back to write anything is still counted.
	attempts := o.Retries + 1
	if err := writeMokRetryIn(root, attempts, saved.New, false); err != nil {
		return false, fmt.Errorf("recording the new key request: %w", err)
	}
	// Clear GRUB's record first. If the request then cannot be written, the
	// next refused start records it again, and nothing asks for the key on
	// the strength of an old record after a later enrolment.
	cleared, err := grubEnvWithout(grubenv, grubKernelRefusedVar)
	if err == nil {
		err = writeESPFileAtomic(filepath.Join(esp, "EFI", "wootc", "grubenv"), cleared)
	}
	if err != nil {
		return false, fmt.Errorf("clearing the record of the refused start: %w", err)
	}
	if err := recreateMokRequest(store, saved); err != nil {
		return false, fmt.Errorf("the key request could not be written again: %w", err)
	}
	if err := writeMokRetryIn(root, attempts, saved.New, true); err != nil {
		return false, fmt.Errorf("recording the new key request: %w", err)
	}
	return true, nil
}
