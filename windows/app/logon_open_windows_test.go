//go:build windows

package main

import (
	"os"
	"testing"
)

// A headless engine is not in a native package, so the install records no
// app and the logon task never opens one.
func TestAHeadlessEngineRecordsNoApp(t *testing.T) {
	exe, err := os.Executable()
	if err != nil {
		t.Fatal(err)
	}
	if path, hash := nativeShellRecord(exe); path != "" || hash != "" {
		t.Fatalf("a test binary recorded the app %q (%q)", path, hash)
	}
}
