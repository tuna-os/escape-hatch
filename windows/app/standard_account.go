package main

import (
	"fmt"
	"path/filepath"
	"regexp"
	"strings"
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
//     grants nothing: it says whether Continue is offered and which app to
//     open. Continue itself needs administrator rights again.

// nativeEngineAccount says whose account an elevated engine serves.
type nativeEngineAccount int

const (
	// nativeEngineSamePerson: the engine is the shell's own account, elevated.
	nativeEngineSamePerson nativeEngineAccount = iota + 1
	// nativeEngineForStandardAccount: an administrator elevated the engine
	// for a shell that runs in a standard account.
	nativeEngineForStandardAccount
)

// nativeAccountFacts are the observed Windows facts about the shell and the
// engine, from their tokens. No RPC field can supply them.
type nativeAccountFacts struct {
	SourceSID, EngineSID      string
	SourceSession, EngineSess uint32
	SourceStandard            bool
	EngineElevated            bool
}

// nativeEngineAccountFor decides whether the engine may serve this shell.
func nativeEngineAccountFor(f nativeAccountFacts) (nativeEngineAccount, error) {
	if !f.EngineElevated || f.SourceSession != f.EngineSess {
		return 0, fmt.Errorf("native engine requires elevation in the source Windows session")
	}
	if f.SourceSID == "" || f.EngineSID == "" {
		return 0, fmt.Errorf("native engine account identity is incomplete")
	}
	if strings.EqualFold(f.SourceSID, f.EngineSID) {
		return nativeEngineSamePerson, nil
	}
	if !f.SourceStandard {
		// An administrator's shell elevates as that administrator. Another
		// administrator's engine would read the wrong person's settings.
		return 0, fmt.Errorf("native engine cannot use an alternative administrator for an administrator's shell")
	}
	if f.SourceSession == 0 {
		return 0, fmt.Errorf("native engine serves another account only in an interactive Windows session")
	}
	return nativeEngineForStandardAccount, nil
}

// tokenGroupFact is one group of a token, as GetTokenGroups returns it.
type tokenGroupFact struct {
	Administrators bool
	Enabled        bool
	DenyOnly       bool
}

// Token elevation types (TOKEN_ELEVATION_TYPE).
const (
	tokenElevationTypeDefault = 1
	tokenElevationTypeFull    = 2
	tokenElevationTypeLimited = 3
)

// standardAccountToken is true for the token of a standard account: an
// unsplit token (TokenElevationTypeDefault) that holds the Administrators
// group in no form. An administrator's filtered token (Limited) holds it as
// deny-only, and an elevated or UAC-off administrator token holds it
// enabled; neither is a standard account.
func standardAccountToken(elevationType uint32, groups []tokenGroupFact) bool {
	if elevationType != tokenElevationTypeDefault {
		return false
	}
	for _, group := range groups {
		if group.Administrators {
			return false
		}
	}
	return true
}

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
// Continue is offered, when it was written and which installed app to open.
type LogonStatus struct {
	SchemaVersion int    `json:"schemaVersion"`
	Verdict       string `json:"verdict"`
	CanContinue   bool   `json:"canContinue"`
	WrittenAt     string `json:"writtenAt"`
	ShellPath     string `json:"shellPath,omitempty"`
	ShellHash     string `json:"shellHash,omitempty"`
}

// logonStatusFor builds the status the startup task writes for the person.
// It returns false when the install has no person to tell: an install by an
// administrator for their own account reads armed.json directly.
func logonStatusFor(armed ArmedState, verdict RecoveryVerdict, now time.Time) (LogonStatus, bool) {
	if armed.PersonSID == "" {
		return LogonStatus{}, false
	}
	return LogonStatus{
		SchemaVersion: 1,
		Verdict:       verdict.Verdict,
		CanContinue:   verdict.CanContinue,
		WrittenAt:     now.UTC().Format(time.RFC3339Nano),
		ShellPath:     armed.ShellPath,
		ShellHash:     armed.ShellHash,
	}, true
}

// logonInputsFromStatus turns the status into the inputs of the logon
// decision (openAppForFirstBoot), so a standard account takes exactly the
// same decision as an administrator's elevated logon task.
func logonInputsFromStatus(status LogonStatus) (ArmedState, RecoveryVerdict, time.Time, error) {
	if status.SchemaVersion != 1 {
		return ArmedState{}, RecoveryVerdict{}, time.Time{}, fmt.Errorf("logon status has unsupported schema %d", status.SchemaVersion)
	}
	written, err := time.Parse(time.RFC3339Nano, status.WrittenAt)
	if err != nil {
		return ArmedState{}, RecoveryVerdict{}, time.Time{}, fmt.Errorf("logon status has an invalid date: %w", err)
	}
	return ArmedState{ShellPath: status.ShellPath, ShellHash: status.ShellHash},
		RecoveryVerdict{Verdict: status.Verdict, CanContinue: status.CanContinue}, written, nil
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
