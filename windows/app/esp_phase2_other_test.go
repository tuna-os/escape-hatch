//go:build !windows

package main

import (
	"context"
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"testing"
)

// #715: an image whose startup files cannot fit on the ESP is refused by the
// production pipeline before Windows' power, disk, ESP or boot entry change.
// The refusal ends the image step, so no later step may begin.
func TestAnImageTooLargeForTheESPIsRefusedBeforeAnyChange(t *testing.T) {
	t.Setenv("WOOTC_PRELOAD", "0")
	saved := devStateDir
	t.Cleanup(func() { devStateDir = saved })
	devStateDir = t.TempDir()
	if err := os.MkdirAll(bundleDir(), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.Rename(writeOCILayout(t, tarLayer(t, "gzip", dakotaShape(5000))), filepath.Join(bundleDir(), "oci")); err != nil {
		t.Fatal(err)
	}
	raw, err := json.Marshal(BundleInfo{Image: testImage})
	if err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(bundleDir(), "bundle.json"), raw, 0o644); err != nil {
		t.Fatal(err)
	}
	stubESPSpace(t, 40<<20, nil)

	platform := &productionStepsPlatform{}
	var changes, steps []string
	err = (&installEngine{platform: platform}).Run(context.Background(), InstallConfig{ImageRef: testImage}, func(e ProgressEvent) {
		changes = append(changes, e.HostChanges...)
		steps = append(steps, e.Step)
	})
	if len(changes) != 0 {
		t.Errorf("the PC was changed: %v", changes)
	}
	if last := steps[len(steps)-1]; last != StepInstallerDownloadingYourLinuxSystem {
		t.Errorf("the install went on to %q", last)
	}
	var refusal *espTooSmallError
	if !errors.As(err, &refusal) {
		t.Fatalf("not refused for the ESP: %v", err)
	}
	if refusal.Available != 40<<20 || refusal.Need <= refusal.Available {
		t.Errorf("refusal = %+v", refusal)
	}
	if platform.disarmCnt != 0 {
		t.Error("the boot entry was touched")
	}
}
