package main

import (
	"fmt"
	"os"
	"path/filepath"
	"testing"
	"time"
)

// logonFixture is a logon with a recorded app and a verdict from this start.
type logonFixture struct {
	armed      ArmedState
	armedErr   error
	verdict    RecoveryVerdict
	written    time.Time
	verdictErr error
	running    bool
	opened     []string
	records    []LogonOpenRecord
	slept      time.Duration
	// armedNow answers every read after the first one, after the time slept.
	armedNow func(slept time.Duration) (ArmedState, error)
}

func newLogonFixture(t *testing.T) *logonFixture {
	t.Helper()
	shell := filepath.Join(t.TempDir(), logonShellName)
	if err := os.WriteFile(shell, []byte("app"), 0o644); err != nil {
		t.Fatal(err)
	}
	h, err := hashFile(shell)
	if err != nil {
		t.Fatal(err)
	}
	boot := time.Date(2026, 12, 17, 9, 0, 0, 0, time.UTC)
	return &logonFixture{
		armed:   ArmedState{ImageRef: "ghcr.io/ublue-os/bazzite:stable", ShellPath: shell, ShellHash: h},
		verdict: firstBootPendingVerdict(true, 0, "", boot.Format(time.RFC3339)),
		written: boot.Add(20 * time.Second),
	}
}

func (f *logonFixture) run(t *testing.T) (string, error) {
	t.Helper()
	boot := time.Date(2026, 12, 17, 9, 0, 0, 0, time.UTC)
	clock := boot.Add(30 * time.Second)
	reads := 0
	env := logonEnv{
		readArmed: func() (ArmedState, error) {
			if reads++; reads > 1 && f.armedNow != nil {
				return f.armedNow(f.slept)
			}
			return f.armed, f.armedErr
		},
		readVerdict: func() (RecoveryVerdict, time.Time, error) {
			return f.verdict, f.written, f.verdictErr
		},
		bootTime: boot,
		now:      func() time.Time { return clock },
		sleep: func(d time.Duration) {
			f.slept += d
			clock = clock.Add(d)
		},
		hash:    hashFile,
		running: func(string) bool { return f.running },
		open: func(path string) (uint32, error) {
			f.opened = append(f.opened, path)
			return 4242, nil
		},
		record: func(r LogonOpenRecord) error {
			f.records = append(f.records, r)
			return nil
		},
	}
	return openAppForFirstBoot(env)
}

func TestTheLogonOpensTheAppWhenContinueIsOffered(t *testing.T) {
	f := newLogonFixture(t)
	path, err := f.run(t)
	if err != nil {
		t.Fatal(err)
	}
	if path != f.armed.ShellPath || len(f.opened) != 1 || f.opened[0] != f.armed.ShellPath {
		t.Fatalf("opened %v (returned %q), want the recorded app once", f.opened, path)
	}
	if len(f.records) != 1 || f.records[0].ProcessID != 4242 || f.records[0].Path != f.armed.ShellPath {
		t.Fatalf("the open was not recorded for the harness: %+v", f.records)
	}
}

func TestTheLogonDoesNothingForEveryOtherVerdict(t *testing.T) {
	now := time.Date(2026, 12, 17, 9, 0, 0, 0, time.UTC).Format(time.RFC3339)
	limit := firstBootPendingVerdict(true, maxFirstBootResumes, "", now)
	if limit.CanContinue {
		t.Fatal("the fixture for the resume limit offers Continue")
	}
	others := []RecoveryVerdict{
		{Verdict: VerdictHealthy},
		{Verdict: VerdictNeverBooted},
		{Verdict: VerdictInterrupted},
		{Verdict: VerdictFailed},
		{Verdict: VerdictDeployed}, // deployed without Continue
		limit,
	}
	for _, v := range others {
		f := newLogonFixture(t)
		f.verdict = v
		if path, err := f.run(t); err != nil || path != "" || len(f.opened) != 0 {
			t.Errorf("verdict %q (canContinue %t) opened %v, err %v", v.Verdict, v.CanContinue, f.opened, err)
		}
	}
}

func TestTheLogonDoesNothingWhenNothingIsArmed(t *testing.T) {
	f := newLogonFixture(t)
	f.armedErr = os.ErrNotExist
	if path, err := f.run(t); err != nil || path != "" || len(f.opened) != 0 {
		t.Fatalf("opened %v, err %v", f.opened, err)
	}
}

