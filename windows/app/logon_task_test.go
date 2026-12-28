package main

import (
	"errors"
	"slices"
	"testing"
)

const testShellPath = `C:\Program Files\app\Wootc.Shell.exe`

func personArmed() ArmedState {
	return ArmedState{ShellPath: testShellPath, ShellHash: "ab", PersonSID: testPersonSID}
}

func TestOnlyAnInstallForAnotherPersonExpectsTheLogonOpenTask(t *testing.T) {
	want, ok := logonOpenTaskSpec(personArmed())
	if !ok {
		t.Fatal("a standard account's install expects no logon-open task")
	}
	if want != (recoveryTaskIdentity{
		Name: "wootc-logon-open", Executable: testShellPath, Arguments: "--logon-continue",
		Principal: testPersonSID, PrincipalSID: testPersonSID, RunLevel: "Limited",
		Trigger: "MSFT_TaskLogonTrigger", ActionCount: 1, TriggerCount: 1,
	}) {
		t.Fatalf("unexpected task: %+v", want)
	}
	if !ownedLogonOpenTask(want) {
		t.Fatal("the task this install registers is not one it may remove")
	}
	for name, change := range map[string]func(*ArmedState){
		"administrator's own install": func(a *ArmedState) { a.PersonSID = "" },
		"headless install":            func(a *ArmedState) { a.ShellPath = "" },
		"a group, not an account":     func(a *ArmedState) { a.PersonSID = "S-1-5-32-545" },
		"another program":             func(a *ArmedState) { a.ShellPath = `C:\Windows\System32\cmd.exe` },
	} {
		armed := personArmed()
		change(&armed)
		if spec, ok := logonOpenTaskSpec(armed); ok {
			t.Errorf("%s: expects %+v", name, spec)
		}
	}
}

// An administrator's install keeps exactly its two tasks, unchanged.
func TestTheRecoveryTasksAreTheSameWithAndWithoutAPerson(t *testing.T) {
	const engine = `C:\wootc\install\wootc.exe`
	specs := recoveryTaskSpecs(engine)
	want := []recoveryTaskIdentity{
		{Name: "wootc-recovery", Executable: engine, Arguments: "recover --startup", Principal: "SYSTEM", PrincipalSID: "S-1-5-18",
			RunLevel: "Highest", Trigger: "MSFT_TaskBootTrigger", ActionCount: 1, TriggerCount: 1},
		{Name: "wootc-recovery-prompt", Executable: engine, Arguments: "recover --prompt", Principal: `BUILTIN\Users`, PrincipalSID: "S-1-5-32-545",
			RunLevel: "Highest", Trigger: "MSFT_TaskLogonTrigger", ActionCount: 1, TriggerCount: 1},
	}
	if !slices.Equal(specs, want) {
		t.Fatalf("recovery tasks changed: %+v", specs)
	}
	for _, spec := range specs {
		if ownedLogonOpenTask(spec) {
			t.Errorf("%s passes for the logon-open task", spec.Name)
		}
	}
}

// Fields a foreign task of the same name can differ in. Each one alone must
// stop a repair and a removal.
var foreignLogonOpenTasks = map[string]func(*recoveryTaskIdentity){
	"other arguments":     func(a *recoveryTaskIdentity) { a.Arguments = "--target x" },
	"other program":       func(a *recoveryTaskIdentity) { a.Executable = `C:\Users\Public\evil.exe` },
	"suffix of our name":  func(a *recoveryTaskIdentity) { a.Executable = `C:\Users\Public\NotWootc.Shell.exe` },
	"elevated":            func(a *recoveryTaskIdentity) { a.RunLevel = "Highest" },
	"a group principal":   func(a *recoveryTaskIdentity) { a.Principal, a.PrincipalSID = `BUILTIN\Users`, "S-1-5-32-545" },
	"SYSTEM principal":    func(a *recoveryTaskIdentity) { a.Principal, a.PrincipalSID = "SYSTEM", "S-1-5-18" },
	"unresolved account":  func(a *recoveryTaskIdentity) { a.Principal, a.PrincipalSID = "someone", "" },
	"boot trigger":        func(a *recoveryTaskIdentity) { a.Trigger = "MSFT_TaskBootTrigger" },
	"a second action":     func(a *recoveryTaskIdentity) { a.ActionCount = 2 },
	"a second trigger":    func(a *recoveryTaskIdentity) { a.TriggerCount = 2 },
	"no action":           func(a *recoveryTaskIdentity) { a.ActionCount = 0 },
	"another task's name": func(a *recoveryTaskIdentity) { a.Name = "wootc-recovery" },
}

