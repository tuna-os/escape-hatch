//go:build windows

package main

import (
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strings"

	"golang.org/x/sys/windows"
)

// runRecoverStartup executes the startup recovery task logic as SYSTEM.
// Evaluates the Libertix decision table and writes the atomic verdict.
func runRecoverStartup() error {
	armed, err := readArmedJSON()
	armedMissing := os.IsNotExist(err)
	if err != nil && !armedMissing {
		return fmt.Errorf("reading armed.json: %w", err)
	}
	if !armedMissing && armed.StorageDrive != "" {
		setStorageDrive(armed.StorageDrive)
	}

	// Verify executable hash if recorded (tamper protection). Any inability to
	// measure the executable is a refusal, not permission to run recovery with
	// an untrusted binary.
	if armed.ExeHash != "" {
		curExe, err := os.Executable()
		if err != nil {
			return fmt.Errorf("resolving recovery executable: %w", err)
		}
		h, err := hashFile(curExe)
		if err != nil {
			return fmt.Errorf("hashing recovery executable: %w", err)
		}
		if h != armed.ExeHash {
			return fmt.Errorf("recovery binary hash mismatch (%s != %s): refusing to run recovery", h, armed.ExeHash)
		}
	}

	_, startedErr := os.Stat(deployerStartedPath())
	startedExists := startedErr == nil

	// A healthy claim without matching first-boot evidence is still waiting
	// for its first boot, and must not retire the armed record.
	ls, ok := readVerifiedState()

	// An install that never reached its commit point (the one-shot) is
	// rolled back before anything else looks at the machine (#286).
	if handled, err := recoverBootTxnAtStartup(startedExists, ls); handled || err != nil {
		return err
	}
	if armedMissing {
		return nil // nothing armed
	}

	// Reconcile the recovery tasks with the staged executable before the
	// verdict table runs. A package update or a moved state directory can
	// leave a task pointing at a file that is no longer the staged
	// recovery executable, and nothing else re-checks the tasks after the
	// arm-time registration.
	if err := ensureRecoveryTasks(); err != nil {
		return fmt.Errorf("reconciling recovery tasks at startup: %w", err)
	}

	if !ok {
		ls = LifecycleState{State: StateArmed}
	}

	// A lifecycle word cannot authorize cleanup of the recovery controls.
	// Retain them until the installed boot is cross-checked from Windows.
	if ls.State == StateHealthy {
		if _, err := installedLinuxEvidence(armed.StorageDrive); err != nil {
			ls.State = StateDeployed
		}
	}

	// What the firmware and GRUB say about the key request (#286), for the
	// verdict below and for the E2E harness. Read-only.
	if ls.State == StateDeployed {
		writeMokObservationAtStartup(wootcDir(), imageNeedsMok(armed.ImageRef))
	} else {
		clearMokObservationIn(wootcDir())
	}

	verdict := EvaluateRecovery(armed, startedExists, ls, wootcDir())

	switch verdict.Verdict {
	case VerdictHealthy:
		if err := retireHealthyInstallIn(wootcDir(), unregisterRecoveryTasks); err != nil {
			return err
		}
		_ = removeLogonStatus()
		return nil

	case VerdictDeployed:
		// Phase-2 pending or booted: keep armed and write verdict.
		return writeVerdictAndLogonStatus(armed, verdict)

	case VerdictNeverBooted, VerdictInterrupted, VerdictFailed:
		// Disarm wootc's one-shot so subsequent boots stay in Windows. A
		// one-shot that something else set (a firmware update) stays.
		// D1/D1b rule: keep ESP files intact.
		disarmErr := disarmWootcOneShot(bootChainEnv{
			bcdedit: func(args ...string) (string, error) { return runCmd("bcdedit", args...) },
		}, armed.BcdGuid)
		if disarmErr != nil {
			disarmErr = fmt.Errorf("disarming the one-time boot: %w", disarmErr)
		}
		// The person still needs the verdict when the disarm failed.
		return errors.Join(disarmErr, writeVerdictAndLogonStatus(armed, verdict))

	default:
		return writeVerdictAndLogonStatus(armed, verdict)
	}
}

