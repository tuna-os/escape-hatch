package main

import (
	"strings"
	"testing"
	"time"
)

const (
	testPersonSID = "S-1-5-21-1004336348-1177238915-682003330-1001"
	testAdminSID  = "S-1-5-21-1004336348-1177238915-682003330-500"
)

func TestTheEngineServesAStandardAccountWithAnAdministratorsPassword(t *testing.T) {
	account, err := nativeEngineAccountFor(nativeAccountFacts{
		SourceSID: testPersonSID, EngineSID: testAdminSID,
		SourceSession: 1, EngineSess: 1, SourceStandard: true, EngineElevated: true,
	})
	if err != nil || account != nativeEngineForStandardAccount {
		t.Fatalf("got %v, %v; want the standard-account engine", account, err)
	}
}

func TestTheEngineServesItsOwnAccountAsBefore(t *testing.T) {
	for _, standard := range []bool{false, true} {
		account, err := nativeEngineAccountFor(nativeAccountFacts{
			SourceSID: testAdminSID, EngineSID: testAdminSID,
			SourceSession: 1, EngineSess: 1, SourceStandard: standard, EngineElevated: true,
		})
		if err != nil || account != nativeEngineSamePerson {
			t.Fatalf("standard=%t: got %v, %v", standard, account, err)
		}
	}
}

func TestTheEngineRefusesEveryOtherAccountPairing(t *testing.T) {
	base := nativeAccountFacts{
		SourceSID: testPersonSID, EngineSID: testAdminSID,
		SourceSession: 1, EngineSess: 1, SourceStandard: true, EngineElevated: true,
	}
	cases := map[string]func(*nativeAccountFacts){
		// An administrator's shell never gets another administrator's engine.
		"administrator shell, other administrator": func(f *nativeAccountFacts) { f.SourceStandard = false },
		"engine not elevated":                      func(f *nativeAccountFacts) { f.EngineElevated = false },
		"another Windows session":                  func(f *nativeAccountFacts) { f.EngineSess = 2 },
		"non-interactive session":                  func(f *nativeAccountFacts) { f.SourceSession, f.EngineSess = 0, 0 },
		"no source account":                        func(f *nativeAccountFacts) { f.SourceSID = "" },
		"no engine account":                        func(f *nativeAccountFacts) { f.EngineSID = "" },
	}
	for name, change := range cases {
		facts := base
		change(&facts)
		if account, err := nativeEngineAccountFor(facts); err == nil {
			t.Errorf("%s: served as %v", name, account)
		}
	}
}

func TestOnlyAnUnsplitTokenWithoutAdministratorsIsAStandardAccount(t *testing.T) {
	users := tokenGroupFact{Enabled: true}
	admins := tokenGroupFact{Administrators: true, Enabled: true}
	denyOnly := tokenGroupFact{Administrators: true, DenyOnly: true}
	cases := []struct {
		name      string
		elevation uint32
		groups    []tokenGroupFact
		want      bool
	}{
		{"standard account", tokenElevationTypeDefault, []tokenGroupFact{users}, true},
		{"administrator, filtered token", tokenElevationTypeLimited, []tokenGroupFact{users, denyOnly}, false},
		{"administrator, elevated", tokenElevationTypeFull, []tokenGroupFact{users, admins}, false},
		{"administrator, UAC off", tokenElevationTypeDefault, []tokenGroupFact{users, admins}, false},
		{"deny-only Administrators in an unsplit token", tokenElevationTypeDefault, []tokenGroupFact{users, denyOnly}, false},
		{"limited token without Administrators", tokenElevationTypeLimited, []tokenGroupFact{users}, false},
		{"unknown elevation type", 0, []tokenGroupFact{users}, false},
	}
	for _, c := range cases {
		if got := standardAccountToken(c.elevation, c.groups); got != c.want {
			t.Errorf("%s: got %t, want %t", c.name, got, c.want)
		}
	}
}

func TestTheLogonStatusIsReadableOnlyByTheInstallingAccount(t *testing.T) {
	sddl, err := logonStatusSDDL(testPersonSID)
	if err != nil {
		t.Fatal(err)
	}
	// Protected (no inherited ACE), owned by Administrators, full control
	// for SYSTEM and Administrators, read only for the person.
	want := "O:BAG:BAD:P(A;;FA;;;SY)(A;;FA;;;BA)(A;;FR;;;" + testPersonSID + ")"
	if sddl != want {
		t.Fatalf("SDDL %q, want %q", sddl, want)
	}
	if strings.Count(sddl, "(A;") != 3 || strings.Count(sddl, ";FA;") != 2 {
		t.Fatalf("SDDL grants more than SYSTEM, Administrators and the person read: %q", sddl)
	}
}

