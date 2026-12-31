package main

import (
	"context"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"testing"
)

// vmPrepareOutcome classifies a helper run. Only output from the guest shows
// that it ran: QEMU creates both log files itself and also exits non-zero for a
// rejected option or an unreadable disk, and a hung QEMU reaches the timeout.
func vmPrepareOutcome(runErr error, ipcPath, serialPath string) string {
	if runErr == nil {
		return "passed"
	}
	for _, path := range []string{ipcPath, serialPath} {
		if info, err := os.Stat(path); err == nil && info.Size() > 0 {
			return "failed"
		}
	}
	return "harness error"
}

func TestVMPrepareOutcome(t *testing.T) {
	exit := fmt.Errorf("VM preparation did not complete: %w", &exec.ExitError{})
	absent := (*string)(nil)
	empty, text := "", "output\n"
	for _, c := range []struct {
		name        string
		err         error
		ipc, serial *string
		want        string
	}{
		{"verified receipt", nil, &text, &text, "passed"},
		{"QEMU rejected an option", exit, absent, absent, "harness error"},
		{"QEMU exited with empty logs", exit, &empty, &empty, "harness error"},
		{"timeout without guest output", context.DeadlineExceeded, &empty, &empty, "harness error"},
		{"QEMU did not start", errors.New("start"), absent, absent, "harness error"},
		{"exit after serial output", exit, &empty, &text, "failed"},
		{"timeout after helper output", context.DeadlineExceeded, &text, &empty, "failed"},
		{"receipt rejected", errors.New("receipt"), &text, absent, "failed"},
	} {
		t.Run(c.name, func(t *testing.T) {
			dir := t.TempDir()
			paths := []string{filepath.Join(dir, "ipc.log"), filepath.Join(dir, "serial.log")}
			for i, content := range []*string{c.ipc, c.serial} {
				if content == nil {
					continue
				}
				if err := os.WriteFile(paths[i], []byte(*content), 0600); err != nil {
					t.Fatal(err)
				}
			}
			if got := vmPrepareOutcome(c.err, paths[0], paths[1]); got != c.want {
				t.Fatalf("outcome = %q, want %q", got, c.want)
			}
		})
	}
}
