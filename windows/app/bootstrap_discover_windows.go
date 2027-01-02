//go:build windows

package main

import (
	"errors"

	"golang.org/x/sys/windows"
)

// windowsRemovableRoots lists the removable drives, A to Z.
func windowsRemovableRoots() ([]string, error) {
	drives, err := windows.GetLogicalDrives()
	if err != nil {
		return nil, err
	}
	var roots []string
	for i := uint32(0); i < 26; i++ {
		if drives&(1<<i) == 0 {
			continue
		}
		volume := string(rune('A'+i)) + `:\`
		p, err := windows.UTF16PtrFromString(volume)
		if err != nil {
			return nil, err
		}
		if windows.GetDriveType(p) == windows.DRIVE_REMOVABLE {
			roots = append(roots, volume)
		}
	}
	return roots, nil
}

// noMediaError reports whether err says the drive has no usable disk in it: an
// empty card reader or a stick that was pulled out.
func noMediaError(err error) bool {
	for _, code := range []windows.Errno{
		windows.ERROR_NOT_READY,
		windows.ERROR_NO_MEDIA_IN_DRIVE,
		windows.ERROR_DEVICE_NOT_CONNECTED,
		windows.ERROR_UNRECOGNIZED_MEDIA,
		windows.ERROR_UNRECOGNIZED_VOLUME,
	} {
		if errors.Is(err, code) {
			return true
		}
	}
	return false
}