func TestTheLogonOpenTaskIsReconciledWhileArmed(t *testing.T) {
	registered, _ := logonOpenTaskSpec(personArmed())
	registered.Principal = "person" // the scheduler reports a name
	if got := logonOpenTaskRepairFor(nil, personArmed()); got != recoveryTaskRepairRegister {
		t.Errorf("absent: %v, want register", got)
	}
	if got := logonOpenTaskRepairFor(&registered, personArmed()); got != recoveryTaskRepairNone {
		t.Errorf("exact: %v, want none", got)
	}
	// Ours from an earlier install: another app folder, or another person.
	moved := registered
	moved.Executable = `C:\Program Files\old\Wootc.Shell.exe`
	if got := logonOpenTaskRepairFor(&moved, personArmed()); got != recoveryTaskRepairReregister {
		t.Errorf("moved app: %v, want reregister", got)
	}
	other := registered
	other.PrincipalSID = testAdminSID
	if got := logonOpenTaskRepairFor(&other, personArmed()); got != recoveryTaskRepairReregister {
		t.Errorf("another person: %v, want reregister", got)
	}
	for name, change := range foreignLogonOpenTasks {
		foreign := registered
		change(&foreign)
		if got := logonOpenTaskRepairFor(&foreign, personArmed()); got != recoveryTaskRepairRefuse {
			t.Errorf("%s: %v, want refuse", name, got)
		}
		// An administrator's install has no use for the name: it does not
		// touch a foreign task and does not fail because of it.
		if got := logonOpenTaskRepairFor(&foreign, ArmedState{ShellPath: testShellPath}); got != recoveryTaskRepairNone {
			t.Errorf("%s, administrator's install: %v, want none", name, got)
		}
	}
	if got := logonOpenTaskRepairFor(nil, ArmedState{ShellPath: testShellPath}); got != recoveryTaskRepairNone {
		t.Errorf("administrator's install: %v, want none", got)
	}
	if got := logonOpenTaskRepairFor(&registered, ArmedState{ShellPath: testShellPath}); got != recoveryTaskRepairRemove {
		t.Errorf("left by an earlier person's install: %v, want remove", got)
	}
}

// Removal runs also after armed.json is gone, so the proof is the task itself.
func TestTheLogonOpenTaskIsRemovedWithoutAnArmedRecord(t *testing.T) {
	task, _ := logonOpenTaskSpec(personArmed())
	task.Principal = "person"
	for _, exe := range []string{testShellPath, `"` + testShellPath + `"`, `D:\moved\wootc.shell.EXE`} {
		task.Executable = exe
		if !ownedLogonOpenTask(task) {
			t.Errorf("%s: our own task is not recognised", exe)
		}
	}
	for name, change := range foreignLogonOpenTasks {
		foreign := task
		change(&foreign)
		if ownedLogonOpenTask(foreign) {
			t.Errorf("%s: a foreign task would be removed", name)
		}
	}
}

// Any account can hold the logon-open name with a task of its own. That must
// not stop an install, Try again or Repair boot: all three register the tasks
// through registerTaskSet.
func TestAFailedLogonOpenTaskDoesNotStopTheRecoveryTasks(t *testing.T) {
	specs := recoveryTaskSpecs(`C:\wootc\install\wootc.exe`)
	foreign := errors.New("not this product's task")
	var registered []string
	var reported []error
	register := func(spec recoveryTaskIdentity) error {
		registered = append(registered, spec.Name)
		return nil
	}
	report := func(err error) { reported = append(reported, err) }
	if err := registerTaskSet(specs, register, func() error { return foreign }, report); err != nil {
		t.Fatalf("the logon-open task stopped the registration: %v", err)
	}
	if !slices.Equal(registered, []string{"wootc-recovery", "wootc-recovery-prompt"}) {
		t.Fatalf("registered %v", registered)
	}
	if len(reported) != 1 || !errors.Is(reported[0], foreign) {
		t.Fatalf("reported %v, want the failure once", reported)
	}

	// The recovery tasks guard the boot: a failure of one still stops.
	broken := errors.New("scheduler")
	reported = nil
	opened := false
	err := registerTaskSet(specs, func(recoveryTaskIdentity) error { return broken }, func() error { opened = true; return nil }, report)
	if !errors.Is(err, broken) || opened || len(reported) != 0 {
		t.Fatalf("a failed recovery task: err %v, logon-open tried %t, reported %v", err, opened, reported)
	}
}