func TestTheLogonStatusRefusesAnythingButAnAccountSID(t *testing.T) {
	for _, sid := range []string{
		"", "S-1-1-0" /* Everyone */, "S-1-5-32-545" /* Users */, "S-1-5-11", /* Authenticated Users */
		"S-1-5-18", "S-1-5-32-544", "WD", "BU", "AU",
		testPersonSID + ")(A;;FA;;;WD", // descriptor injection
		testPersonSID + "\n", "s-1-5-21-1-2-3-1001",
		"S-1-5-21-1-2-1001", // too few sub-authorities
	} {
		if _, err := logonStatusSDDL(sid); err == nil {
			t.Errorf("accepted %q", sid)
		}
	}
	for _, sid := range []string{testPersonSID, "S-1-12-1-1234567890-1234567890-1234567890-1234567890"} {
		if _, err := logonStatusSDDL(sid); err != nil {
			t.Errorf("refused %q: %v", sid, err)
		}
	}
}

func TestAnAdministratorsOwnInstallWritesNoLogonStatus(t *testing.T) {
	if _, ok := logonStatusFor(ArmedState{ShellPath: `C:\app\Wootc.Shell.exe`}, RecoveryVerdict{Verdict: VerdictDeployed, CanContinue: true}, time.Now()); ok {
		t.Fatal("an install without a person wrote a logon status")
	}
}

func TestTheLogonStatusCarriesNoSecretAndNoControl(t *testing.T) {
	armed := ArmedState{
		BcdGuid: "{guid}", EspFiles: []string{"EFI/x"}, StorageDrive: "D", ImageRef: "ghcr.io/x/y:z",
		ExeHash: "exehash", ShellPath: `C:\Program Files\app\Wootc.Shell.exe`, ShellHash: "shellhash", PersonSID: testPersonSID,
	}
	status, ok := logonStatusFor(armed, RecoveryVerdict{Verdict: VerdictDeployed, CanContinue: true, Details: "log", LogTail: []string{"tail"}}, time.Now())
	if !ok {
		t.Fatal("no status")
	}
	data, err := marshalJSON(status)
	if err != nil {
		t.Fatal(err)
	}
	for _, leaked := range []string{"{guid}", "EFI/x", "exehash", "ghcr.io", "log", "tail", testPersonSID} {
		if strings.Contains(string(data), leaked) {
			t.Errorf("the logon status carries %q: %s", leaked, data)
		}
	}
}

func TestPerAccountCollectorsSkipWhenTheEngineIsAnotherAccount(t *testing.T) {
	if got := perUserCollectionFor(true); !got.Look || !got.CloudDrives || !got.Sessions {
		t.Fatalf("the person's own engine skips collection: %+v", got)
	}
	if got := perUserCollectionFor(false); got.Look || got.CloudDrives || got.Sessions {
		t.Fatalf("an administrator's engine collects its own account for the person: %+v", got)
	}
}

// The logon route (ADR 0006) shows Continue from the status file before any
// engine runs. The file is a picture of an earlier moment: pressing Continue
// starts an engine that observes the machine again and refuses when the
// state is no longer the one the file described.
func TestContinueRefusesWhenTheStateChangedSinceTheStatusFileWasWritten(t *testing.T) {
	plan := NativeMaintenancePlan{Action: nativeMaintenanceBootLinux}
	status, ok := logonStatusFor(ArmedState{PersonSID: testPersonSID}, RecoveryVerdict{Verdict: VerdictDeployed, CanContinue: true}, time.Now())
	if !ok || !status.CanContinue {
		t.Fatal("the fixture must offer Continue")
	}

	machine := installedMachine()
	machine.info.Deployed, machine.info.BootPending = false, true
	if _, err := admitNativeMaintenance(plan, machine.host().observe()); err != nil {
		t.Fatalf("Continue refused while the state still matches the file: %v", err)
	}

	// The first boot completed or the install was removed after the file was written.
	for name, change := range map[string]func(*fakeMaintenanceMachine){
		"nothing left to start": func(m *fakeMaintenanceMachine) { m.info.Deployed, m.info.BootPending = false, false },
		"resume limit reached":  func(m *fakeMaintenanceMachine) { m.info.FirstBootResumes = maxFirstBootResumes },
	} {
		changed := installedMachine()
		changed.info.Deployed, changed.info.BootPending = false, true
		change(changed)
		if _, err := admitNativeMaintenance(plan, changed.host().observe()); err == nil {
			t.Fatalf("Continue admitted from a stale status file: %s", name)
		}
	}
}
