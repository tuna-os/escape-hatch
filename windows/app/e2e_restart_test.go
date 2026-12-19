package main

import (
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func TestE2ERestartRecord(t *testing.T) {
	at := time.Date(2026, 12, 15, 9, 50, 24, 0, time.UTC)
	ok := newE2ERestartRecord("  \r\n", nil, at)
	if ok.ExitCode != 0 || ok.Error != "" || ok.Output != "" || ok.At != "2026-12-15T09:50:24Z" || ok.SchemaVersion != 1 {
		t.Fatalf("success record: %+v", ok)
	}
	failed := newE2ERestartRecord("A system shutdown is in progress.(1115)", errors.New("not started"), at)
	if failed.ExitCode != -1 || failed.Error != "not started" || !strings.Contains(failed.Output, "1115") {
		t.Fatalf("failure record: %+v", failed)
	}
	if long := newE2ERestartRecord(strings.Repeat("x", 5000), nil, at); len(long.Output) != 2048 {
		t.Fatalf("output not bounded: %d", len(long.Output))
	}

	path := filepath.Join(t.TempDir(), e2eRestartRecordName)
	t.Setenv("WOOTC_E2E_DRIVE", "")
	writeE2ERestartRecord(path, failed)
	if _, err := os.Stat(path); !os.IsNotExist(err) {
		t.Fatal("the record was written outside E2E drive mode")
	}
	t.Setenv("WOOTC_E2E_DRIVE", "1")
	writeE2ERestartRecord(path, failed)
	data, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	var back e2eRestartRecord
	if err := json.Unmarshal(data, &back); err != nil || back != failed {
		t.Fatalf("record round trip: %v %+v", err, back)
	}
}
