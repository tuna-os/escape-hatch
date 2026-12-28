package main

import (
	"encoding/json"
	"fmt"
	"os"
	"strings"
)

// createDataPartitionWith keeps the records of one data-partition creation:
// a durable pending marker before create changes storage, then the receipt of
// what it made. create returns the output of New-WootcDataPartition. Only its
// positive report that no partition changed clears the marker without a
// receipt; after any other failure a new creation is refused.
// changed is called as runDiskScript does.
func createDataPartitionWith(receiptPath string, create func() (string, error), changed func(string)) (DataPartition, error) {
	// Reserve before touching storage. Any interrupted creation remains blocked
	// for explicit inspection; absence of a receipt never authorizes deletion.
	pendingPath := receiptPath + ".pending"
	pending, err := os.OpenFile(pendingPath, os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0600)
	if err != nil {
		return DataPartition{}, fmt.Errorf("partition creation is already pending or its authority cannot be reserved: %w", err)
	}
	if _, err := pending.WriteString("creation-pending\n"); err != nil {
		_ = pending.Close()
		return DataPartition{}, err
	}
	if err := pending.Sync(); err != nil {
		_ = pending.Close()
		return DataPartition{}, err
	}
	if err := pending.Close(); err != nil {
		return DataPartition{}, err
	}
	out, err := runDiskScript(create, changed)
	if err != nil {
		return DataPartition{}, fmt.Errorf("create data partition: %w (output: %s)", err, strings.TrimSpace(out))
	}
	var result struct {
		RolledBack bool                    `json:"rolledBack"`
		Error      string                  `json:"error"`
		Letter     string                  `json:"letter"`
		Receipt    StoragePartitionReceipt `json:"receipt"`
	}
	// The JSON is the last line: a warning line before it must not hide it.
	if err := json.Unmarshal([]byte(lastNonEmptyLine(out)), &result); err != nil {
		return DataPartition{}, fmt.Errorf("created partition ownership was not returned; pending receipt retained: %w", err)
	}
	if result.RolledBack {
		if err := os.Remove(pendingPath); err != nil {
			return DataPartition{}, fmt.Errorf("could not make a new drive for Linux (%s), and the record of the attempt could not be cleared: %w", result.Error, err)
		}
		return DataPartition{}, fmt.Errorf("could not make a new drive for Linux, and no partition was changed: %s", result.Error)
	}
	if len(result.Letter) != 1 || result.Letter[0] < 'A' || result.Letter[0] > 'Z' || result.Letter == "C" {
		return DataPartition{}, fmt.Errorf("created partition lacks a valid dedicated drive letter")
	}
	if err := persistNewStoragePartitionReceipt(receiptPath, result.Receipt); err != nil {
		return DataPartition{}, fmt.Errorf("partition created but ownership persistence failed; partition preserved: %w", err)
	}
	if err := os.Remove(pendingPath); err != nil {
		return DataPartition{}, fmt.Errorf("creation receipt saved but pending marker cleanup failed: %w", err)
	}
	return DataPartition{Letter: result.Letter, Label: "wootc-data", FreeGB: float64(result.Receipt.SizeBytes) / (1024 * 1024 * 1024), Encrypted: false}, nil
}

// runDiskScript runs a script that shrinks drive C: and prints its result as
// JSON on the last line. It reports a disk change unless the script succeeded
// and says that it rolled everything back: after an error, or with a result
// that cannot be read, nobody knows that the disk is unchanged.
func runDiskScript(run func() (string, error), changed func(string)) (string, error) {
	out, err := run()
	var result struct {
		RolledBack bool `json:"rolledBack"`
	}
	if err != nil || json.Unmarshal([]byte(lastNonEmptyLine(out)), &result) != nil || !result.RolledBack {
		changed(HostChangeDisk)
	}
	return out, err
}

func lastNonEmptyLine(out string) string {
	lines := strings.Split(strings.TrimSpace(out), "\n")
	return strings.TrimSpace(lines[len(lines)-1])
}
