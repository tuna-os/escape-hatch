package winvol

import (
	"os"
	"strings"
	"testing"

	"golang.org/x/sys/windows"
)

func systemDrive() string {
	d := os.Getenv("SystemDrive")
	if d == "" {
		d = "C:"
	}
	return d + `\`
}

func TestDisksOfPathSystemDrive(t *testing.T) {
	disks, err := DisksOfPath(systemDrive())
	if err != nil {
		t.Skipf("system drive extents unavailable: %v", err)
	}
	if len(disks) == 0 {
		t.Fatal("system drive reports no physical disks")
	}
}

func TestMountPathsOfDiskContainsSystemDrive(t *testing.T) {
	root := systemDrive()
	disks, err := DisksOfPath(root)
	if err != nil || len(disks) == 0 {
		t.Skipf("system drive extents unavailable: %v", err)
	}
	found := false
	for _, d := range disks {
		for _, p := range MountPathsOfDisk(d) {
			if strings.EqualFold(p, root) {
				found = true
			}
		}
	}
	if !found {
		t.Fatalf("no disk of %s lists it among its mount paths", root)
	}
}

// removableDisk returns a disk number holding only removable volumes, or false.
func removableDisk(t *testing.T) (uint32, bool) {
	t.Helper()
	sys, _ := DisksOfPath(systemDrive())
	vols, err := Volumes()
	if err != nil {
		return 0, false
	}
	for _, v := range vols {
		if len(v.MountPaths) == 0 || len(v.Disks) != 1 {
			continue
		}
		p, err := windows.UTF16PtrFromString(v.MountPaths[0])
		if err != nil || windows.GetDriveType(p) != windows.DRIVE_REMOVABLE {
			continue
		}
		isSys := false
		for _, s := range sys {
			isSys = isSys || s == v.Disks[0]
		}
		if !isSys {
			return v.Disks[0], true
		}
	}
	return 0, false
}

func TestLockDiskRemovable(t *testing.T) {
	disk, ok := removableDisk(t)
	if !ok {
		t.Skip("no removable disk present")
	}
	release, err := LockDisk(disk)
	if err != nil {
		t.Skipf("cannot lock disk %d (in use or not elevated): %v", disk, err)
	}
	release()
}
