package main

import (
	"fmt"
	"path/filepath"
	"regexp"
	"time"
)

// Standard-account install. Many family PCs have a standard account
// for the person who uses the PC and an administrator account for whoever
// set it up. The person starts the app in their own standard account. When
// the app needs administrator rights, Windows asks for the password of an
// administrator: that is the UAC credential prompt, and the engine then runs
// elevated as that administrator, not as the person.
//
// The rules:
//   - The engine serves another account's shell only when that shell runs
//     in a standard account (no Administrators group in its token, in any
//     form). An administrator always elevates as themselves.
//   - The person whose files move is the shell's account. The engine reads
//     that account through the shell's own token (pipe impersonation), never
//     through its own profile, HKCU or environment, which are the
//     administrator's.
//   - Collectors that can read only the engine's own account are skipped,
//     never pointed at the administrator's data.
//   - After the install, Windows starts with the person's standard account.
//     The startup task (SYSTEM) writes a small status file that the person's
//     account may read and nothing else may change. It holds no secret and
//     grants nothing: it says whether Continue is offered, whether it leads
//     to the blue key screen, and which app to open. Continue itself needs
//     administrator rights again.

// personSIDPattern accepts the SIDs of real accounts: local and domain
// accounts (S-1-5-21-...) and Microsoft Entra accounts (S-1-12-1-...).
// Well-known groups such as Everyone, Users or Authenticated Users never
// match, so the status file can never be opened to everyone.
var personSIDPattern = regexp.MustCompile(`^S-1-(5-21|12-1)(-[0-9]{1,10}){4,5}$`)

func validPersonSID(sid string) bool { return personSIDPattern.MatchString(sid) }

// logonStatusSDDL is the security descriptor of the logon status file:
// owned by Administrators, protected from inheritance, full control for
// SYSTEM and Administrators, and read (FILE_GENERIC_READ) for the one
// account that did the install. That account can read the file and its
// security descriptor and can change neither.
func logonStatusSDDL(personSID string) (string, error) {
	if !validPersonSID(personSID) {
		return "", fmt.Errorf("logon status refused: %q is not an account SID", personSID)
	}
	return "O:BAG:BAD:P(A;;FA;;;SY)(A;;FA;;;BA)(A;;FR;;;" + personSID + ")", nil
}

// logonStatusName is the file beside armed.json that the person's account
// reads at logon.
const logonStatusName = "logon-status.json"

func logonStatusPath() string {
	return filepath.Join(wootcDir(), "install", logonStatusName)
}

// LogonStatus is what a standard account may read after an install. It holds
// no secret and nothing that grants control: the verdict word, whether
// Continue is offered, whether the key request still waits for the blue
// screen, when it was written and which installed app to open.
// The app reads it at logon (LogonContinue.cs); no engine code does.
type LogonStatus struct {
	SchemaVersion int    `json:"schemaVersion"`
	Verdict       string `json:"verdict"`
	CanContinue   bool   `json:"canContinue"`
	// KeyRequestPending makes the app warn about the blue screen before
	// Continue, in its own words: the file carries no display text.
	KeyRequestPending bool   `json:"keyRequestPending,omitempty"`
	WrittenAt         string `json:"writtenAt"`
	ShellPath         string `json:"shellPath,omitempty"`
	ShellHash         string `json:"shellHash,omitempty"`
}

// logonStatusFor builds the status the startup task writes for the person.
// It returns false when the install has no person to tell: an install by an
// administrator for their own account reads armed.json directly.
func logonStatusFor(armed ArmedState, verdict RecoveryVerdict, now time.Time) (LogonStatus, bool) {
	if armed.PersonSID == "" {
		return LogonStatus{}, false
	}
	return LogonStatus{
		SchemaVersion:     1,
		Verdict:           verdict.Verdict,
		CanContinue:       verdict.CanContinue,
		KeyRequestPending: verdict.keyRequestPending,
		WrittenAt:         now.UTC().Format(time.RFC3339Nano),
		ShellPath:         armed.ShellPath,
		ShellHash:         armed.ShellHash,
	}, true
}

// perUserCollection says which install steps that read one account's own
// settings run. When the engine acts for another person, the collectors that
// can read only the engine's own account (its environment, HKCU, APPDATA)
// are skipped: they would read the administrator's data, not the person's.
type perUserCollection struct {
	Look, CloudDrives, Sessions bool
}

func perUserCollectionFor(engineIsPerson bool) perUserCollection {
	return perUserCollection{Look: engineIsPerson, CloudDrives: engineIsPerson, Sessions: engineIsPerson}
}
