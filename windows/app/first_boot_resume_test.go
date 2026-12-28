package main

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// #270: after MokManager enrols a key, the firmware starts Windows with
// state.json still "deployed". The verdict must offer Continue, and the
// Manage/Continue action (boot-linux) must be admitted in that state.

func TestDeployedVerdictOffersContinueBeforeTheFirstBoot(t *testing.T) {
	root := t.TempDir()
	v := EvaluateRecovery(ArmedState{BcdGuid: "{synthetic}"}, true, LifecycleState{State: StateDeployed}, root)
	if v.Verdict != VerdictDeployed {
		t.Fatalf("verdict %q, want %q", v.Verdict, VerdictDeployed)
	}
	if !v.CanContinue {
		t.Fatal("a deployed install with no first boot does not offer Continue")
	}
	if v.Title == "" || v.Message == "" {
		t.Fatalf("the Continue verdict has no words for the person: %+v", v)
	}
	// Nothing else may offer Continue.
	for _, ls := range []LifecycleState{{State: StateArmed}, {State: StateDeploying}, {State: StateFailed}, {State: StateHealthy}} {
		if got := EvaluateRecovery(ArmedState{}, true, ls, root); got.CanContinue {
			t.Errorf("state %q offers Continue", ls.State)
		}
	}
}

func TestContinueSaysWhyWhenTheKeyEnrolmentUsedTheOneShot(t *testing.T) {
	mok := firstBootPendingVerdict(true, 0, "", "")
	plain := firstBootPendingVerdict(false, 0, "", "")
	if !mok.CanContinue || !plain.CanContinue {
		t.Fatal("Continue is not offered")
	}
	if mok.Message == plain.Message {
		t.Fatal("the MokManager return reads the same as any other early Windows start")
	}
}

func TestContinueStopsAtTheResumeLimit(t *testing.T) {
	root := t.TempDir()
	for i := 1; i <= maxFirstBootResumes; i++ {
		if err := firstBootResumeAllowed(readFirstBootResumesIn(root)); err != nil {
			t.Fatalf("resume %d refused: %v", i, err)
		}
		if err := recordFirstBootResumeIn(root); err != nil {
			t.Fatal(err)
		}
		if got := readFirstBootResumesIn(root); got != i {
			t.Fatalf("after %d resumes the count is %d", i, got)
		}
	}
	if err := firstBootResumeAllowed(readFirstBootResumesIn(root)); err == nil {
		t.Fatal("a resume past the limit was allowed")
	}
	v := EvaluateRecovery(ArmedState{}, true, LifecycleState{State: StateDeployed}, root)
	if v.CanContinue || v.CanTryAgain {
		t.Fatalf("the verdict still offers a restart past the limit: continue=%t tryAgain=%t", v.CanContinue, v.CanTryAgain)
	}
	if !v.CanRemove {
		t.Fatal("the verdict past the limit does not keep the way out")
	}
}

func TestAnUnreadableResumeCountAllowsNoMoreRestarts(t *testing.T) {
	root := t.TempDir()
	if got := readFirstBootResumesIn(root); got != 0 {
		t.Fatalf("missing record reads %d", got)
	}
	path := firstBootResumePathIn(root)
	if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
		t.Fatal(err)
	}
	for _, raw := range []string{"{", `{"attempts":-1}`, `[]`} {
		if err := os.WriteFile(path, []byte(raw), 0o600); err != nil {
			t.Fatal(err)
		}
		if err := firstBootResumeAllowed(readFirstBootResumesIn(root)); err == nil {
			t.Errorf("record %q allowed one more restart", raw)
		}
	}
}

