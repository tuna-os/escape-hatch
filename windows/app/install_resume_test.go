package main

import (
	"os"
	"path/filepath"
	"testing"
	"time"
)

// #610: Resume runs a new install over an interrupted attempt. The attempt's
// own unfinished root.disk must not block it; any other root.disk must stay.
func TestInstallDiscardsOnlyTheInterruptedAttemptsOwnRootDisk(t *testing.T) {
	for _, tc := range []struct {
		name    string
		setup   func(t *testing.T, dir, disk string)
		removed bool
	}{
		{"cancelled attempt", func(t *testing.T, dir, disk string) {
			rec := newInstallJournalRecorder(filepath.Join(dir, "install", "journal.json"), InstallConfig{}, nil)
			rec.stepStarted(StepInstallerMakingRoomForLinux)
			writeTestFile(t, disk, "")
			rec.end(JournalCancelled, "")
		}, true},
		{"no journal", func(t *testing.T, dir, disk string) { writeTestFile(t, disk, "linux data") }, false},
		{"disk older than the attempt", func(t *testing.T, dir, disk string) {
			rec := newInstallJournalRecorder(filepath.Join(dir, "install", "journal.json"), InstallConfig{}, nil)
			rec.stepStarted(StepInstallerMakingRoomForLinux)
			writeTestFile(t, disk, "linux data")
			old := time.Now().Add(-48 * time.Hour)
			if err := os.Chtimes(disk, old, old); err != nil {
				t.Fatal(err)
			}
			rec.end(JournalCancelled, "")
		}, false},
		{"deployer started", func(t *testing.T, dir, disk string) {
			rec := newInstallJournalRecorder(filepath.Join(dir, "install", "journal.json"), InstallConfig{}, nil)
			rec.stepStarted(StepInstallerMakingRoomForLinux)
			writeTestFile(t, disk, "linux data")
			rec.end(JournalCancelled, "")
			writeTestFile(t, filepath.Join(dir, "install", "deployer-started.json"), "{}")
		}, false},
	} {
		t.Run(tc.name, func(t *testing.T) {
			dir := t.TempDir()
			disk := filepath.Join(dir, "disks", "root.disk")
			tc.setup(t, dir, disk)
			release, err := leaseNewInstall(dir)
			if removed := err == nil; removed != tc.removed {
				t.Fatalf("install admitted = %t (%v), want %t", removed, err, tc.removed)
			}
			if release != nil {
				release()
			}
			if pathExists(disk) == tc.removed {
				t.Fatalf("root.disk present = %t, want %t", pathExists(disk), !tc.removed)
			}
		})
	}
}

// #610: Windows can show the interrupted screen before a recovery verdict is
// written. Try again then follows the engine's own classification.
func TestNativeTryAgainFollowsTheInterruptedClassification(t *testing.T) {
	plan := NativeMaintenancePlan{Action: nativeMaintenanceTryAgain}
	if _, err := admitNativeMaintenance(plan, nativeMaintenanceObservation{RetryDeploy: true}); err != nil {
		t.Fatalf("a classified retry was refused: %v", err)
	}
	if _, err := admitNativeMaintenance(plan, nativeMaintenanceObservation{}); err == nil {
		t.Fatal("try again was admitted without a verdict or a classified attempt")
	}
	// A recorded verdict that refuses wins over the classification.
	if _, err := admitNativeMaintenance(plan, nativeMaintenanceObservation{RetryDeploy: true, Verdict: RecoveryVerdict{Verdict: VerdictFailed}}); err == nil {
		t.Fatal("try again was admitted against the recorded verdict")
	}
}
