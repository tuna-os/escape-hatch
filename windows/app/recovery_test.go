package main

import (
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestEvaluateRecoveryDecisionTable(t *testing.T) {
	armed := ArmedState{
		BcdGuid:          "{12345678-1234-1234-1234-123456789abc}",
		EspPartitionGuid: "{esp-guid-1234}",
		EspFiles:         []string{"EFI/fedora/shimx64.efi", "EFI/wootc/deployer-vmlinuz"},
		StorageDrive:     "C",
		ImageRef:         "ghcr.io/tuna-os/yellowfin:gnome",
		Bootloader:       "grub2",
		Timestamp:        "2026-09-02T12:00:00Z",
		ExeHash:          "abcdef123456",
	}

	tempDir := t.TempDir()
	logDir := filepath.Join(tempDir, "logs")
	_ = os.MkdirAll(logDir, 0o755)
	logFile := filepath.Join(logDir, "deployer-last-journal.log")
	_ = os.WriteFile(logFile, []byte("line 1\nline 2\nline 3\nline 4\nerror: something failed\n"), 0o644)

	writeTestVault(t, tempDir)

	// Row 1: armed.json present, deployer-started absent, state=armed
	v1 := EvaluateRecovery(armed, false, LifecycleState{State: StateArmed}, tempDir)
	if v1.Verdict != VerdictNeverBooted {
		t.Errorf("Row 1: got verdict %q, want %q", v1.Verdict, VerdictNeverBooted)
	}
	if !v1.Untouched {
		t.Errorf("Row 1: expected Untouched to be true")
	}
	if !v1.CanTryAgain || !v1.CanRemove || !v1.CanRepair {
		t.Errorf("Row 1: expected all 3 actions enabled")
	}

	// Row 2: armed.json present, deployer-started present, state=deploying (interrupted)
	v2 := EvaluateRecovery(armed, true, LifecycleState{State: StateDeploying}, tempDir)
	if v2.Verdict != VerdictInterrupted {
		t.Errorf("Row 2: got verdict %q, want %q", v2.Verdict, VerdictInterrupted)
	}
	if !v2.Untouched {
		t.Errorf("Row 2: expected Untouched to be true")
	}
	if !v2.CanTryAgain || !v2.CanRemove || !v2.CanRepair {
		t.Errorf("Row 2: expected all 3 actions enabled")
	}

	// Row 3: armed.json present, deployer-started present, state=failed
	v3 := EvaluateRecovery(armed, true, LifecycleState{State: StateFailed, Phase: "fisherman", Error: "disk write error"}, tempDir)
	if v3.Verdict != VerdictFailed {
		t.Errorf("Row 3: got verdict %q, want %q", v3.Verdict, VerdictFailed)
	}
	if v3.Phase != "fisherman" {
		t.Errorf("Row 3: got phase %q, want 'fisherman'", v3.Phase)
	}
	if len(v3.LogTail) == 0 {
		t.Errorf("Row 3: expected non-empty LogTail")
	}
	if !v3.Untouched {
		t.Errorf("Row 3: expected Untouched to be true")
	}
	if !v3.CanTryAgain || !v3.CanRemove || !v3.CanRepair {
		t.Errorf("Row 3: expected all 3 actions enabled")
	}

	// Row 4: armed.json present, deployer-started present, state=deployed
	v4 := EvaluateRecovery(armed, true, LifecycleState{State: StateDeployed}, tempDir)
	if v4.Verdict != VerdictDeployed {
		t.Errorf("Row 4: got verdict %q, want %q", v4.Verdict, VerdictDeployed)
	}
	if !v4.Untouched {
		t.Errorf("Row 4: expected Untouched to be true")
	}

	// Row 5: armed.json present, deployer-started present, state=healthy
	v5 := EvaluateRecovery(armed, true, LifecycleState{State: StateHealthy}, tempDir)
	if v5.Verdict != VerdictHealthy {
		t.Errorf("Row 5: got verdict %q, want %q", v5.Verdict, VerdictHealthy)
	}
}

func writeTestVault(t *testing.T, root string) {
	t.Helper()
	path := vaultPathIn(root)
	if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(path, []byte(`{"username":"ann","password_hash":"$6$s$h"}`), 0o600); err != nil {
		t.Fatal(err)
	}
}

// blockVaultScrub puts something at the vault path that scrubFile cannot
// remove, for any account on any system: a directory that is not empty.
func blockVaultScrub(t *testing.T, root string) {
	t.Helper()
	if err := os.MkdirAll(filepath.Join(vaultPathIn(root), "held"), 0o755); err != nil {
		t.Fatal(err)
	}
}

// #612: Windows cannot make vault.json again, so an attempt whose vault is
// gone must send the person to a new install, not to a deployer that has no
// account to create.
func TestRecoveryWithoutVaultRefusesRetry(t *testing.T) {
	for _, c := range []struct {
		name    string
		started bool
		ls      LifecycleState
	}{
		{"never booted", false, LifecycleState{State: StateArmed}},
		{"interrupted", true, LifecycleState{State: StateDeploying}},
		{"failed", true, LifecycleState{State: StateFailed, Phase: "fisherman"}},
		{"unrecognized", true, LifecycleState{State: "other"}},
	} {
		t.Run(c.name, func(t *testing.T) {
			root := t.TempDir()
			gone := EvaluateRecovery(ArmedState{}, c.started, c.ls, root)
			if gone.CanTryAgain || gone.CanRepair || !gone.CanRemove {
				t.Errorf("without a vault: tryAgain=%t repair=%t remove=%t", gone.CanTryAgain, gone.CanRepair, gone.CanRemove)
			}
			if err := retryCredentialsAvailable(root, c.ls); err == nil {
				t.Error("a retry without a vault was allowed")
			}
			writeTestVault(t, root)
			kept := EvaluateRecovery(ArmedState{}, c.started, c.ls, root)
			if !kept.CanTryAgain || !kept.CanRepair {
				t.Errorf("with a vault: tryAgain=%t repair=%t", kept.CanTryAgain, kept.CanRepair)
			}
			if kept.Message == gone.Message {
				t.Error("the message does not tell the person that a new install is needed")
			}
			if err := retryCredentialsAvailable(root, c.ls); err != nil {
				t.Errorf("a retry with a vault was refused: %v", err)
			}
		})
	}
	// A deployed system has its account already; its vault is gone by design.
	root := t.TempDir()
	for _, state := range []string{StateDeployed, StateHealthy} {
		if err := retryCredentialsAvailable(root, LifecycleState{State: state}); err != nil {
			t.Errorf("state %q: %v", state, err)
		}
	}
	if v := EvaluateRecovery(ArmedState{}, true, LifecycleState{State: StateDeployed}, root); !v.CanTryAgain || !v.CanContinue {
		t.Error("a deployed install lost its actions because its vault was shredded")
	}
}

// Try again on a finished install must start that system and keep its record.
// A reset to "armed" would erase the only explanation of the absent vault, and
// the next Windows start would tell the person to remove a working Linux.
func TestTryAgainKeepsAFinishedInstall(t *testing.T) {
	for _, state := range []string{StateDeployed, StateHealthy} {
		root := t.TempDir()
		writeStateAt(filepath.Join(root, "state.json"), state, "", "")
		if err := os.MkdirAll(filepath.Join(root, "install"), 0o755); err != nil {
			t.Fatal(err)
		}
		marker := filepath.Join(root, "install", "deployer-started.json")
		if err := os.WriteFile(marker, []byte("{}"), 0o600); err != nil {
			t.Fatal(err)
		}
		if err := recordFirstBootResumeIn(root); err != nil {
			t.Fatal(err)
		}
		started := 0
		err := tryAgainIn(root, func() error { started++; return nil }, func() error {
			t.Errorf("state %q: the deployer was armed again", state)
			return nil
		})
		if err != nil || started != 1 {
			t.Fatalf("state %q: started=%d err=%v", state, started, err)
		}
		ls, ok := readStateFrom(filepath.Join(root, "state.json"))
		if !ok || ls.State != state || !pathExists(marker) || readFirstBootResumesIn(root) != 1 {
			t.Fatalf("state %q: the retry changed the record: %+v", state, ls)
		}
		if state == StateDeployed {
			if v := EvaluateRecovery(ArmedState{}, pathExists(marker), ls, root); v.Verdict != VerdictDeployed || !v.CanContinue || !v.CanTryAgain {
				t.Errorf("the next Windows start does not offer the installed system: %+v", v)
			}
		}
	}
}

func TestTryAgainArmsAnUnfinishedInstallOnlyWithItsVault(t *testing.T) {
	root := t.TempDir()
	statePath := filepath.Join(root, "state.json")
	writeStateAt(statePath, StateFailed, "fisherman", "disk write error")
	armed := 0
	try := func(armErr error) error {
		return tryAgainIn(root, func() error {
			t.Error("an unfinished install was started as a finished one")
			return nil
		}, func() error { armed++; return armErr })
	}
	if err := try(nil); err == nil || armed != 0 {
		t.Fatalf("without a vault: armed=%d err=%v", armed, err)
	}
	writeTestVault(t, root)
	if err := try(os.ErrPermission); err == nil {
		t.Fatal("a boot entry that could not be armed was reported as a retry")
	}
	if ls, _ := readStateFrom(statePath); ls.State != StateFailed {
		t.Fatalf("a refused retry changed the state to %q", ls.State)
	}
	if err := try(nil); err != nil || armed != 2 {
		t.Fatalf("with a vault: armed=%d err=%v", armed, err)
	}
}

func TestResetForRetryForgetsTheLastAttempt(t *testing.T) {
	root := t.TempDir()
	writeTestVault(t, root)
	writeStateAt(filepath.Join(root, "state.json"), StateFailed, "fisherman", "disk write error")
	marker := filepath.Join(root, "install", "deployer-started.json")
	verdict := filepath.Join(root, "install", "recovery-verdict.json")
	for _, path := range []string{marker, verdict} {
		if err := os.WriteFile(path, []byte("{}"), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	if err := recordFirstBootResumeIn(root); err != nil {
		t.Fatal(err)
	}
	resetForRetryIn(root)
	ls, _ := readStateFrom(filepath.Join(root, "state.json"))
	if ls.State != StateArmed || pathExists(marker) || pathExists(verdict) || readFirstBootResumesIn(root) != 0 {
		t.Fatalf("state=%q started=%t verdict=%t resumes=%d", ls.State, pathExists(marker), pathExists(verdict), readFirstBootResumesIn(root))
	}
	if vaultMissingIn(root) {
		t.Fatal("the reset removed the vault the retry needs")
	}
}

// The attempt classifier (recover --classify) offers the same actions as the
// verdict, so it must refuse them for the same reason.
func TestClassifierRefusesRetryWithoutVault(t *testing.T) {
	root := t.TempDir()
	install := filepath.Join(root, "install")
	if err := os.MkdirAll(install, 0o755); err != nil {
		t.Fatal(err)
	}
	for _, name := range []string{"armed.json", "deployer-started.json"} {
		if err := os.WriteFile(filepath.Join(install, name), []byte("{}"), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	for _, state := range []string{StateDeploying, StateFailed} {
		_ = os.Remove(vaultPathIn(root))
		writeStateAt(filepath.Join(root, "state.json"), state, "fisherman", "")
		gone := classifyInstall(observeInstallAt(root, nil))
		if gone.Actions.RetryDeploy || gone.Actions.RepairBoot || !gone.Actions.Remove || gone.Recommended != "remove" {
			t.Errorf("state %q without a vault: %+v recommended=%q", state, gone.Actions, gone.Recommended)
		}
		writeTestVault(t, root)
		kept := classifyInstall(observeInstallAt(root, nil))
		if !kept.Actions.RetryDeploy || !kept.Actions.RepairBoot {
			t.Errorf("state %q with a vault: %+v", state, kept.Actions)
		}
		if kept.Message == gone.Message {
			t.Errorf("state %q: the message does not say that a new install is needed", state)
		}
	}
}

func TestBootRepairRefusesWithoutVault(t *testing.T) {
	obs := armedObservation(firmwareDump([]string{"{bootmgr}"}, nil, wootcApp))
	if r := planBootRepair(obs); !r.CanRepairBoot {
		t.Fatalf("repair refused with a vault: %v", r.Refusals)
	}
	obs.VaultMissing = true
	r := planBootRepair(obs)
	if r.CanRepairBoot || len(r.Refusals) == 0 {
		t.Fatalf("repair=%t refusals=%v without a vault", r.CanRepairBoot, r.Refusals)
	}
}

// Whatever step of the healthy cleanup fails, armed.json stays, because the
// next start does nothing without it, and the tasks outlive a failed scrub.
func TestRetireHealthyInstallKeepsItsRecordUntilTheCleanupIsDone(t *testing.T) {
	root := t.TempDir()
	blockVaultScrub(t, root)
	install := filepath.Join(root, "install")
	records := []string{"armed.json", "recovery-verdict.json", "logon-open.json"}
	for _, name := range records {
		if err := os.WriteFile(filepath.Join(install, name), []byte("{}"), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	if err := recordFirstBootResumeIn(root); err != nil {
		t.Fatal(err)
	}
	unregistered := 0
	retire := func(taskErr error) error {
		return retireHealthyInstallIn(root, func() error { unregistered++; return taskErr })
	}
	kept := func(step string) {
		t.Helper()
		for _, name := range records {
			if !pathExists(filepath.Join(install, name)) {
				t.Errorf("%s: %s was removed", step, name)
			}
		}
	}
	if err := retire(nil); err == nil || unregistered != 0 {
		t.Fatalf("failed scrub: err=%v, tasks removed %d times", err, unregistered)
	}
	kept("failed scrub")

	if err := os.RemoveAll(vaultPathIn(root)); err != nil {
		t.Fatal(err)
	}
	writeTestVault(t, root)
	if err := retire(os.ErrPermission); err == nil || !vaultMissingIn(root) {
		t.Fatalf("failed task removal: err=%v, vault gone=%t", err, vaultMissingIn(root))
	}
	kept("failed task removal")

	// The vault is gone already, as after a normal deploy.
	if err := retire(nil); err != nil {
		t.Fatal(err)
	}
	for _, name := range records {
		if pathExists(filepath.Join(install, name)) {
			t.Errorf("%s is left after the cleanup", name)
		}
	}
	if readFirstBootResumesIn(root) != 0 {
		t.Error("the first-boot count is left after the cleanup")
	}
}

// #683: a recovery key that is still staged after a healthy boot may be the
// only copy Linux has, and no record tells Windows otherwise. It must stay.
func TestRetireHealthyInstallKeepsTheBitLockerKey(t *testing.T) {
	root := t.TempDir()
	writeTestVault(t, root)
	writeStateAt(filepath.Join(root, "state.json"), StateHealthy, "", "")
	key := filepath.Join(root, "install", "bitlocker-key.txt")
	if err := os.WriteFile(key, []byte("key"), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := retireHealthyInstallIn(root, func() error { return nil }); err != nil {
		t.Fatal(err)
	}
	if b, err := os.ReadFile(key); err != nil || string(b) != "key" {
		t.Errorf("the key the bridge may need is gone: %q, %v", b, err)
	}
	if !vaultMissingIn(root) {
		t.Error("the vault is left")
	}
}

func TestFriendlySplashMessageForPhase(t *testing.T) {
	phases := []string{
		"ntfs-mounted",
		"scratch-setup",
		"network-wait",
		"bundle-ingest",
		"registry-preflight",
		"fisherman",
		"verification",
		"reboot",
		"unknown-phase",
	}
	for _, p := range phases {
		title, msg := friendlySplashMessageForPhase(p)
		if title == "" || msg == "" {
			t.Errorf("phase %q returned empty title (%q) or message (%q)", p, title, msg)
		}
	}
}

func TestReadLastLogLines(t *testing.T) {
	tempDir := t.TempDir()
	logDir := filepath.Join(tempDir, "logs")
	_ = os.MkdirAll(logDir, 0o755)
	logFile := filepath.Join(logDir, "deployer-last-journal.log")

	var sb strings.Builder
	for i := 1; i <= 50; i++ {
		sb.WriteString("log entry line\n")
	}
	_ = os.WriteFile(logFile, []byte(sb.String()), 0o644)

	lines := readLastLogLines(tempDir, 30)
	if len(lines) != 30 {
		t.Errorf("readLastLogLines returned %d lines, want 30", len(lines))
	}
}

func TestHashFile(t *testing.T) {
	tempDir := t.TempDir()
	testFile := filepath.Join(tempDir, "sample.bin")
	_ = os.WriteFile(testFile, []byte("hello world wootc recovery"), 0o644)

	h, err := hashFile(testFile)
	if err != nil {
		t.Fatalf("hashFile failed: %v", err)
	}
	if len(h) != 64 {
		t.Errorf("expected 64 hex characters for SHA-256, got %d (%q)", len(h), h)
	}
}

func TestHeadlessRecoverDispatch(t *testing.T) {
	if !isHeadlessInvocation([]string{"wootc.exe", "recover", "--status"}) {
		t.Errorf("isHeadlessInvocation should recognize recover")
	}
	rc := runHeadless([]string{"wootc.exe", "recover", "--status"})
	if rc != 0 {
		t.Errorf("headless recover --status returned code %d, want 0", rc)
	}
}

func TestArmThenReboot(t *testing.T) {
	armErr := fmt.Errorf("arm failed")
	rebootErr := fmt.Errorf("reboot failed")
	cases := map[string]struct {
		noReboot          bool
		armErr, rebootErr error
		wantReboot        bool
		want              error
	}{
		"restarts after arming":  {wantReboot: true},
		"honours no-reboot":      {noReboot: true},
		"failed arm stays":       {armErr: armErr, want: armErr},
		"failed restart is told": {rebootErr: rebootErr, wantReboot: true, want: rebootErr},
	}
	for name, tc := range cases {
		t.Run(name, func(t *testing.T) {
			var calls []string
			err := armThenReboot(tc.noReboot,
				func() error { calls = append(calls, "arm"); return tc.armErr },
				func() error { calls = append(calls, "reboot"); return tc.rebootErr })
			if err != tc.want {
				t.Fatalf("err = %v, want %v", err, tc.want)
			}
			want := "arm"
			if tc.wantReboot {
				want = "arm,reboot"
			}
			if got := strings.Join(calls, ","); got != want {
				t.Fatalf("calls = %s, want %s", got, want)
			}
		})
	}
}

// #716: the deployer could not put its files back on the ESP. Try again would
// boot a menu that names a missing initramfs, so only repair and remove stay.
func TestRetryBlockedByTheDeployer(t *testing.T) {
	root := t.TempDir()
	writeTestVault(t, root)
	for _, name := range []string{"armed.json", "deployer-started.json"} {
		if err := os.WriteFile(filepath.Join(root, "install", name), []byte("{}"), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	state := filepath.Join(root, "state.json")
	// The app creates state.json as a private file, and the deployer keeps its
	// Windows descriptor. A file that os.WriteFile creates has an inherited ACL,
	// which the private writer refuses, so the reset below could not write it.
	writeStateAt(state, StateArmed, "", "")
	if ls, ok := readStateFrom(state); !ok || ls.State != StateArmed {
		t.Fatalf("armed record: ok=%t %+v", ok, ls)
	}
	// As payload/deployer/lifecycle.sh writes it.
	if err := os.WriteFile(state, []byte(`{"state":"failed","phase":"verification","error":"x","retryBlocked": true}`), 0o600); err != nil {
		t.Fatal(err)
	}
	ls, _ := readStateFrom(state)
	if v := EvaluateRecovery(ArmedState{}, true, ls, root); v.CanTryAgain || !v.CanRepair || !v.CanRemove {
		t.Errorf("verdict: tryAgain=%t repair=%t remove=%t", v.CanTryAgain, v.CanRepair, v.CanRemove)
	}
	r := classifyInstall(observeInstallAt(root, nil))
	if r.Actions.RetryDeploy || !r.Actions.RepairBoot || !r.Actions.Remove || r.Recommended != "repair-boot" {
		t.Errorf("classifier: %+v recommended=%q", r.Actions, r.Recommended)
	}
	armed := 0
	arm := func() error { armed++; return nil }
	if err := tryAgainIn(root, arm, arm); err == nil || armed != 0 {
		t.Errorf("a blocked retry was armed: err=%v armed=%d", err, armed)
	}
	// A repair stages the files again and resets the record.
	resetForRetryIn(root)
	if ls, ok := readStateFrom(state); !ok || ls.State != StateArmed || ls.RetryBlocked {
		t.Errorf("record after the reset: ok=%t %+v", ok, ls)
	}
	if err := tryAgainIn(root, arm, arm); err != nil || armed != 1 {
		t.Errorf("after a repair: err=%v armed=%d", err, armed)
	}
}
