//go:build windows

package main

import (
	"fmt"
	"sync"
)

// migratingPerson is the standard account an administrator elevated this
// engine for. foreign stays true for the life of the process once
// set: when the captured account is gone, per-account collection refuses
// instead of reading the engine's own (the administrator's) account.
var migratingPerson struct {
	sync.Mutex
	foreign bool
	user    *nativeOriginalUser
	// held is every captured account a live session holds, oldest first.
	// The assessment and the install session run in one process at once, so
	// one closing must not clear the other's account.
	held []*nativeOriginalUser
}

func setMigratingPerson(user *nativeOriginalUser) {
	migratingPerson.Lock()
	defer migratingPerson.Unlock()
	migratingPerson.foreign = true
	migratingPerson.held = append(migratingPerson.held, user)
	migratingPerson.user = user
}

// releaseMigratingPerson runs before the captured account's token closes. It
// drops only this session's account; another live session keeps its own.
func releaseMigratingPerson(user *nativeOriginalUser) {
	migratingPerson.Lock()
	defer migratingPerson.Unlock()
	kept := migratingPerson.held[:0]
	for _, held := range migratingPerson.held {
		if held != user {
			kept = append(kept, held)
		}
	}
	migratingPerson.held = kept
	migratingPerson.user = nil
	if len(kept) > 0 {
		migratingPerson.user = kept[len(kept)-1]
	}
}

func engineActsForAnotherPerson() bool {
	migratingPerson.Lock()
	defer migratingPerson.Unlock()
	return migratingPerson.foreign
}

// withMigratingPerson runs fn with the captured account while it is held.
// The token cannot close while fn runs.
func withMigratingPerson(fn func(*nativeOriginalUser) error) error {
	migratingPerson.Lock()
	defer migratingPerson.Unlock()
	if migratingPerson.user == nil {
		return fmt.Errorf("the account this install is for is no longer available")
	}
	return fn(migratingPerson.user)
}

func migratingPersonSID() string {
	sid := ""
	_ = withMigratingPerson(func(user *nativeOriginalUser) error { sid = user.sid; return nil })
	return sid
}
