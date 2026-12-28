//go:build windows

package main

import (
	"os"
	"path/filepath"
	"strings"
	"testing"

	"golang.org/x/sys/windows"
)

// The status file is created with the person's read ACE and keeps it after
// the rename, and no ordinary account can change it.
func TestTheLogonStatusFileKeepsItsDescriptor(t *testing.T) {
	if !windows.GetCurrentProcessToken().IsElevated() {
		t.Skip("creating a file owned by Administrators needs an elevated test")
	}
	dir := t.TempDir()
	path := filepath.Join(dir, logonStatusName)
	sddl, err := logonStatusSDDL(testPersonSID)
	if err != nil {
		t.Fatal(err)
	}
	data, _ := marshalJSON(LogonStatus{SchemaVersion: 1, Verdict: VerdictDeployed, CanContinue: true, WrittenAt: "2026-12-17T09:00:00Z"})
	for range 2 { // the second write replaces the first
		if err := writeFileWithSDDL(path, data, sddl); err != nil {
			t.Fatal(err)
		}
	}
	sd, err := windows.GetNamedSecurityInfo(path, windows.SE_FILE_OBJECT, windows.OWNER_SECURITY_INFORMATION|windows.DACL_SECURITY_INFORMATION)
	if err != nil {
		t.Fatal(err)
	}
	if got := sd.String(); !strings.Contains(got, "D:P") || !strings.Contains(got, testPersonSID) {
		t.Fatalf("descriptor after rename: %s", got)
	}
	if err := validateStateDescriptor(sd, false); err != nil {
		t.Fatalf("the person could change the status: %v", err)
	}
	var status LogonStatus
	if written, err := os.ReadFile(path); err != nil || unmarshalJSON(written, &status) != nil || !status.CanContinue {
		t.Fatalf("read %+v, %v", status, err)
	}
	if _, err := os.Stat(path + ".tmp"); !os.IsNotExist(err) {
		t.Fatalf("temporary file left: %v", err)
	}
}
