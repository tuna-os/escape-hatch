//go:build windows

package main

import (
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"time"
	"unsafe"

	"golang.org/x/sys/windows"
)

// logonStatusLimit bounds the read of the status file.
const logonStatusLimit = 64 << 10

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
	if err := windows.MoveFileEx(from, to, windows.MOVEFILE_REPLACE_EXISTING|windows.MOVEFILE_WRITE_THROUGH); err != nil {
		_ = os.Remove(tmp)
		return fmt.Errorf("replacing %s: %w", path, err)
	}
	return nil
}

// readLogonStatusAsPerson finds this account's logon status on the fixed
// drives. It runs unelevated, in the person's own account. The state
// directory itself is closed to the account; the file is opened by its
// full path (Windows grants every account "bypass traverse checking") and
// its own descriptor must prove that only SYSTEM or Administrators wrote it.
// os.ErrNotExist means no drive holds one this account may read.
func readLogonStatusAsPerson() (LogonStatus, error) {
	roots, err := windowsFixedStateRoots()
	if err != nil {
		return LogonStatus{}, err
	}
	var found []LogonStatus
	for _, root := range roots {
		status, err := readLogonStatusFile(filepath.Join(root, "install", logonStatusName))
		if errors.Is(err, os.ErrNotExist) || errors.Is(err, os.ErrPermission) {
			continue // none here, or another account's
		}
		if err != nil {
			return LogonStatus{}, err
		}
		found = append(found, status)
	}
	switch len(found) {
	case 0:
		return LogonStatus{}, os.ErrNotExist
	case 1:
		return found[0], nil
	default:
		return LogonStatus{}, fmt.Errorf("more than one drive holds a logon status")
	}
}

func readLogonStatusFile(path string) (LogonStatus, error) {
	file, err := os.Open(path)
	if err != nil {
		return LogonStatus{}, err
	}
	defer file.Close()
	// The descriptor of the open handle, so the checked file is the read one.
	sd, err := windows.GetSecurityInfo(windows.Handle(file.Fd()), windows.SE_FILE_OBJECT,
		windows.OWNER_SECURITY_INFORMATION|windows.DACL_SECURITY_INFORMATION)
	if err != nil {
		return LogonStatus{}, fmt.Errorf("reading the logon status descriptor: %w", err)
	}
	if err := validateStateDescriptor(sd, false); err != nil {
		return LogonStatus{}, fmt.Errorf("logon status at %s is not protected: %w", path, err)
	}
	data, err := io.ReadAll(io.LimitReader(file, logonStatusLimit+1))
	if err != nil {
		return LogonStatus{}, err
	}
	if len(data) > logonStatusLimit {
		return LogonStatus{}, fmt.Errorf("logon status at %s is too large", path)
	}
	var status LogonStatus
	if err := unmarshalJSON(data, &status); err != nil {
		return LogonStatus{}, fmt.Errorf("parsing %s: %w", path, err)
	}
	return status, nil
}

// personLogonOpenRecordPath is where a standard account records that the
// logon task opened the app: the account cannot write the state directory.
func personLogonOpenRecordPath() (string, error) {
	local, err := windows.KnownFolderPath(windows.FOLDERID_LocalAppData, 0)
	if err != nil {
		return "", err
	}
	return filepath.Join(local, "wootc", "logon-open.json"), nil
}
