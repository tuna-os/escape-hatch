//go:build windows

package main

import (
	"errors"
	"fmt"
	"os"
	"time"
)

const (
	// leftoverRecoveryGrace is how long an uninstall lets a recovery task end
	// by itself. The logon task sees within seconds that its record is gone.
	leftoverRecoveryGrace = 10 * time.Second
	// leftoverRecoveryStop is how long a stopped process may take to go.
	leftoverRecoveryStop = 15 * time.Second
)

// endLeftoverRecoveryProcesses ends the recovery tasks that still run one of
// the staged engines (leftoverRecoveryProcesses). They get the grace period to
// end by themselves; then they are stopped. It returns only when none is left,
// or with an error. found is true when there was one.
func endLeftoverRecoveryProcesses(stagedPaths []string, grace time.Duration) (found bool, err error) {
	graceEnd := time.Now().Add(grace)
	stopEnd := graceEnd.Add(leftoverRecoveryStop)
	var stopErr error
	for {
		procs, err := queryEngineProcesses()
		if err != nil {
			return found, err
		}
		left := leftoverRecoveryProcesses(procs, stagedPaths, uint32(os.Getpid()))
		if len(left) == 0 {
			return found, nil
		}
		found = true
		now := time.Now()
		if now.After(stopEnd) && stopErr != nil {
			return found, fmt.Errorf("a recovery process (PID %d) still runs %s: %w", left[0].PID, left[0].Path, stopErr)
		}
		if !now.Before(graceEnd) {
			stopErr = nil
			for _, p := range left {
				stopErr = errors.Join(stopErr, stopEngineProcess(p))
			}
			if stopErr == nil {
				// Confirmed by the next query, or reported after the limit.
				stopErr = errors.New("it did not end after it was stopped")
			}
		}
		time.Sleep(500 * time.Millisecond)
	}
}

// queryEngineProcesses lists the processes with the file name of the staged
// engine. The name only narrows the query; it never selects a process to end.
func queryEngineProcesses() ([]engineProcess, error) {
	out, err := runPowerShellReporting(fmt.Sprintf(`
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
Get-CimInstance -ClassName Win32_Process -Filter %s | ForEach-Object {
    [ordered]@{
        pid = [uint32]$_.ProcessId
        path = "$($_.ExecutablePath)"
        commandLine = "$($_.CommandLine)"
    } | ConvertTo-Json -Compress
}
`, powershellLiteral("Name='"+stagedEngineName+"'")))
	if err != nil {
		return nil, fmt.Errorf("listing the running recovery processes: %w", err)
	}
	return parseEngineProcesses(out)
}

// stopEngineProcess stops p and waits until it is gone. The open handle keeps
// Windows from giving the PID to another process between the check that it is
// still p and the stop.
func stopEngineProcess(p engineProcess) error {
	return runPowerShell(fmt.Sprintf(`
$ErrorActionPreference = 'Stop'
$process = Get-Process -Id %d -ErrorAction SilentlyContinue
if ($null -eq $process) { exit 0 }
$null = $process.Handle
$seen = Get-CimInstance -ClassName Win32_Process -Filter 'ProcessId=%d'
if ($null -eq $seen -or $seen.ExecutablePath -ne %s -or $seen.CommandLine -cne %s) { exit 0 }
$process.Kill()
if (-not $process.WaitForExit(5000)) { throw 'the process did not end' }
`, p.PID, p.PID, powershellLiteral(p.Path), powershellLiteral(p.CommandLine)))
}