func TestTheLogonWaitsForThisStartsVerdictAndNeverUsesAnOldOne(t *testing.T) {
	f := newLogonFixture(t)
	f.written = time.Date(2026, 12, 16, 9, 0, 0, 0, time.UTC) // an earlier start
	if path, err := f.run(t); err != nil || path != "" || len(f.opened) != 0 {
		t.Fatalf("an earlier start's verdict opened %v, err %v", f.opened, err)
	}
	if f.slept < logonVerdictWait {
		t.Fatalf("waited %v for this start's verdict, want %v", f.slept, logonVerdictWait)
	}

	f = newLogonFixture(t)
	f.verdictErr = os.ErrNotExist
	if path, err := f.run(t); err != nil || path != "" || len(f.opened) != 0 {
		t.Fatalf("a missing verdict opened %v, err %v", f.opened, err)
	}
}

// A healthy first boot or an uninstall removes the record and writes no
// verdict. A logon task that keeps waiting keeps the staged engine in use.
func TestTheLogonStopsWaitingWhenTheRecordIsRemoved(t *testing.T) {
	const retiredAfter = 10 * time.Second
	f := newLogonFixture(t)
	f.verdictErr = os.ErrNotExist
	f.armedNow = func(slept time.Duration) (ArmedState, error) {
		if slept >= retiredAfter {
			return ArmedState{}, os.ErrNotExist
		}
		return f.armed, nil
	}
	if path, err := f.run(t); err != nil || path != "" || len(f.opened) != 0 {
		t.Fatalf("a removed record opened %v, err %v", f.opened, err)
	}
	if f.slept != retiredAfter {
		t.Fatalf("waited %v, want the wait to end at %v", f.slept, retiredAfter)
	}
}

func TestTheLogonKeepsWaitingWhileTheRecordIsNotKnownToBeGone(t *testing.T) {
	for name, readErr := range map[string]error{"present": nil, "unreadable": os.ErrPermission} {
		f := newLogonFixture(t)
		f.verdictErr = os.ErrNotExist
		reads := 0
		f.armedNow = func(time.Duration) (ArmedState, error) { reads++; return f.armed, readErr }
		if path, err := f.run(t); err != nil || path != "" || len(f.opened) != 0 {
			t.Errorf("%s: opened %v, err %v", name, f.opened, err)
		}
		if f.slept < logonVerdictWait || reads == 0 {
			t.Errorf("%s: waited %v with %d reads, want %v", name, f.slept, reads, logonVerdictWait)
		}
	}
}

func TestTheLogonOpensOnlyTheRecordedUnchangedApp(t *testing.T) {
	cases := map[string]func(*logonFixture){
		"not recorded (headless install)": func(f *logonFixture) { f.armed.ShellPath, f.armed.ShellHash = "", "" },
		"changed after the install":       func(f *logonFixture) { f.armed.ShellHash = fmt.Sprintf("%064d", 0) },
		"no hash":                         func(f *logonFixture) { f.armed.ShellHash = "" },
		"another program":                 func(f *logonFixture) { f.armed.ShellPath = filepath.Join(filepath.Dir(f.armed.ShellPath), "cmd.exe") },
		"relative path":                   func(f *logonFixture) { f.armed.ShellPath = logonShellName },
		"missing file":                    func(f *logonFixture) { _ = os.Remove(f.armed.ShellPath) },
	}
	for name, change := range cases {
		f := newLogonFixture(t)
		change(f)
		if path, _ := f.run(t); path != "" || len(f.opened) != 0 {
			t.Errorf("%s: opened %v", name, f.opened)
		}
	}
}

func TestTheLogonDoesNotOpenASecondApp(t *testing.T) {
	f := newLogonFixture(t)
	f.running = true
	if path, err := f.run(t); err != nil || path != "" || len(f.opened) != 0 {
		t.Fatalf("opened %v while the app was open, err %v", f.opened, err)
	}
}

func TestArmedRecordKeepsTheInstalledApp(t *testing.T) {
	want := ArmedState{BcdGuid: "{x}", StorageDrive: "C", ShellPath: `C:\Program Files\app\Wootc.Shell.exe`, ShellHash: "ab"}
	data, err := marshalJSON(want)
	if err != nil {
		t.Fatal(err)
	}
	var got ArmedState
	if err := unmarshalJSON(data, &got); err != nil {
		t.Fatal(err)
	}
	if got.ShellPath != want.ShellPath || got.ShellHash != want.ShellHash {
		t.Fatalf("armed.json kept %q/%q", got.ShellPath, got.ShellHash)
	}
	// A record written before #276 has no app: it still reads.
	var old ArmedState
	if err := unmarshalJSON([]byte(`{"bcdGuid":"{x}","espFiles":[],"storageDrive":"C","imageRef":"i","timestamp":"t","exeHash":"h"}`), &old); err != nil || old.ShellPath != "" {
		t.Fatalf("an older armed.json: %+v, %v", old, err)
	}
}
