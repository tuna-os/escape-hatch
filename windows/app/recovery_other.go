//go:build !windows

package main

import (
	"fmt"
	"os"
	"strings"
)

func runRecoverStartup() error {
	armed, err := readArmedJSON()
	if err != nil {
		if os.IsNotExist(err) {
			return nil
		}
		return err
	}

	if err := ensureRecoveryTasks(); err != nil {
		return fmt.Errorf("reconciling recovery tasks at startup: %w", err)
	}

	_, startedErr := os.Stat(deployerStartedPath())
	startedExists := startedErr == nil

	ls, ok := readVerifiedState()
	if !ok {
		ls = LifecycleState{State: StateArmed}
	}

	verdict := EvaluateRecovery(armed, startedExists, ls, wootcDir())
	if verdict.Verdict == VerdictHealthy {
		_ = os.Remove(armedPath())
		_ = os.Remove(verdictPath())
		_ = os.Remove(logonOpenRecordPath())
		_ = scrubFile(vaultPathIn(wootcDir()))
		clearFirstBootResumes()
		return nil
	}
	return writeRecoveryVerdict(verdict)
}

func runRecoverPrompt() error {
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

func registerRecoveryTasks(exePath string) error {
	return nil
}

func ensureRecoveryTasks() error {
	return nil
}

func unregisterRecoveryTasks() error {
	return nil
}

func tryAgainFromArmed(noReboot bool) error {
	ls, _ := readState()
	if err := retryCredentialsAvailable(wootcDir(), ls); err != nil {
		return err
	}
	writeState(StateArmed, "", "")
	clearFirstBootResumes()
	_ = os.Remove(deployerStartedPath())
	_ = os.Remove(verdictPath())
	return nil
}

// repairBootFromArmed refuses outside Windows: there is no boot
// configuration to observe, so there is nothing that could verify a repair.
func repairBootFromArmed(noReboot bool) error {
	r := planBootRepair(observeBoot())
	return fmt.Errorf("repair refused, nothing was changed: %s", strings.Join(r.Refusals, "; "))
}
