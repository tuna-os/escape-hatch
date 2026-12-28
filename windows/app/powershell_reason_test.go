package main

import (
	"errors"
	"strings"
	"testing"
)

func TestPowerShellFailureCarriesTheReason(t *testing.T) {
	exit := errors.New("exit status 1")
	if err := powerShellFailure("ignored", nil); err != nil {
		t.Fatalf("a successful command failed: %v", err)
	}
	if err := powerShellFailure(" \r\n", exit); err != exit {
		t.Fatalf("a silent failure changed: %v", err)
	}
	err := powerShellFailure("synthetic\r\n  reason\r\n", exit)
	if !errors.Is(err, exit) || !strings.Contains(err.Error(), "synthetic reason") {
		t.Fatalf("the reason or the exit status is missing: %v", err)
	}
	long := powerShellFailure(strings.Repeat("ä", 10*maxPowerShellReason), exit)
	if got := len([]rune(long.Error())); got > maxPowerShellReason+50 || !errors.Is(long, exit) {
		t.Fatalf("unbounded reason: %d runes", got)
	}
}