// writeVerdictAndLogonStatus writes the verdict, then the status a standard
// account reads at logon. The verdict is the record; the status only
// repeats what the person's account may know of it.
func writeVerdictAndLogonStatus(armed ArmedState, verdict RecoveryVerdict) error {
	if err := writeRecoveryVerdict(verdict); err != nil {
		return err
	}
	if err := writeLogonStatus(armed, verdict); err != nil {
		return fmt.Errorf("writing the logon status: %w", err)
	}
	return nil
}

// recoverBootTxnAtStartup applies bootTxnStartupAction to the boot-chain
// journal. handled is true when it rolled back an uncommitted install, which
// leaves nothing armed for the verdict table to judge. A rollback it cannot
// confirm returns an error and keeps the journal and tasks for the next start.
func recoverBootTxnAtStartup(startedExists bool, ls LifecycleState) (bool, error) {
	txn, err := readBootTxn()
	if os.IsNotExist(err) {
		return false, nil
	}
	if err != nil {
		txn = BootTxn{} // unreadable journal: never committed as far as anyone can prove
	}
	switch bootTxnStartupAction(txn, startedExists, ls) {
	case bootTxnMarkCommitted:
		// The firmware took the one-shot before the journal recorded it.
		txn.Phase = txnCommitted
		return false, writeBootTxn(txn)
	case bootTxnRollback:
		if err := rollbackBootChain(); err != nil {
			return true, err
		}
		if err := unregisterRecoveryTasks(); err != nil {
			return true, fmt.Errorf("removing recovery tasks after boot rollback: %w", err)
		}
		_ = os.Remove(filepath.Join(wootcDir(), "install", "bcd-guid.txt"))
		_ = os.Remove(armedPath())
		_ = os.Remove(verdictPath())
		_ = removeLogonStatus()
		writeState(StateFailed, StepInstallerMakingLinuxBootableOnYourMachine,
			"setup stopped before the boot setup was finished; "+productName()+" removed its boot entry and Windows starts normally")
		return true, nil
	}
	return false, nil
}

func powershellLiteral(value string) string {
	return "'" + strings.ReplaceAll(value, "'", "''") + "'"
}

func queryRecoveryTask(name string) (*recoveryTaskIdentity, error) {
	script := fmt.Sprintf(`
$ErrorActionPreference = 'Stop'
$task = Get-ScheduledTask -TaskName %s -TaskPath '\' -ErrorAction SilentlyContinue
if ($null -eq $task) { exit 0 }
$actions = @($task.Actions)
$triggers = @($task.Triggers)
$action = $actions | Select-Object -First 1
$trigger = $triggers | Select-Object -First 1
$principal = "$($task.Principal.UserId)"
if ([string]::IsNullOrWhiteSpace($principal)) {
    $principal = "$($task.Principal.GroupId)"
}
$principalSid = ''
if ($principal -match '^S-1-[0-9-]+$') {
    $principalSid = $principal
} elseif (-not [string]::IsNullOrWhiteSpace($principal)) {
    try {
        $principalSid = (New-Object System.Security.Principal.NTAccount($principal)).Translate([System.Security.Principal.SecurityIdentifier]).Value
    } catch { $principalSid = '' }
}
# The scheduler reports an account by its bare name, which can also be the name
# of the PC. The task's own XML keeps the SID.
if ($task.TaskName -eq %s) {
    try {
        $stored = "$(([xml](Export-ScheduledTask -TaskName $task.TaskName -TaskPath '\')).Task.Principals.Principal.UserId)"
        if ($stored -match '^S-1-[0-9-]+$') { $principalSid = $stored }
    } catch { }
}
[ordered]@{
    name = "$($task.TaskName)"
    executable = "$($action.Execute)"
    arguments = "$($action.Arguments)"
    principal = $principal
    principalSid = $principalSid
    runLevel = "$($task.Principal.RunLevel)"
    trigger = "$($trigger.CimClass.CimClassName)"
    actionCount = $actions.Count
    triggerCount = $triggers.Count
} | ConvertTo-Json -Compress
`, powershellLiteral(name), powershellLiteral(logonOpenTaskName))
	out, err := runPowerShellOutput(script)
	if err != nil {
		return nil, fmt.Errorf("querying scheduled task %q: %w (%s)", name, err, strings.TrimSpace(out))
	}
	if raw := strings.TrimSpace(out); raw != "" {
		var identity recoveryTaskIdentity
		if err := json.Unmarshal([]byte(raw), &identity); err != nil {
			return nil, fmt.Errorf("decoding scheduled task %q: %w", name, err)
		}
		return &identity, nil
	}
	return nil, nil
}

