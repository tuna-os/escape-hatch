package main

import (
	"context"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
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

const vmLogTailBytes = 4096

// vmLogTail is the end of a guest log for the test output, without the password
// hash. A missing log gives nothing.
func vmLogTail(path, passwordHash string) string {
	data, err := os.ReadFile(path)
	if err != nil {
		return ""
	}
	// Redact before the cut, so that no part of the hash stays at the start.
	text := strings.ReplaceAll(string(data), passwordHash, "[redacted]")
	return text[max(0, len(text)-vmLogTailBytes):]
}

func TestVMLogTail(t *testing.T) {
	path := filepath.Join(t.TempDir(), "serial.log")
	if got := vmLogTail(path, "hash"); got != "" {
		t.Fatalf("tail of an absent log = %q", got)
	}
	content := "first\n" + strings.Repeat("x", vmLogTailBytes) + "\nsecret $6$a$b\nlast\n"
	if err := os.WriteFile(path, []byte(content), 0600); err != nil {
		t.Fatal(err)
	}
	got := vmLogTail(path, "$6$a$b")
	if strings.Contains(got, "first") || !strings.HasSuffix(got, "\nsecret [redacted]\nlast\n") || len(got) > vmLogTailBytes+len("[redacted]") {
		t.Fatalf("tail of %d bytes ends %q", len(got), got[max(0, len(got)-40):])
	}
}

// vmGuestCPU is the CPU that the helper reported in its serial log. The line is
// written before the pull, so the log tail usually does not reach it.
func vmGuestCPU(serialPath string) string {
	data, err := os.ReadFile(serialPath)
	if err != nil {
		return ""
	}
	_, report, found := strings.Cut(string(data), "wootc-builder: cpu=")
	if !found {
		return ""
	}
	report, _, _ = strings.Cut(report, "\n")
	return "cpu=" + strings.TrimSpace(report)
}

func TestVMGuestCPU(t *testing.T) {
	path := filepath.Join(t.TempDir(), "serial.log")
	if got := vmGuestCPU(path); got != "" {
		t.Fatalf("CPU of an absent log = %q", got)
	}
	// The line is far from the end after a long pull, and the console adds CR.
	content := "boot\r\nwootc-builder: cpu=Example CPU x86-64-v3-missing=avx2\r\n" + strings.Repeat("x\r\n", vmLogTailBytes)
	if err := os.WriteFile(path, []byte(content), 0600); err != nil {
		t.Fatal(err)
	}
	if got, want := vmGuestCPU(path), "cpu=Example CPU x86-64-v3-missing=avx2"; got != want {
		t.Fatalf("guest CPU = %q, want %q", got, want)
	}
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
