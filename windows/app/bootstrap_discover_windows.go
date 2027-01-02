//go:build windows

package main

import "golang.org/x/sys/windows"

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
