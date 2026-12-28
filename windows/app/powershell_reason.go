package main

import (
	"fmt"
	"strings"
)

// maxPowerShellReason bounds the PowerShell text an error carries into
// state.json, the install journal and the screen.
const maxPowerShellReason = 600

// powerShellReportingScript runs a script so that a terminating error leaves
// only its message on stderr and exit code 1. PowerShell's own error record
// adds the script text and a position line, both useless to a person, and the
// position line is translated, so it cannot be cut off afterwards.
func powerShellReportingScript(script string) string {
	return "try { " + script + " } catch { [Console]::Error.WriteLine($_.Exception.Message); exit 1 }"
}

// powerShellFailure puts what PowerShell printed in front of its exit status:
// "exit status 1" alone hid why an install or a removal stopped (#602).
func powerShellFailure(output string, err error) error {
	if err == nil {
		return nil
	}
	reason := []rune(strings.Join(strings.Fields(output), " "))
	if len(reason) == 0 {
		return err
	}
	if len(reason) > maxPowerShellReason {
		reason = append(reason[:maxPowerShellReason], '…')
	}
	return fmt.Errorf("%s (%w)", string(reason), err)
}
