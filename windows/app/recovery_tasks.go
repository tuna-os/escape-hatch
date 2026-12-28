package main

import "strings"

// recoveryTaskIdentity is the Task Scheduler metadata that makes a recovery
// task ours. Names alone are not sufficient: replacing a same-name task would
// either hijack another product's task or leave recovery pointed at the wrong
// executable.
type recoveryTaskIdentity struct {
	Name       string `json:"name"`
	Executable string `json:"executable"`
	Arguments  string `json:"arguments"`
	Principal  string `json:"principal"`
	// PrincipalSID is the account or group the principal resolves to. Task
	// Scheduler stores a group as its SID and reports it by a local name that
	// need not be the BUILTIN\Users form wootc registered (it is localized on
	// non-English Windows), so the name alone cannot prove ownership.
	PrincipalSID string `json:"principalSid"`
	RunLevel     string `json:"runLevel"`
	Trigger      string `json:"trigger"`
	ActionCount  int    `json:"actionCount"`
	TriggerCount int    `json:"triggerCount"`
}

func recoveryTaskIdentityMatches(actual, expected recoveryTaskIdentity) bool {
	return strings.EqualFold(strings.TrimSpace(actual.Name), strings.TrimSpace(expected.Name)) &&
		strings.EqualFold(strings.Trim(strings.TrimSpace(actual.Executable), `"`), strings.Trim(strings.TrimSpace(expected.Executable), `"`)) &&
		strings.TrimSpace(actual.Arguments) == strings.TrimSpace(expected.Arguments) &&
		recoveryTaskPrincipalMatches(actual, expected) &&
		strings.EqualFold(strings.TrimSpace(actual.RunLevel), strings.TrimSpace(expected.RunLevel)) &&
		strings.EqualFold(strings.TrimSpace(actual.Trigger), strings.TrimSpace(expected.Trigger)) &&
		actual.ActionCount == 1 &&
		actual.TriggerCount == 1
}

// recoveryTaskRepair is the reconciliation decision for one recovery task:
// what a launch-time check may do with the task the scheduler holds under
// one of the recovery names.
type recoveryTaskRepair int

const (
	// recoveryTaskRepairNone: the task matches the identity this install
	// registered. Leave it alone.
	recoveryTaskRepairNone recoveryTaskRepair = iota
	// recoveryTaskRepairRegister: no task holds the name. Register it.
	recoveryTaskRepairRegister
	// recoveryTaskRepairReregister: the task is this install's own task
	// except for the executable it points at. Every field that proves
	// ownership matches, but the action names a file that is no longer
	// the staged recovery executable — the shape a changed install
	// location leaves behind. Replace it with the expected task.
	recoveryTaskRepairReregister
	// recoveryTaskRepairRefuse: the task differs in a field that proves
	// ownership. It is not this install's task to touch, however it got
	// the name. Leave it in place and report it.
	recoveryTaskRepairRefuse
	// recoveryTaskRepairRemove: the task is ours, and this install has no
	// use for it. Only the logon-open task can be in this state.
	recoveryTaskRepairRemove
)

// recoveryTaskRepairFor decides what reconciliation may do with the task
// the scheduler reports (nil when no task holds the name) against the
// identity this install expects.
func recoveryTaskRepairFor(actual *recoveryTaskIdentity, expected recoveryTaskIdentity) recoveryTaskRepair {
	if actual == nil {
		return recoveryTaskRepairRegister
	}
	if recoveryTaskIdentityMatches(*actual, expected) {
		return recoveryTaskRepairNone
	}
	if recoveryTaskPathOnlyDrift(*actual, expected) {
		return recoveryTaskRepairReregister
	}
	return recoveryTaskRepairRefuse
}

// recoveryTaskPathOnlyDrift reports whether actual is the expected task in
// every field except the executable it points at. The check substitutes
// the expected executable and asks for the full identity match, so a drift
// in any ownership field (arguments, principal, run level, trigger,
// action or trigger counts) makes the task foreign, not drifted.
func recoveryTaskPathOnlyDrift(actual, expected recoveryTaskIdentity) bool {
	drifted := actual
	drifted.Executable = expected.Executable
	return recoveryTaskIdentityMatches(drifted, expected)
}

// recoveryTaskPrincipalMatches accepts the same principal name, or the same
// SID when the scheduler reported one.
func recoveryTaskPrincipalMatches(actual, expected recoveryTaskIdentity) bool {
	if strings.EqualFold(strings.TrimSpace(actual.Principal), strings.TrimSpace(expected.Principal)) {
		return true
	}
	sid := strings.TrimSpace(actual.PrincipalSID)
	return sid != "" && strings.EqualFold(sid, strings.TrimSpace(expected.PrincipalSID))
}