func registerScheduledTask(spec recoveryTaskIdentity) error {
	actual, err := queryRecoveryTask(spec.Name)
	if err != nil {
		return err
	}
	if actual != nil {
		if !recoveryTaskIdentityMatches(*actual, spec) {
			return fmt.Errorf("scheduled task %q exists but is not the expected recovery task; refusing to replace it", spec.Name)
		}
		return nil
	}

	var trigger, principal string
	switch spec.Trigger {
	case "MSFT_TaskBootTrigger":
		trigger = "New-ScheduledTaskTrigger -AtStartup"
	case "MSFT_TaskLogonTrigger":
		trigger = "New-ScheduledTaskTrigger -AtLogOn"
	default:
		return fmt.Errorf("unsupported recovery task trigger %q", spec.Trigger)
	}
	settings := "New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable"
	switch {
	case spec.Name == logonOpenTaskName:
		// The task's process is the app itself: no time limit, and the normal
		// priority of an app instead of a task's lower one.
		trigger += " -User " + powershellLiteral(spec.PrincipalSID)
		principal = fmt.Sprintf("New-ScheduledTaskPrincipal -UserId %s -LogonType Interactive -RunLevel Limited", powershellLiteral(spec.PrincipalSID))
		settings += " -ExecutionTimeLimit ([TimeSpan]::Zero) -Priority 4"
	case strings.EqualFold(spec.Principal, "SYSTEM"):
		principal = fmt.Sprintf("New-ScheduledTaskPrincipal -UserId %s -LogonType ServiceAccount -RunLevel Highest", powershellLiteral(spec.Principal))
	default:
		principal = fmt.Sprintf("New-ScheduledTaskPrincipal -GroupId %s -RunLevel Highest", powershellLiteral(spec.Principal))
	}
	script := fmt.Sprintf(`
$ErrorActionPreference = 'Stop'
$action = New-ScheduledTaskAction -Execute %s -Argument %s
$trigger = %s
$principal = %s
$settings = %s
Register-ScheduledTask -TaskName %s -TaskPath '\' -Action $action -Trigger $trigger -Principal $principal -Settings $settings -ErrorAction Stop | Out-Null
`, powershellLiteral(spec.Executable), powershellLiteral(spec.Arguments), trigger, principal, settings, powershellLiteral(spec.Name))
	out, err := runPowerShellOutput(script)
	if err != nil {
		return fmt.Errorf("registering scheduled task %q: %w (%s)", spec.Name, err, strings.TrimSpace(out))
	}

	actual, err = queryRecoveryTask(spec.Name)
	if err != nil {
		return err
	}
	if actual == nil {
		return fmt.Errorf("scheduled task %q was not observable after registration", spec.Name)
	}
	if !recoveryTaskIdentityMatches(*actual, spec) {
		return fmt.Errorf("scheduled task %q did not match its requested identity after registration (observed principal %q, SID %q, run level %q, trigger %q)",
			spec.Name, actual.Principal, actual.PrincipalSID, actual.RunLevel, actual.Trigger)
	}
	return nil
}

// registerRecoveryTasks registers the wootc-recovery (startup, SYSTEM) and
// wootc-recovery-prompt (logon) scheduled tasks in Windows Task Scheduler.
// Existing tasks are reused only when every security- and execution-relevant
// field matches. In particular, this never force-replaces a same-name task.
// An install for another person also gets the wootc-logon-open task, whose
// failure is only reported (registerTaskSet).
func registerRecoveryTasks(exePath string, armed ArmedState) error {
	if exePath == "" {
		var err error
		exePath, err = os.Executable()
		if err != nil {
			return fmt.Errorf("resolving executable path: %w", err)
		}
	}
	return registerTaskSet(recoveryTaskSpecs(exePath), registerScheduledTask,
		func() error { return reconcileLogonOpenTask(armed) }, reportLogonOpenTask)
}

func reportLogonOpenTask(err error) {
	fmt.Fprintf(os.Stderr, "[wootc] reconciling the logon-open task: %v\n", err)
}