func TestRestartIntoLinuxIsAdmittedWhileTheFirstBootIsPending(t *testing.T) {
	plan := NativeMaintenancePlan{Action: nativeMaintenanceBootLinux}
	pending := func(m *fakeMaintenanceMachine) { m.info.Deployed, m.info.BootPending = false, true }

	machine := installedMachine()
	pending(machine)
	facts, err := admitNativeMaintenance(plan, machine.host().observe())
	if err != nil {
		t.Fatalf("Restart into refused while the first boot is pending: %v", err)
	}

	// A resume between the grant and the confirmation changes the facts, so
	// the confirmation refuses instead of running on a stale count.
	machine.info.FirstBootResumes = 1
	later, err := admitNativeMaintenance(plan, machine.host().observe())
	if err != nil || later == facts {
		t.Fatalf("the resume count is not part of the admitted facts: %v", err)
	}

	machine.info.FirstBootResumes = maxFirstBootResumes
	if _, err := admitNativeMaintenance(plan, machine.host().observe()); err == nil {
		t.Fatal("Restart into admitted past the resume limit")
	}

	// A verified install has no limit: the count belongs to the first boot.
	machine = installedMachine()
	machine.info.FirstBootResumes = maxFirstBootResumes
	if _, err := admitNativeMaintenance(plan, machine.host().observe()); err != nil {
		t.Fatalf("Restart into refused for a verified install: %v", err)
	}

	// Neither verified nor pending: still nothing to start.
	machine = installedMachine()
	machine.info.Deployed = false
	if _, err := admitNativeMaintenance(plan, machine.host().observe()); err == nil {
		t.Fatal("Restart into admitted with no installed system")
	}
}

func TestNativeMaintenanceRunsTheGrantedRestartWhileTheFirstBootIsPending(t *testing.T) {
	machine := installedMachine()
	machine.info.Deployed, machine.info.BootPending = false, true
	server := maintenanceServer(machine)
	result, failure := maintenanceCall(server, "PrepareNativeMaintenance", `{"action":"boot-linux"}`)
	if failure != nil {
		t.Fatalf("plan refused: %+v", failure)
	}
	grant := result.(NativeMaintenanceGrant)
	if _, failure = maintenanceCall(server, "ConfirmNativeMaintenance", maintenanceConfirmation(grant)); failure != nil {
		t.Fatalf("confirmation refused: %+v", failure)
	}
	if len(machine.ran) != 1 || machine.ran[0].Action != nativeMaintenanceBootLinux {
		t.Fatalf("ran %+v, want one boot-linux", machine.ran)
	}
}

// Run 49908358794 (bazzite:stable): the startup task wrote the Continue
// verdict, and the app's strict startup reader refused it for the unknown
// canContinue key, so the app showed "native recovery observation refused"
// and never offered Continue. Every verdict the engine writes must be one
// the native startup read accepts.
func TestEveryWrittenVerdictPassesTheStrictStartupRead(t *testing.T) {
	root := t.TempDir()
	if err := os.MkdirAll(filepath.Join(root, "install"), 0o700); err != nil {
		t.Fatal(err)
	}
	path := filepath.Join(root, "install", "recovery-verdict.json")
	states := []LifecycleState{{State: StateArmed}, {State: StateDeploying}, {State: StateFailed, Phase: "fisherman"}, {State: StateDeployed}}
	for _, started := range []bool{false, true} {
		for _, ls := range states {
			want := EvaluateRecovery(ArmedState{}, started, ls, root)
			if err := marshalJSONToFile(path, want); err != nil {
				t.Fatal(err)
			}
			got, err := readNativeStartupRecovery(root)
			if err != nil {
				t.Fatalf("state %q started=%t: the startup read refused the engine's own verdict: %v", ls.State, started, err)
			}
			if got.Verdict != want.Verdict || got.CanContinue != want.CanContinue {
				t.Fatalf("state %q: read %+v, wrote %+v", ls.State, got, want)
			}
		}
	}
	raw, _ := os.ReadFile(path)
	if err := os.WriteFile(path, []byte(strings.Replace(string(raw), `"canContinue": true`, `"canContinue": "yes"`, 1)), 0o600); err != nil {
		t.Fatal(err)
	}
	if _, err := readNativeStartupRecovery(root); err == nil {
		t.Fatal("a mistyped canContinue was accepted")
	}
}
