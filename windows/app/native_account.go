package main

import (
	"fmt"
	"strings"
)

// Which accounts an elevated engine may serve (standard_account.go has the
// whole standard-account rule). This file stands alone so the Windows token
// controls (tests/native_original_user_controls.py) can compile it with the
// peer observation.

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
