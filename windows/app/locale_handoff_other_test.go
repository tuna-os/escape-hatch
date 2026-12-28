//go:build !windows

package main

import (
	"context"
	"os"
	"path/filepath"
	"testing"
)

// The language and keyboard are recorded on every install, also when the
// person did not ask for the Windows look (#620).
func TestLocaleIsRecordedWithoutTheWindowsLook(t *testing.T) {
	path := filepath.Join(wootcDir(), "install", "locale.json")
	if err := os.RemoveAll(path); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { os.Remove(path) })
	steps := productionInstallSteps(context.Background(), InstallConfig{WindowsLook: false}, func(ProgressEvent) {})
	for _, step := range steps {
		if step.name != StepInstallerCollectingYourLookAndWiFi {
			continue
		}
		if err := step.fn(); err != nil {
			t.Fatal(err)
		}
		if _, err := os.Stat(path); err != nil {
			t.Fatalf("no locale record with WindowsLook off: %v", err)
		}
		return
	}
	t.Fatal("no look and Wi-Fi step")
}
