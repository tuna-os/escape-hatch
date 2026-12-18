//go:build !windows

package main

// engineActsForAnotherPerson: only a Windows engine can be elevated for
// another account.
func engineActsForAnotherPerson() bool { return false }

// migratingPersonSID: see standard_account_windows.go.
func migratingPersonSID() string { return "" }
