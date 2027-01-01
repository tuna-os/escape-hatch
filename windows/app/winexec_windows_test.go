//go:build windows

package main

import (
	"context"
	"testing"
	"time"
)

// The plan check's device read depends on this: the deadline ends PowerShell.
func TestRunPowerShellContextEndsTheProcess(t *testing.T) {
	ctx, cancel := context.WithTimeout(context.Background(), 2*time.Second)
	defer cancel()
	started := time.Now()
	if _, err := runPowerShellContext(ctx, "Start-Sleep -Seconds 120"); err == nil {
		t.Error("a script past the deadline gave no error")
	}
	if waited := time.Since(started); waited > 60*time.Second {
		t.Errorf("waited %v for a script with a 2 s deadline", waited)
	}
}
