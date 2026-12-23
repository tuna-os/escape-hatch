package main

import (
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"
)

func testDataPartitionReceipt() StoragePartitionReceipt {
	return StoragePartitionReceipt{
		SchemaVersion:        1,
		PartitionGUID:        "11111111-1111-1111-1111-111111111111",
		DiskGUID:             "22222222-2222-2222-2222-222222222222",
		SourceCPartitionGUID: "33333333-3333-3333-3333-333333333333",
		SourceCDiskGUID:      "22222222-2222-2222-2222-222222222222",
		SizeBytes:            40 << 30,
		CreatedAt:            "2026-12-23T00:00:00Z",
	}
}

func createdDataPartitionOutput(t *testing.T) string {
	t.Helper()
	data, err := json.Marshal(map[string]any{"rolledBack": false, "error": "", "letter": "F", "receipt": testDataPartitionReceipt()})
	if err != nil {
		t.Fatal(err)
	}
	return "WARNING: a warning line\r\n" + string(data) + "\r\n"
}

// A refused shrink changed nothing, so it must not block the next attempt
// (#616): the marker goes, the reason is reported, and a retry succeeds.
func TestDataPartitionRefusalWithoutAChangeCanBeRetried(t *testing.T) {
	path := filepath.Join(t.TempDir(), "creation.json")
	var changes []string
	changed := func(change string) { changes = append(changes, change) }
	_, err := createDataPartitionWith(path, func() (string, error) {
		if _, err := os.Lstat(path + ".pending"); err != nil {
			t.Errorf("storage work started without the pending marker: %v", err)
		}
		return `{"rolledBack":true,"error":"reason from Windows","letter":"","receipt":null}` + "\r\n", nil
	}, changed)
	if err == nil || !strings.Contains(err.Error(), "reason from Windows") {
		t.Fatalf("the refusal does not carry its reason: %v", err)
	}
	if len(changes) != 0 {
		t.Errorf("an attempt that changed nothing reported %v", changes)
	}
	for _, name := range []string{path, path + ".pending"} {
		if _, err := os.Lstat(name); !os.IsNotExist(err) {
			t.Errorf("%s is left after an attempt that changed nothing: %v", filepath.Base(name), err)
		}
	}

	part, err := createDataPartitionWith(path, func() (string, error) { return createdDataPartitionOutput(t), nil }, changed)
	if err != nil {
		t.Fatalf("retry refused: %v", err)
	}
	if !slices.Equal(changes, []string{HostChangeDisk}) {
		t.Errorf("the created partition reported %v", changes)
	}
	if part.Letter != "F" || part.FreeGB != 40 || part.Encrypted {
		t.Errorf("created partition = %+v", part)
	}
	if receipt, err := os.ReadFile(path); err != nil {
		t.Error(err)
	} else if decoded, err := decodeStoragePartitionReceipt(receipt); err != nil || decoded != testDataPartitionReceipt() {
		t.Errorf("saved receipt = %+v, %v", decoded, err)
	}
	if _, err := os.Lstat(path + ".pending"); !os.IsNotExist(err) {
		t.Errorf("the pending marker is left after a finished creation: %v", err)
	}
}

// Anything but a verified "nothing changed" keeps the marker: the disk may
// hold a shrunk C: or a new partition that no receipt names.
func TestDataPartitionUnverifiedFailureKeepsThePendingMarker(t *testing.T) {
	noLetter := strings.Replace(createdDataPartitionOutput(t), `"letter":"F"`, `"letter":""`, 1)
	for name, result := range map[string]struct {
		out string
		err error
	}{
		"failure after the shrink":      {"Mock format failure", errors.New("exit status 1")},
		"rollback claimed by a failure": {`{"rolledBack":true,"error":"x"}`, errors.New("exit status 1")},
		"no output":                     {"", nil},
		"no result":                     {`{}`, nil},
		"not rolled back":               {`{"rolledBack":false,"error":"x","letter":"","receipt":null}`, nil},
		"no drive letter":               {noLetter, nil},
		"no receipt":                    {`{"rolledBack":false,"error":"","letter":"F","receipt":null}`, nil},
	} {
		t.Run(name, func(t *testing.T) {
			path := filepath.Join(t.TempDir(), "creation.json")
			var changes []string
			changed := func(change string) { changes = append(changes, change) }
			if _, err := createDataPartitionWith(path, func() (string, error) { return result.out, result.err }, changed); err == nil {
				t.Fatal("an unverified creation was reported as done")
			}
			if !slices.Equal(changes, []string{HostChangeDisk}) {
				t.Errorf("an unverified creation reported %v, want one disk change", changes)
			}
			if _, err := os.Lstat(path + ".pending"); err != nil {
				t.Fatalf("the pending marker is gone: %v", err)
			}
			changes = nil
			_, err := createDataPartitionWith(path, func() (string, error) {
				t.Error("storage work ran again before the first attempt was inspected")
				return "", nil
			}, changed)
			if err == nil {
				t.Fatal("a second creation was accepted")
			}
			if len(changes) != 0 {
				t.Errorf("the refused second creation reported %v", changes)
			}
		})
	}
}

// Both ways to take space from drive C:, the new drive and the room for
// "Replace Windows", report the change with runDiskScript (#614). Only a
// result that says everything was rolled back is no change.
func TestDiskScriptReportsAChangeUnlessItRolledBack(t *testing.T) {
	failed := errors.New("exit status 1")
	for name, tc := range map[string]struct {
		out     string
		err     error
		changed bool
	}{
		"rolled back":                     {`{"rolledBack":true,"error":"x","receipt":null}`, nil, false},
		"rolled back after a warning":     {"WARNING: a warning line\r\n" + `{"rolledBack":true,"error":"x"}` + "\r\n", nil, false},
		"confirmed success":               {`{"rolledBack":false,"error":"","receipt":{"schemaVersion":1}}`, nil, true},
		"script error":                    {"Mock shrink failure", failed, true},
		"script error after a rollback":   {`{"rolledBack":true,"error":"x"}`, failed, true},
		"unparsable output":               {"not JSON", nil, true},
		"cut output":                      {`{"rolledBack":true,`, nil, true},
		"no output":                       {"", nil, true},
		"result without a rollback field": {`{}`, nil, true},
	} {
		t.Run(name, func(t *testing.T) {
			var changes []string
			out, err := runDiskScript(func() (string, error) { return tc.out, tc.err }, func(change string) { changes = append(changes, change) })
			if out != tc.out || err != tc.err {
				t.Errorf("the script's result became %q, %v", out, err)
			}
			var want []string
			if tc.changed {
				want = []string{HostChangeDisk}
			}
			if !slices.Equal(changes, want) {
				t.Errorf("reported %v, want %v", changes, want)
			}
		})
	}
}

// partition-policy-data-volume.tests.ps1 runs the script with mocked storage
// cmdlets on Windows. This keeps the order visible to the Go suite as well.
func TestDataPartitionPolicyChecksTheMinimumBeforeBitLocker(t *testing.T) {
	data, err := os.ReadFile("partition-policy-data-volume.ps1")
	if err != nil {
		t.Fatal(err)
	}
	last := -1
	for _, step := range []string{"Get-PartitionSupportedSize ", "$supported.SizeMin", "Suspend-BitLocker ", "Resize-Partition ", "New-Partition "} {
		at := strings.Index(string(data), step)
		if at <= last {
			t.Fatalf("%q is at %d, not after the step before it (%d)", step, at, last)
		}
		last = at
	}
}
