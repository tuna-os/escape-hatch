package main

import (
	"encoding/json"
	"fmt"
	"slices"
	"strings"
)

// engineProcess is one running process as Windows reports it. Path and
// CommandLine are empty when Windows does not show them.
type engineProcess struct {
	PID         uint32 `json:"pid"`
	Path        string `json:"path"`
	CommandLine string `json:"commandLine"`
}

// parseEngineProcesses reads one JSON object for each line.
func parseEngineProcesses(output string) ([]engineProcess, error) {
	var procs []engineProcess
	for line := range strings.Lines(output) {
		if line = strings.TrimSpace(line); line == "" {
			continue
		}
		var p engineProcess
		if err := json.Unmarshal([]byte(line), &p); err != nil {
			return nil, fmt.Errorf("decoding the process list: %w", err)
		}
		procs = append(procs, p)
	}
	return procs, nil
}

// leftoverRecoveryProcesses selects the recovery tasks of this install: the
// full path is a staged engine and the arguments are exactly those of a
// recovery task. The app, an uninstaller and an engine with other arguments
// are never selected, and neither is this process.
func leftoverRecoveryProcesses(procs []engineProcess, stagedPaths []string, self uint32) []engineProcess {
	var left []engineProcess
	for _, p := range procs {
		if p.PID == self || !slices.ContainsFunc(stagedPaths, func(staged string) bool { return strings.EqualFold(staged, p.Path) }) {
			continue
		}
		switch commandLineArguments(p.CommandLine) {
		case "recover --startup", "recover --prompt":
			left = append(left, p)
		}
	}
	return left
}

// commandLineArguments returns what follows the program name, with one space
// between the arguments.
func commandLineArguments(commandLine string) string {
	rest := strings.TrimSpace(commandLine)
	if quoted, ok := strings.CutPrefix(rest, `"`); ok {
		_, rest, _ = strings.Cut(quoted, `"`)
	} else if end := strings.IndexAny(rest, " \t"); end >= 0 {
		rest = rest[end:]
	} else {
		rest = ""
	}
	return strings.Join(strings.Fields(rest), " ")
}
