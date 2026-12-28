//go:build windows

package main

import (
	"fmt"
	"os"
	"time"
	"unsafe"

	"golang.org/x/sys/windows"
)

// writeLogonStatus is the startup task's part of the standard-account install. It runs as SYSTEM
// after the verdict is written. With no person recorded it removes any
// status file and does nothing else, so an administrator's own install is
// unchanged.
func writeLogonStatus(armed ArmedState, verdict RecoveryVerdict) error {
	path := logonStatusPath()
	status, ok := logonStatusFor(armed, verdict, time.Now())
	if !ok {
		return removeLogonStatus()
	}
	sddl, err := logonStatusSDDL(armed.PersonSID)
	if err != nil {
		return err
	}
	data, err := marshalJSON(status)
	if err != nil {
		return err
	}
	return writeFileWithSDDL(path, data, sddl)
}

func removeLogonStatus() error {
	if err := os.Remove(logonStatusPath()); err != nil && !os.IsNotExist(err) {
		return err
	}
	return nil
}

// writeFileWithSDDL writes data to a new file created with the given
// security descriptor, then renames it over path. The descriptor is set at
// creation, so the file never exists with an inherited DACL, and a rename
// within the volume keeps it.
func writeFileWithSDDL(path string, data []byte, sddl string) error {
	sd, err := windows.SecurityDescriptorFromString(sddl)
	if err != nil {
		return fmt.Errorf("logon status security descriptor: %w", err)
	}
	tmp := path + ".tmp"
	if err := os.Remove(tmp); err != nil && !os.IsNotExist(err) {
		return err
	}
	name, err := windows.UTF16PtrFromString(tmp)
	if err != nil {
		return err
	}
	attributes := windows.SecurityAttributes{Length: uint32(unsafe.Sizeof(windows.SecurityAttributes{})), SecurityDescriptor: sd}
	handle, err := windows.CreateFile(name, windows.GENERIC_WRITE, 0, &attributes, windows.CREATE_NEW, windows.FILE_ATTRIBUTE_NORMAL, 0)
	if err != nil {
		return fmt.Errorf("creating %s: %w", tmp, err)
	}
	file := os.NewFile(uintptr(handle), tmp)
	if _, err := file.Write(data); err != nil {
		file.Close()
		_ = os.Remove(tmp)
		return err
	}
	if err := file.Sync(); err != nil {
		file.Close()
		_ = os.Remove(tmp)
		return err
	}
	if err := file.Close(); err != nil {
		_ = os.Remove(tmp)
		return err
	}
	from, _ := windows.UTF16PtrFromString(tmp)
	to, err := windows.UTF16PtrFromString(path)
	if err != nil {
		return err
	}
	// The app of the person who signs in polls this file (LogonContinue.cs),
	// and Windows does not replace a file while it is open: try for 2 s.
	for try := 0; ; try++ {
		err = windows.MoveFileEx(from, to, windows.MOVEFILE_REPLACE_EXISTING|windows.MOVEFILE_WRITE_THROUGH)
		if err == nil || try == 20 {
			break
		}
		time.Sleep(100 * time.Millisecond)
	}
	if err != nil {
		_ = os.Remove(tmp)
		return fmt.Errorf("replacing %s: %w", path, err)
	}
	return nil
}
