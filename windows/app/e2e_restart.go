package main

import (
	"encoding/json"
	"errors"
	"os"
	"os/exec"
	"strings"
	"time"
)

// e2eRestartRecordName is where the engine records, in E2E drive mode, what
// `shutdown /r` answered when the person (or the drive directive) chose
// "Restart now". Nightly 49501043926 left Windows running 4.5 minutes after
// the reboot directive and recorded no reason; the harness prints this file
// when Windows does not restart.
const e2eRestartRecordName = "e2e-restart.json"

type e2eRestartRecord struct {
	SchemaVersion int    `json:"schemaVersion"`
	At            string `json:"at"`
	ExitCode      int    `json:"exitCode"`
	Output        string `json:"output"`
	Error         string `json:"error"`
}

// newE2ERestartRecord describes one run of the restart command. exitCode is
// the command's own exit code, 0 on success, and -1 when it did not run.
func newE2ERestartRecord(out string, err error, at time.Time) e2eRestartRecord {
	record := e2eRestartRecord{SchemaVersion: 1, At: at.UTC().Format(time.RFC3339Nano)}
	output := strings.TrimSpace(out)
	if len(output) > 2048 {
		output = output[:2048]
	}
	record.Output = output
	if err != nil {
		record.Error = err.Error()
		record.ExitCode = -1
		var exit *exec.ExitError
		if errors.As(err, &exit) {
			record.ExitCode = exit.ExitCode()
		}
	}
	return record
}

// writeE2ERestartRecord writes the record only in E2E drive mode. It is
// evidence, never a gate: a failed write changes nothing.
func writeE2ERestartRecord(path string, record e2eRestartRecord) {
	if os.Getenv("WOOTC_E2E_DRIVE") != "1" {
		return
	}
	data, err := json.Marshal(record)
	if err != nil {
		return
	}
	_ = os.WriteFile(path, data, 0o644)
}
