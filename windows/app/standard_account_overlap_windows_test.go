//go:build windows

package main

import "testing"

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