// reconcileLogonOpenTask makes the scheduler hold the logon-open task that
// armed asks for, or none (logonOpenTaskRepairFor).
func reconcileLogonOpenTask(armed ArmedState) error {
	actual, err := queryRecoveryTask(logonOpenTaskName)
	if err != nil {
		return err
	}
	spec, _ := logonOpenTaskSpec(armed)
	switch logonOpenTaskRepairFor(actual, armed) {
	case recoveryTaskRepairNone:
		return nil
	case recoveryTaskRepairRegister:
		return registerScheduledTask(spec)
	case recoveryTaskRepairReregister:
		if err := removeScheduledTask(*actual); err != nil {
			return err
		}
		return registerScheduledTask(spec)
	case recoveryTaskRepairRemove:
		return removeScheduledTask(*actual)
	default:
		return fmt.Errorf("scheduled task %q exists but is not this product's task; leaving it in place", logonOpenTaskName)
	}
}

func removeScheduledTask(spec recoveryTaskIdentity) error {
	script := fmt.Sprintf(`
$ErrorActionPreference = 'Stop'
Unregister-ScheduledTask -TaskName %s -TaskPath '\' -Confirm:$false -ErrorAction Stop
if ($null -ne (Get-ScheduledTask -TaskName %s -TaskPath '\' -ErrorAction SilentlyContinue)) {
    throw 'task still exists after unregister'
}
`, powershellLiteral(spec.Name), powershellLiteral(spec.Name))
	out, err := runPowerShellOutput(script)
	if err == nil {
		return nil
	}
	// A concurrent cleanup can win the race. Confirm absence before reporting
	// the command failure; any remaining task or unreadable observation is an
	// incomplete cleanup.
	actual, queryErr := queryRecoveryTask(spec.Name)
	if queryErr == nil && actual == nil {
		return nil
	}
	if queryErr != nil {
		return fmt.Errorf("unregistering scheduled task %q: %w (%s); recheck: %v", spec.Name, err, strings.TrimSpace(out), queryErr)
	}
	return fmt.Errorf("unregistering scheduled task %q: %w (%s)", spec.Name, err, strings.TrimSpace(out))
}

// unregisterRecoveryTasks removes both recovery scheduled tasks and the
// logon-open task, with or without armed.json. Missing tasks are already
// clean; foreign same-name tasks are reported and preserved.
func unregisterRecoveryTasks() error {
	exePath := filepath.Join(wootcDir(), "install", stagedEngineName)
	var failures []string
	for _, spec := range recoveryTaskSpecs(exePath) {
		actual, err := queryRecoveryTask(spec.Name)
		if err != nil {
			failures = append(failures, err.Error())
			continue
		}
		if actual == nil {
			continue
		}
		if !recoveryTaskIdentityMatches(*actual, spec) {
			failures = append(failures, fmt.Sprintf("scheduled task %q exists but is not owned by this install", spec.Name))
			continue
		}
		if err := removeScheduledTask(spec); err != nil {
			failures = append(failures, err.Error())
		}
	}
	if actual, err := queryRecoveryTask(logonOpenTaskName); err != nil {
		failures = append(failures, err.Error())
	} else if actual != nil && !ownedLogonOpenTask(*actual) {
		// Not a failure: an administrator's install leaves this name free, and
		// any account can create a task with it. That must not block an
		// uninstall, and nothing of ours holds the name.
		fmt.Fprintf(os.Stderr, "[wootc] scheduled task %q is not this product's task; leaving it in place\n", logonOpenTaskName)
	} else if actual != nil {
		if err := removeScheduledTask(*actual); err != nil {
			failures = append(failures, err.Error())
		}
	}
	if len(failures) > 0 {
		return fmt.Errorf("recovery task cleanup incomplete: %s", strings.Join(failures, "; "))
	}
	return nil
}

