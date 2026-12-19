package main

import (
	"errors"
	"strings"
	"testing"
)

const testRecoveryKey = "111111-222222-333333-444444-555555-666666-777777-888888"

// fakeKeyStore records what the install step does with the recovery key.
type fakeKeyStore struct {
	captured, discarded bool
	written             []string
	discardErr          error
}

func (f *fakeKeyStore) store() bitLockerKeyStore {
	return bitLockerKeyStore{
		capture: func(string) string { f.captured = true; return testRecoveryKey },
		write:   func(key string) error { f.written = append(f.written, key); return nil },
		discard: func() error { f.discarded = true; return f.discardErr },
	}
}

func TestAStandardAccountInstallStagesNoRecoveryKey(t *testing.T) {
	var f fakeKeyStore
	// The engine acts for another person: a standard-account install.
	if err := stageBitLockerKey(windowsDriveKeyFor(false), f.store()); err != nil {
		t.Fatal(err)
	}
	if f.captured {
		t.Fatal("a standard-account install read the recovery key from Windows")
	}
	if len(f.written) != 0 {
		t.Fatalf("a standard-account install staged the recovery key: %d writes", len(f.written))
	}
	if !f.discarded {
		t.Fatal("a key staged by an earlier install was left for Linux")
	}
}

func TestAnAdministratorsInstallStagesTheRecoveryKeyAsBefore(t *testing.T) {
	var f fakeKeyStore
	if err := stageBitLockerKey(windowsDriveKeyFor(true), f.store()); err != nil {
		t.Fatal(err)
	}
	if !f.captured || len(f.written) != 1 || f.written[0] != testRecoveryKey {
		t.Fatalf("an administrator's install did not stage the key: captured=%v writes=%d", f.captured, len(f.written))
	}
	if f.discarded {
		t.Fatal("an administrator's install removed its own key")
	}
}

func TestAStandardAccountInstallStopsWhenAnOldKeyStays(t *testing.T) {
	f := fakeKeyStore{discardErr: errors.New("access denied")}
	err := stageBitLockerKey(windowsDriveKeyFor(false), f.store())
	if err == nil {
		t.Fatal("the install went on with an earlier recovery key still staged")
	}
	if strings.Contains(err.Error(), testRecoveryKey) {
		t.Fatal("the error carries key material")
	}
}

func TestTheNewVolumeInstallReadsNoKeyForAStandardAccount(t *testing.T) {
	read := false
	capture := func(string) string { read = true; return testRecoveryKey }
	key, err := newVolumeRecoveryKey(windowsDriveKeyFor(false), capture)
	if err != nil || key != "" || read {
		t.Fatalf("standard account: key=%q err=%v read=%v", key, err, read)
	}
	key, err = newVolumeRecoveryKey(windowsDriveKeyFor(true), capture)
	if err != nil || key != testRecoveryKey {
		t.Fatalf("administrator: key present=%v err=%v", key != "", err)
	}
	// An administrator's install still refuses without a key.
	if _, err := newVolumeRecoveryKey(true, func(string) string { return "" }); err == nil {
		t.Fatal("an administrator's new-volume install went on without the recovery key")
	}
}

func TestTheGrantSaysLinuxCannotOpenTheWindowsDrive(t *testing.T) {
	if windowsDriveClosedFor(false, true) == "" {
		t.Fatal("a standard-account install on a BitLocker C: does not say Linux cannot open drive C:")
	}
	for _, c := range []struct{ person, bitLocker bool }{{true, true}, {true, false}, {false, false}} {
		if got := windowsDriveClosedFor(c.person, c.bitLocker); got != "" {
			t.Fatalf("person=%v bitLocker=%v: unexpected disclosure %q", c.person, c.bitLocker, got)
		}
	}
}

func TestReplaceWindowsOnBitLockerNeedsAnAdministratorsOwnAccount(t *testing.T) {
	if err := replaceWindowsKeyRefusal(true, true, false); err == nil {
		t.Fatal("Replace Windows on a BitLocker C: was accepted from a standard account")
	}
	for _, c := range []struct{ replace, bitLocker, person bool }{
		{true, true, true}, {true, false, false}, {false, true, false},
	} {
		if err := replaceWindowsKeyRefusal(c.replace, c.bitLocker, c.person); err != nil {
			t.Fatalf("%+v refused: %v", c, err)
		}
	}
}