// recoveryTaskSpecs returns the exact task identities wootc is allowed to
// create, reuse, or remove. A task name by itself is not an ownership proof.
func recoveryTaskSpecs(exePath string) []recoveryTaskIdentity {
	return []recoveryTaskIdentity{
		{
			Name:         "wootc-recovery",
			Executable:   exePath,
			Arguments:    "recover --startup",
			Principal:    "SYSTEM",
			PrincipalSID: "S-1-5-18",
			RunLevel:     "Highest",
			Trigger:      "MSFT_TaskBootTrigger",
			ActionCount:  1,
			TriggerCount: 1,
		},
		{
			Name:         "wootc-recovery-prompt",
			Executable:   exePath,
			Arguments:    "recover --prompt",
			Principal:    `BUILTIN\Users`,
			PrincipalSID: "S-1-5-32-545",
			RunLevel:     "Highest",
			Trigger:      "MSFT_TaskLogonTrigger",
			ActionCount:  1,
			TriggerCount: 1,
		},
	}
}

// The logon-open task (#294). A standard account cannot run the staged engine:
// the state directory is closed to it and the engine asks for administrator
// rights. So an install for another person registers one more task, which
// starts the installed app (asInvoker) as that person, without elevation. The
// app decides by itself whether to show its window (LogonContinue.cs).
const (
	logonOpenTaskName = "wootc-logon-open"
	logonOpenArgument = "--logon-continue"
)

// logonOpenTaskSpec returns the logon-open task that armed asks for. It is
// false for an administrator's own install and for a headless one.
func logonOpenTaskSpec(armed ArmedState) (recoveryTaskIdentity, bool) {
	spec := recoveryTaskIdentity{
		Name:         logonOpenTaskName,
		Executable:   armed.ShellPath,
		Arguments:    logonOpenArgument,
		Principal:    armed.PersonSID,
		PrincipalSID: armed.PersonSID,
		RunLevel:     "Limited",
		Trigger:      "MSFT_TaskLogonTrigger",
		ActionCount:  1,
		TriggerCount: 1,
	}
	// Never expect a task that a removal could not prove to be ours.
	if !ownedLogonOpenTask(spec) {
		return recoveryTaskIdentity{}, false
	}
	return spec, true
}

// registerTaskSet registers the recovery tasks, then the logon-open task
// through openTask. A recovery task guards the boot, so its failure is
// returned. The logon-open task only opens the app, and any account can hold
// its name with a task of its own, so its failure goes to report and never
// stops an install, Try again or Repair boot. The startup task tries it again
// at the next Windows start (ensureRecoveryTasks).
func registerTaskSet(specs []recoveryTaskIdentity, register func(recoveryTaskIdentity) error, openTask func() error, report func(error)) error {
	for _, spec := range specs {
		if err := register(spec); err != nil {
			return err
		}
	}
	if err := openTask(); err != nil {
		report(err)
	}
	return nil
}

// ownedLogonOpenTask proves from the task alone that this product registered
// it. A removal can run when armed.json is gone, and a task of an earlier
// install can name another app folder or another person.
func ownedLogonOpenTask(actual recoveryTaskIdentity) bool {
	exe := strings.Trim(strings.TrimSpace(actual.Executable), `"`)
	return strings.EqualFold(strings.TrimSpace(actual.Name), logonOpenTaskName) &&
		strings.EqualFold(exe[strings.LastIndexAny(exe, `\/`)+1:], logonShellName) &&
		strings.TrimSpace(actual.Arguments) == logonOpenArgument &&
		validPersonSID(strings.TrimSpace(actual.PrincipalSID)) &&
		strings.EqualFold(strings.TrimSpace(actual.RunLevel), "Limited") &&
		strings.EqualFold(strings.TrimSpace(actual.Trigger), "MSFT_TaskLogonTrigger") &&
		actual.ActionCount == 1 &&
		actual.TriggerCount == 1
}

// logonOpenTaskRepairFor decides what registration and reconciliation do with
// the task that holds the logon-open name (nil when none does).
func logonOpenTaskRepairFor(actual *recoveryTaskIdentity, armed ArmedState) recoveryTaskRepair {
	expected, wanted := logonOpenTaskSpec(armed)
	switch {
	case !wanted && actual != nil && ownedLogonOpenTask(*actual):
		return recoveryTaskRepairRemove
	case !wanted:
		return recoveryTaskRepairNone
	case actual == nil:
		return recoveryTaskRepairRegister
	case recoveryTaskIdentityMatches(*actual, expected):
		return recoveryTaskRepairNone
	case ownedLogonOpenTask(*actual):
		return recoveryTaskRepairReregister
	default:
		return recoveryTaskRepairRefuse
	}
}