// ensureRecoveryTasks reconciles the recovery scheduled tasks with the
// staged recovery executable while an install is armed. Arm time is the
// only moment the tasks are written; afterwards a package update (the
// MSIX folder changes with every version), a moved state directory, or a
// deleted task leaves recovery pointing at the wrong file, or at nothing,
// with no repair. This check runs from both recovery entry points
// (startup and logon), so the first boot or logon after such a change
// repairs the tasks before they are needed.
//
// The repair is narrow, and recoveryTaskRepairFor draws its lines: a task
// that matches the expected identity is left alone, a missing task is
// registered, and a task that differs only in the executable it points
// at is replaced, because every other field already proves it is this
// install's task. Any other difference is reported and the task is left
// in place, exactly as registration treats a foreign same-name task.
// Nothing happens when no install is armed, and nothing happens when the
// staged executable is not the one armed.json recorded: which bytes
// recovery trusts is the arm flow's decision, never a repair's.
func ensureRecoveryTasks() error {
	armed, err := readArmedJSON()
	if err != nil {
		if os.IsNotExist(err) {
			return nil // nothing armed: no tasks are this install's to keep
		}
		return fmt.Errorf("reading armed.json: %w", err)
	}
	if armed.StorageDrive != "" {
		setStorageDrive(armed.StorageDrive)
	}
	stagedExe := filepath.Join(wootcDir(), "install", stagedEngineName)
	if _, err := os.Stat(stagedExe); err != nil {
		return fmt.Errorf("staged recovery executable is unavailable: %w", err)
	}
	if armed.ExeHash != "" {
		h, err := hashFile(stagedExe)
		if err != nil {
			return fmt.Errorf("hashing the staged recovery executable: %w", err)
		}
		if h != armed.ExeHash {
			return fmt.Errorf("staged recovery executable hash mismatch: refusing to reconcile recovery tasks")
		}
	}
	var failures []string
	for _, spec := range recoveryTaskSpecs(stagedExe) {
		if err := reconcileRecoveryTask(spec); err != nil {
			failures = append(failures, err.Error())
		}
	}
	// The logon-open task only opens the app. Without it the person opens the
	// app by hand, so it never stops the recovery verdict.
	if err := reconcileLogonOpenTask(armed); err != nil {
		reportLogonOpenTask(err)
	}
	if len(failures) > 0 {
		return fmt.Errorf("recovery task reconciliation incomplete: %s", strings.Join(failures, "; "))
	}
	return nil
}

// reconcileRecoveryTask applies the recoveryTaskRepairFor decision to one
// task. Registration re-queries and verifies the identity it created, so
// a repair reports success only when the scheduler then holds the
// expected task.
func reconcileRecoveryTask(spec recoveryTaskIdentity) error {
	actual, err := queryRecoveryTask(spec.Name)
	if err != nil {
		return err
	}
	switch recoveryTaskRepairFor(actual, spec) {
	case recoveryTaskRepairNone:
		return nil
	case recoveryTaskRepairRegister:
		return registerScheduledTask(spec)
	case recoveryTaskRepairReregister:
		if err := removeScheduledTask(spec); err != nil {
			return err
		}
		return registerScheduledTask(spec)
	default:
		return fmt.Errorf("scheduled task %q exists but is not the expected recovery task; leaving it in place", spec.Name)
	}
}

// runRecoverPrompt displays the recovery prompt on user logon when an actionable
// verdict exists.
func runRecoverPrompt() error {
	// Without elevation there is nothing to do: this account can neither
	// read armed.json nor change a task. A standard account's app opens
	// through the logon-open task instead.
	if !windows.GetCurrentProcessToken().IsElevated() {
		return nil
	}
	// The logon entry point reconciles the tasks as well: it can repair a
	// drifted startup task even when that task can no longer start the
	// engine itself.
	reconcileErr := ensureRecoveryTasks()
	// #276: open the app when this start offers Continue. Every other
	// verdict, and every refusal, leaves the desktop as it is.
	_, openErr := openAppAtLogon()
	if reconcileErr != nil {
		return fmt.Errorf("reconciling recovery tasks at logon: %w", reconcileErr)
	}
	if openErr != nil {
		return fmt.Errorf("opening the app at logon: %w", openErr)
	}
	return nil
}

// tryAgainFromArmed starts a finished install, or arms the deployer again for
// an unfinished one (tryAgainIn).
func tryAgainFromArmed(noReboot bool) error {
	armed, armedErr := readArmedJSON()
	if armedErr == nil && armed.StorageDrive != "" {
		setStorageDrive(armed.StorageDrive)
	}
	return tryAgainIn(wootcDir(),
		func() error { return bootIntoLinux(!noReboot) },
		func() error { return armDeployerAgain(armed, armedErr, noReboot) })
}

// restoreDeployerFiles makes the EFI partition able to start the deployer
// before anything is armed (ensureDeployerStartable). A deployer that lost the
// power while it staged Phase 2 leaves the partition without its own files.
func restoreDeployerFiles(armed ArmedState, armedKnown, verifyRecorded bool) error {
	espPath, err := findESP()
	if err != nil {
		return &deployerRestoreError{fmt.Errorf("the EFI partition was not found: %w", err)}
	}
	defer releaseESPLetter()
	return ensureDeployerStartable(espPath, filepath.Join(wootcDir(), "install"), armed, armedKnown, verifyRecorded)
}

