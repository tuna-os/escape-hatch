//go:build !windows

package main

import (
	"os"
	"path/filepath"
	"testing"
)

// The healthy start is the last one that runs the recovery task. A vault it
// cannot scrub must stay on record, so the next Windows start tries again.
func TestStartupRetriesAFailedVaultScrub(t *testing.T) {
	withVolumeSerial(t, thisVolume, nil)
	root := evidenceInstall(t, evidenceFixture(nil))
	previous := devStateDir
	devStateDir = root
	t.Cleanup(func() { devStateDir = previous })
	if err := writeArmedJSON(ArmedState{ImageRef: evidenceImage}); err != nil {
		t.Fatal(err)
	}
	blockVaultScrub(t, root)

	if err := runRecoverStartup(); err == nil {
		t.Error("a failed scrub was reported as a finished cleanup")
	}
	if !pathExists(armedPath()) || vaultMissingIn(root) {
		t.Fatalf("nothing is left to retry the scrub: armed=%t vault=%t", pathExists(armedPath()), !vaultMissingIn(root))
	}

	if err := os.RemoveAll(vaultPathIn(root)); err != nil {
		t.Fatal(err)
	}
	writeTestVault(t, root)
	if err := runRecoverStartup(); err != nil {
		t.Fatalf("the next start did not finish the cleanup: %v", err)
	}
	if pathExists(armedPath()) || !vaultMissingIn(root) {
		t.Fatalf("after the retry: armed=%t vault=%t", pathExists(armedPath()), !vaultMissingIn(root))
	}
	if ls, _ := readStateFrom(filepath.Join(root, "state.json")); ls.State != StateHealthy {
		t.Fatalf("the cleanup changed the state to %q", ls.State)
	}
}
