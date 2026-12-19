package main

import (
	"errors"
	"fmt"
	"os"
)

// The BitLocker recovery key and a standard-account install.
//
// An administrator's own install stages the recovery key of a BitLocker C:
// so Linux can open drive C: and reach the person's files there (#61). A
// standard-account install does not. Installing Linux makes the person root
// there, and with the key, root can open all of drive C:. That includes the
// other accounts' files and Windows itself, which an administrator's
// password at the UAC prompt was never meant to hand over. So Linux cannot
// open the Windows drive. The migration then carries over only what the
// install copies for that person.
//
// The decision comes from the engine's own record of whom it serves
// (engineActsForAnotherPerson, set from the authenticated pipe peer's
// token). It never comes from a value the shell or the person sends.

// windowsDriveClosedText is what the confirmation tells the person. The
// engine sends it in the grant, so the shell shows the engine's decision
// and does not make its own.
const windowsDriveClosedText = "Linux won't be able to open the Windows drive, because this was set up from a standard account. " +
	"Your files stay safe on Windows. Linux gets only what this app copies for you during setup."

// windowsDriveKeyFor says whether an install stages the BitLocker recovery
// key for Linux: only when the engine runs as the person themselves.
func windowsDriveKeyFor(engineIsPerson bool) bool { return engineIsPerson }

// windowsDriveClosedFor is the grant's disclosure: an install from a
// standard account on a BitLocker C: leaves drive C: closed to Linux.
func windowsDriveClosedFor(engineIsPerson, bitLockerOn bool) string {
	if bitLockerOn && !windowsDriveKeyFor(engineIsPerson) {
		return windowsDriveClosedText
	}
	return ""
}

// bitLockerKeyStore is how the install reaches the recovery key: read it
// from Windows, write the staged copy, and remove any staged copy.
type bitLockerKeyStore struct {
	capture func(vol string) string
	write   func(key string) error
	discard func() error
}

// stageBitLockerKey is the install step "Saving your BitLocker recovery
// key". With the key allowed, it is best effort, as before: the install
// goes on without a key it cannot read or store. Without it, the key is
// never read, and a copy staged before is removed. If that copy cannot be
// removed, the install stops: Linux would find it.
func stageBitLockerKey(keyAllowed bool, store bitLockerKeyStore) error {
	if !keyAllowed {
		if err := store.discard(); err != nil {
			return fmt.Errorf("a BitLocker recovery key staged earlier could not be removed, so the install stopped: %w", err)
		}
		return nil
	}
	key := store.capture("C:")
	if key == "" {
		return nil
	}
	if err := store.write(key); err != nil {
		fmt.Fprintf(os.Stderr, "[wootc] warning: could not store BitLocker recovery key: %v\n", err)
	}
	return nil
}

// newVolumeRecoveryKey is the key the new-volume install (#34) stages
// before it changes anything. An administrator's install needs the key and
// refuses without it. A standard-account install stages none.
func newVolumeRecoveryKey(keyAllowed bool, capture func(string) string) (string, error) {
	if !keyAllowed {
		return "", nil
	}
	key := capture("C:")
	if key == "" {
		return "", errors.New("the BitLocker recovery key of drive C: could not be read. Make sure drive C: has a recovery key, then try again; nothing was changed")
	}
	return key, nil
}

// errReplaceWindowsNeedsKey refuses "Replace Windows" on a BitLocker C: from
// a standard account. Linux must open drive C: to copy the files before
// Windows is removed, and a standard-account install gives it no key.
var errReplaceWindowsNeedsKey = errors.New("Replacing Windows on a PC with BitLocker drive encryption needs an administrator's own account: " +
	"Linux must open the Windows drive to copy your files first, and an install from a standard account does not let it. " +
	"You can still install Linux beside Windows.")

// replaceWindowsKeyRefusal refuses the plan before anything changes.
func replaceWindowsKeyRefusal(replace, bitLockerOn, engineIsPerson bool) error {
	if replace && bitLockerOn && !windowsDriveKeyFor(engineIsPerson) {
		return errReplaceWindowsNeedsKey
	}
	return nil
}