// armDeployerAgain re-arms the recorded BCD entry and prepares for reboot.
func armDeployerAgain(armed ArmedState, armedErr error, noReboot bool) error {
	if armedErr != nil {
		if err := restoreDeployerFiles(ArmedState{}, false, true); err != nil {
			return err
		}
		// Fallback to persisted GUID if armed.json is missing
		return armThenReboot(noReboot, armOneShotFromPersistedGUID, rebootWindows)
	}

	guid := armed.BcdGuid
	if guid == "" {
		b, err := os.ReadFile(filepath.Join(wootcDir(), "install", "bcd-guid.txt"))
		if err == nil {
			guid = strings.TrimSpace(string(b))
		}
	}
	if !strings.HasPrefix(guid, "{") {
		return fmt.Errorf("invalid BCD GUID %q for retry", guid)
	}
	if err := restoreDeployerFiles(armed, true, true); err != nil {
		return err
	}

	// Recovery must be live before the one-shot is armed. A retry that
	// re-arms first can strand Windows if task registration then fails.
	installExe := filepath.Join(wootcDir(), "install", stagedEngineName)
	if _, err := os.Stat(installExe); err != nil {
		return fmt.Errorf("recovery executable is unavailable for retry: %w", err)
	}
	if err := registerRecoveryTasks(installExe, armed); err != nil {
		return fmt.Errorf("refreshing recovery tasks for retry: %w", err)
	}

	if out, err := runCmd("bcdedit", "/set", "{fwbootmgr}", "bootsequence", guid, "/addfirst"); err != nil {
		return fmt.Errorf("re-arming BCD bootsequence: %w (%s)", err, out)
	}

	// Reset lifecycle state and markers
	resetForRetryIn(wootcDir())

	if !noReboot {
		return rebootWindows()
	}
	return nil
}

// repairBootFromArmed re-stages the ESP bootloader files and re-arms BCD.
//
// It inspects first and refuses whenever planBootRepair cannot attribute the
// boot chain to this install (#290), and it reports success only when a fresh
// observation shows the next boot going to the recorded wootc entry with the
// recorded ESP hashes — never because the commands returned no error.
func repairBootFromArmed(noReboot bool) error {
	before, _ := inspectBoot()
	if !before.CanRepairBoot {
		return fmt.Errorf("repair refused, nothing was changed: %s", strings.Join(before.Refusals, "; "))
	}
	armed, err := readArmedJSON()
	if err != nil {
		return fmt.Errorf("reading armed.json for repair: %w", err)
	}

	if armed.StorageDrive != "" {
		setStorageDrive(armed.StorageDrive)
	}
	// Refuse before the first write to the ESP or the BCD (#613).
	cfg, err := repairConfigFromArmed(armed)
	if err != nil {
		return fmt.Errorf("repair refused: %w", err)
	}

	// This install's own half-written files must not stop the repair.
	if err := restoreDeployerFiles(armed, true, false); err != nil {
		return fmt.Errorf("repair refused, nothing was armed: %w", err)
	}
	// Re-run setupESP and configureBCD
	if err := setupESP(cfg, func(string) {}); err != nil {
		return fmt.Errorf("repairing ESP files: %w", err)
	}
	if err := configureBCD(cfg, func(string) {}); err != nil {
		return fmt.Errorf("repairing BCD configuration: %w", err)
	}
	if err := armBootChain(); err != nil {
		return fmt.Errorf("arming the repaired boot chain: %w", err)
	}

	obs := observeBoot()
	after := planBootRepair(obs)
	if err := verifyRepairArmed(after, obs); err != nil {
		// Leave Windows in charge rather than a chain we could not verify.
		// The entry, the files and armed.json stay, so the user can retry.
		if cmds, cerr := restoreWindowsCommands(after); cerr == nil {
			for _, args := range cmds {
				_, _ = runBCDEdit(args...)
			}
		}
		return fmt.Errorf("repair could not be verified, so %s was taken out of the boot order again: %w", productName(), err)
	}

	// Reset lifecycle markers
	resetForRetryIn(wootcDir())

	if !noReboot {
		return rebootWindows()
	}
	return nil
}
