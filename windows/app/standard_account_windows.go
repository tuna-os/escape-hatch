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
}

func setMigratingPerson(user *nativeOriginalUser) {
	migratingPerson.Lock()
	defer migratingPerson.Unlock()
	migratingPerson.foreign = true
	migratingPerson.user = user
}

// releaseMigratingPerson runs before the captured account's token closes.
func releaseMigratingPerson() {
	migratingPerson.Lock()
	defer migratingPerson.Unlock()
	migratingPerson.user = nil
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
