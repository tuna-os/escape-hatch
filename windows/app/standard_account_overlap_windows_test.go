//go:build windows

package main

import (
	"sync"
	"testing"
)

// Ending the assessment session must not clear the install session's person.
func TestReleaseOneSessionKeepsTheOthersPerson(t *testing.T) {
	assessment := &nativeOriginalUser{sid: "S-1-5-21-1-2-3-1001"}
	install := &nativeOriginalUser{sid: "S-1-5-21-1-2-3-1001"}
	setMigratingPerson(assessment)
	setMigratingPerson(install)
	releaseMigratingPerson(assessment)
	if got := migratingPersonSID(); got != install.sid {
		t.Fatalf("install session lost its person: %q", got)
	}
	releaseMigratingPerson(install)
	if got := migratingPersonSID(); got != "" {
		t.Fatalf("person outlived every session: %q", got)
	}
}

func TestConcurrentSessionsCanSelectStorageDrive(t *testing.T) {
	storageDriveMu.RLock()
	previous := storageDrive
	storageDriveMu.RUnlock()
	t.Cleanup(func() { setStorageDrive(previous) })

	var workers sync.WaitGroup
	for range 4 {
		workers.Add(1)
		go func() {
			defer workers.Done()
			for range 1000 {
				setStorageDrive("D")
				setStorageDrive("E:")
			}
		}()
	}
	for range 4 {
		workers.Add(1)
		go func() {
			defer workers.Done()
			for range 1000 {
				switch wootcDir() {
				case `C:\wootc`, `D:\wootc`, `E:\wootc`:
				default:
					t.Errorf("observed invalid storage directory")
					return
				}
			}
		}()
	}
	workers.Wait()
}
