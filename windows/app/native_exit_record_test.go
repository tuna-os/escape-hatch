package main

import (
	"context"
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
	"unicode/utf8"
)

func exitRecorderForTest(t *testing.T) (*nativeExitRecorder, string) {
	t.Helper()
	t.Setenv("WOOTC_E2E_DRIVE", "1")
	path := filepath.Join(t.TempDir(), nativeExitRecordName)
	return newNativeExitRecorder(path, handoffFirst, nil), path
}

func readExitRecord(t *testing.T, path string) nativeExitRecord {
	t.Helper()
	raw, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	var record nativeExitRecord
	decoder := json.NewDecoder(strings.NewReader(string(raw)))
	decoder.DisallowUnknownFields()
	if err := decoder.Decode(&record); err != nil {
		t.Fatalf("%v in %s", err, raw)
	}
	at, err := time.Parse(time.RFC3339Nano, record.At)
	if err != nil || at.Location() != time.UTC || record.SchemaVersion != 1 || record.Session != handoffFirst {
		t.Fatalf("record %+v: %v", record, err)
	}
	return record
}

func dispatchInstall(server *Server, method, params string) *jsonrpcError {
	_, rpc := server.dispatch(context.Background(), jsonrpcRequest{Method: method, Params: []byte(params)})
	return rpc
}

func TestNativeExitRecordNeedsDriveMode(t *testing.T) {
	for _, value := range []string{"", "0", "true"} {
		t.Setenv("WOOTC_E2E_DRIVE", value)
		dir := t.TempDir()
		recorder := newNativeExitRecorder(filepath.Join(dir, nativeExitRecordName), handoffFirst, nil)
		recorder.hide("secret")
		recorder.reach(nativeExitWaiting)
		recorder.refuse(errors.New("refused"))
		recorder.end(errors.New("failed"))
		if entries, err := os.ReadDir(dir); err != nil || len(entries) != 0 {
			t.Fatalf("WOOTC_E2E_DRIVE=%q wrote %v %v", value, entries, err)
		}
	}
}

func TestNativeExitRecordKeepsAPlanRefusalAfterTheClose(t *testing.T) {
	recorder, path := exitRecorderForTest(t)
	server := nativeInstallTestServer(t, func(InstallConfig) (nativeInstallAuthority, NativeInstallGrant, error) {
		return nil, NativeInstallGrant{}, errors.New("no room for public synthetic password of S-1-5-21-1-2-3-1005")
	}, func(InstallConfig) error { t.Fatal("start reached"); return nil })
	server.installSession.withExitRecord(recorder)
	recorder.reach(nativeExitReady)
	if rpc := dispatchInstall(server, "PrepareNativeInstall", nativeInstallPlanFixture); rpc == nil {
		t.Fatal("plan accepted")
	}
	recorder.end(nil)
	recorder.end(errors.New("later failure"))
	record := readExitRecord(t, path)
	if record.Stage != nativeExitPlanRefused || !strings.Contains(record.Error, "no room") || strings.Contains(record.Error, "later") {
		t.Fatalf("record %+v", record)
	}
	if strings.Contains(record.Error, "synthetic") || strings.Contains(record.Error, "S-1-5") {
		t.Fatalf("record keeps a password or a SID: %+v", record)
	}
}

// The response hides why these two refused; the record names it.
func TestNativeExitRecordNamesRefusalsBeforeThePlanCheck(t *testing.T) {
	recorder, path := exitRecorderForTest(t)
	server := nativeInstallTestServer(t, nil, nil)
	server.installSession.withExitRecord(recorder)
	server.startupValidate = func(context.Context) error { return errors.New("observation moved") }
	if rpc := dispatchInstall(server, "PrepareNativeInstall", nativeInstallPlanFixture); rpc == nil || strings.Contains(rpc.Message, "moved") {
		t.Fatalf("response %v", rpc)
	}
	if record := readExitRecord(t, path); record.Stage != nativeExitPlanRefused || !strings.Contains(record.Error, "observation moved") {
		t.Fatalf("record %+v", record)
	}

	recorder, path = exitRecorderForTest(t)
	server = nativeInstallTestServer(t, nil, nil)
	server.installSession.withExitRecord(recorder)
	if rpc := dispatchInstall(server, "PrepareNativeInstall", `{}`); rpc == nil {
		t.Fatal("empty plan accepted")
	}
	if record := readExitRecord(t, path); record.Stage != nativeExitPlanRefused || record.Error == "" {
		t.Fatalf("record %+v", record)
	}
}

func TestNativeExitRecordKeepsTheStageOfAConnectionFailure(t *testing.T) {
	for _, stage := range []string{nativeExitWaiting, nativeExitConnected, nativeExitHandshake, nativeExitReady, nativeExitConfirmed} {
		recorder, path := exitRecorderForTest(t)
		recorder.reach(stage)
		recorder.end(errors.New("the connection broke"))
		recorder.reach(nativeExitReady)
		if record := readExitRecord(t, path); record.Stage != stage || record.Error != "the connection broke" {
			t.Fatalf("stage %s: record %+v", stage, record)
		}
	}
}

func TestNativeExitRecordFollowsAConfirmedInstall(t *testing.T) {
	recorder, path := exitRecorderForTest(t)
	authority, plans := &fakeNativeInstallAuthority{intent: strings.Repeat("c", 32), expected: `{}`}, []InstallConfig{}
	server := nativeInstallTestServer(t, grantingPrepare(authority, &plans), func(InstallConfig) error { return nil })
	server.installSession.withExitRecord(recorder)
	if rpc := dispatchInstall(server, "PrepareNativeInstall", nativeInstallPlanFixture); rpc != nil {
		t.Fatal(rpc)
	}
	if record := readExitRecord(t, path); record.Stage != nativeExitPlanGranted || record.Error != "" {
		t.Fatalf("record %+v", record)
	}
	if rpc := dispatchInstall(server, "ConfirmNativeInstall", `{}`); rpc != nil {
		t.Fatal(rpc)
	}
	if record := readExitRecord(t, path); record.Stage != nativeExitConfirmed || record.Error != "" {
		t.Fatalf("record %+v", record)
	}
	recorder.end(nil)
	if record := readExitRecord(t, path); record.Stage != nativeExitEnded || record.Error != "" {
		t.Fatalf("record %+v", record)
	}
}

// A granted plan that does not start keeps its stage and names the cause.
func TestNativeExitRecordNamesAFailedConfirmation(t *testing.T) {
	recorder, path := exitRecorderForTest(t)
	authority, plans := &fakeNativeInstallAuthority{intent: strings.Repeat("c", 32), expected: `{}`}, []InstallConfig{}
	server := nativeInstallTestServer(t, grantingPrepare(authority, &plans), func(InstallConfig) error { return errors.New("start refused") })
	server.installSession.withExitRecord(recorder)
	if rpc := dispatchInstall(server, "PrepareNativeInstall", nativeInstallPlanFixture); rpc != nil {
		t.Fatal(rpc)
	}
	if rpc := dispatchInstall(server, "ConfirmNativeInstall", `{}`); rpc == nil {
		t.Fatal("start accepted")
	}
	recorder.end(nil)
	if record := readExitRecord(t, path); record.Stage != nativeExitPlanGranted || record.Error != "start refused" {
		t.Fatalf("record %+v", record)
	}
}

// A shell that gives up on the plan check closes without an error. The engine
// goes with it, so the record says how far the session had got.
func TestNativeExitRecordExplainsACloseBeforeTheConfirmation(t *testing.T) {
	recorder, path := exitRecorderForTest(t)
	recorder.reach(nativeExitPlanGranted)
	recorder.end(nil)
	if record := readExitRecord(t, path); record.Stage != nativeExitEnded || !strings.Contains(record.Error, nativeExitPlanGranted) {
		t.Fatalf("record %+v", record)
	}
}

func TestNativeExitRecordBoundsTheText(t *testing.T) {
	recorder, path := exitRecorderForTest(t)
	recorder.refuse(errors.New(strings.Repeat("é", 5000)))
	text := readExitRecord(t, path).Error
	if !utf8.ValidString(text) || utf8.RuneCountInString(text) != nativeExitTextLimit {
		t.Fatalf("%d characters", utf8.RuneCountInString(text))
	}
}

// The Secure Boot refusal cell of the E2E reads this sentence from the record:
// the shared engine takes the drive channel with it.
func TestNativeExitRecordKeepsTheWholeSecureBootRefusal(t *testing.T) {
	recorder, path := exitRecorderForTest(t)
	want := checkSecureBootChain(true, true, true, nil, []string{"2011", "2023"}).Message
	recorder.refuse(errors.New(want))
	if got := readExitRecord(t, path).Error; want == "" || got != want {
		t.Fatalf("got %q, want %q", got, want)
	}
}

func TestNativeExitRecordNeverCreatesItsDirectory(t *testing.T) {
	t.Setenv("WOOTC_E2E_DRIVE", "1")
	dir := filepath.Join(t.TempDir(), "absent")
	newNativeExitRecorder(filepath.Join(dir, nativeExitRecordName), handoffFirst, nil).end(errors.New("x"))
	if _, err := os.Stat(dir); !os.IsNotExist(err) {
		t.Fatalf("directory created: %v", err)
	}
}

// runNativeSessions cancels the install when the assessment fails. The record
// names the assessment's error, not the cancellation it caused.
func TestNativeExitRecordNamesAFailedAssessment(t *testing.T) {
	for name, install := range map[string]func(context.Context, *nativeExitRecorder, chan struct{}) error{
		"during the plan check": func(ctx context.Context, recorder *nativeExitRecorder, started chan struct{}) error {
			server := nativeInstallTestServer(t, func(InstallConfig) (nativeInstallAuthority, NativeInstallGrant, error) {
				close(started)
				<-ctx.Done()
				return nil, NativeInstallGrant{}, ctx.Err()
			}, nil)
			server.installSession.withExitRecord(recorder)
			if rpc := dispatchInstall(server, "PrepareNativeInstall", nativeInstallPlanFixture); rpc == nil {
				t.Error("plan accepted")
			}
			return nil
		},
		"idle, then a clean close": func(ctx context.Context, _ *nativeExitRecorder, started chan struct{}) error {
			close(started)
			<-ctx.Done()
			return nil
		},
		"idle, then the cancellation": func(ctx context.Context, _ *nativeExitRecorder, started chan struct{}) error {
			close(started)
			<-ctx.Done()
			return ctx.Err()
		},
	} {
		t.Run(name, func(t *testing.T) {
			recorder, path := exitRecorderForTest(t)
			started, boom := make(chan struct{}), errors.New("assessment pipe broke")
			err := runNativeSessions(context.Background(),
				recorder.watchAssessment(func(context.Context) error { <-started; return boom }),
				func(ctx, _ context.Context) error {
					recorder.reach(nativeExitReady)
					err := install(ctx, recorder, started)
					recorder.end(err)
					return err
				}, time.Minute)
			if !errors.Is(err, boom) {
				t.Fatalf("err %v", err)
			}
			if record := readExitRecord(t, path); record.Stage != nativeExitReady || !strings.Contains(record.Error, boom.Error()) {
				t.Fatalf("record %+v", record)
			}
		})
	}
}

// The install session ending first cancels the assessment: that is no failure
// of the assessment, and a nil recorder changes no result.
func TestNativeExitRecordIgnoresACancelledAssessment(t *testing.T) {
	recorder, path := exitRecorderForTest(t)
	recorder.reach(nativeExitReady)
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	cancelled := func(ctx context.Context) error { return ctx.Err() }
	if err := recorder.watchAssessment(cancelled)(ctx); !errors.Is(err, context.Canceled) {
		t.Fatalf("err %v", err)
	}
	if record := readExitRecord(t, path); record.Error != "" {
		t.Fatalf("record %+v", record)
	}
	var none *nativeExitRecorder
	none.because(errors.New("x"))
	boom := errors.New("boom")
	if err := none.watchAssessment(func(context.Context) error { return boom })(context.Background()); err != boom {
		t.Fatalf("err %v", err)
	}
}

// A shell that died is named, whatever its death looked like to the engine: a
// cancelled plan check, a clean close, a broken pipe or a failed assessment.
func TestNativeExitRecordNamesAShellThatExited(t *testing.T) {
	for name, finish := range map[string]func(*nativeExitRecorder){
		"cancelled check": func(r *nativeExitRecorder) { r.refuse(context.Canceled) },
		"clean close":     func(r *nativeExitRecorder) { r.end(nil) },
		"broken pipe":     func(r *nativeExitRecorder) { r.end(errors.New("file already closed")) },
		"assessment": func(r *nativeExitRecorder) {
			_ = r.watchAssessment(func(context.Context) error { return errors.New("file already closed") })(context.Background())
		},
	} {
		recorder, path := exitRecorderForTest(t)
		recorder.shell = func() error { return errors.New("process gone") }
		recorder.reach(nativeExitReady)
		finish(recorder)
		if record := readExitRecord(t, path); record.Stage != nativeExitReady || !strings.Contains(record.Error, "process gone") {
			t.Errorf("%s: record %+v", name, record)
		}
	}
	// A real refusal stays one, even when the shell has gone since.
	recorder, path := exitRecorderForTest(t)
	recorder.shell = func() error { return errors.New("process gone") }
	recorder.reach(nativeExitReady)
	recorder.refuse(errors.New("no room"))
	if record := readExitRecord(t, path); record.Stage != nativeExitPlanRefused || record.Error != "no room" {
		t.Fatalf("record %+v", record)
	}
}

func TestNativeExitRecordNamesTheFactsOfAFailedObservation(t *testing.T) {
	failure := &nativeStorageObservationFailure{
		ExitCode: 7, Phase: "import-storage", AuditStage: "complete", ContextState: "deadline", DeadlineExceeded: true,
		CallPhase: "storage-second-query", CallMilliseconds: 39876, cause: "volume set changed",
		Stdout: []byte("private-out"), Stderr: []byte("private-err"),
	}
	for name, refuse := range map[string]func(*nativeExitRecorder){
		"plan check": func(r *nativeExitRecorder) {
			_, _, err := validateNativePlan(InstallConfig{},
				func(plan InstallConfig) (InstallConfig, error) { return plan, nil },
				func() (NativeConfigurationSnapshot, error) { return NativeConfigurationSnapshot{}, failure })
			r.refuse(err)
		},
		"revalidation": func(r *nativeExitRecorder) {
			r.because(failure)
			r.refuse(errors.New("observations refused"))
		},
	} {
		recorder, path := exitRecorderForTest(t)
		refuse(recorder)
		record := readExitRecord(t, path)
		if record.Stage != nativeExitPlanRefused || strings.Contains(record.Error, "private") {
			t.Errorf("%s: record %+v", name, record)
		}
		for _, fact := range []string{"import-storage", "complete", "deadline", "storage-second-query", "39876", "7", "volume set changed"} {
			if !strings.Contains(record.Error, fact) {
				t.Errorf("%s: %q is missing in %q", name, fact, record.Error)
			}
		}
	}
	// A cancelled observation is the engine stopping, not a refused plan.
	recorder, path := exitRecorderForTest(t)
	recorder.reach(nativeExitReady)
	recorder.refuse(&nativeStorageObservationFailure{ContextState: "canceled"})
	if record := readExitRecord(t, path); record.Stage != nativeExitReady || record.Error == "" {
		t.Fatalf("record %+v", record)
	}
}

// The authority answers a failed revalidation with one general sentence, at
// the plan check and at the confirmation. The record adds the cause; the
// response does not.
func TestNativeExitRecordNamesTheCauseBehindAGeneralRefusal(t *testing.T) {
	recorder, path := exitRecorderForTest(t)
	server := nativeInstallTestServer(t, func(InstallConfig) (nativeInstallAuthority, NativeInstallGrant, error) {
		recorder.because(errors.New("disk swapped"))
		return nil, NativeInstallGrant{}, errors.New("observations refused")
	}, nil)
	server.installSession.withExitRecord(recorder)
	if rpc := dispatchInstall(server, "PrepareNativeInstall", nativeInstallPlanFixture); rpc == nil || strings.Contains(rpc.Message, "swapped") {
		t.Fatalf("response %v", rpc)
	}
	if record := readExitRecord(t, path); record.Stage != nativeExitPlanRefused || !strings.Contains(record.Error, "observations refused") || !strings.Contains(record.Error, "disk swapped") {
		t.Fatalf("record %+v", record)
	}

	recorder, path = exitRecorderForTest(t)
	authority, plans := &fakeNativeInstallAuthority{intent: strings.Repeat("c", 32), expected: `{}`}, []InstallConfig{}
	server = nativeInstallTestServer(t, grantingPrepare(authority, &plans), func(InstallConfig) error {
		recorder.because(errors.New("disk swapped"))
		return errors.New("observations changed")
	})
	server.installSession.withExitRecord(recorder)
	if rpc := dispatchInstall(server, "PrepareNativeInstall", nativeInstallPlanFixture); rpc != nil {
		t.Fatal(rpc)
	}
	if rpc := dispatchInstall(server, "ConfirmNativeInstall", `{}`); rpc == nil || strings.Contains(rpc.Message, "swapped") {
		t.Fatalf("response %v", rpc)
	}
	if record := readExitRecord(t, path); record.Stage != nativeExitPlanGranted || !strings.Contains(record.Error, "observations changed") || !strings.Contains(record.Error, "disk swapped") {
		t.Fatalf("record %+v", record)
	}

	// A later success clears the cause.
	recorder, path = exitRecorderForTest(t)
	recorder.because(errors.New("disk swapped"))
	recorder.because(nil)
	recorder.refuse(errors.New("other"))
	if record := readExitRecord(t, path); record.Error != "other" {
		t.Fatalf("record %+v", record)
	}
}

func TestNativeExitRecordRemovesASecretThatContainsAnother(t *testing.T) {
	for _, secrets := range [][]string{{"hunter2", "hunter2-luks-tail"}, {"hunter2-luks-tail", "hunter2"}} {
		recorder, path := exitRecorderForTest(t)
		recorder.hide(secrets...)
		recorder.refuse(errors.New("bad value hunter2-luks-tail"))
		if text := readExitRecord(t, path).Error; strings.Contains(text, "hunter2") || strings.Contains(text, "tail") {
			t.Fatalf("record keeps part of a secret: %q", text)
		}
	}
}

// Every engine refusal that leaves no plan to confirm is recorded, so a later
// close is not blamed on the shell.
func TestNativeExitRecordKeepsEveryEngineRefusal(t *testing.T) {
	mismatch := func(InstallConfig) (nativeInstallAuthority, NativeInstallGrant, error) {
		return &fakeNativeInstallAuthority{intent: strings.Repeat("c", 32)}, NativeInstallGrant{IntentID: strings.Repeat("d", 32)}, nil
	}
	for name, test := range map[string]struct {
		prepare nativeInstallPrepare
		method  string
		vmUsed  bool
	}{
		"no preparation": {nil, "PrepareNativeInstall", false},
		"grant mismatch": {mismatch, "PrepareNativeInstall", false},
		"session in use": {mismatch, "PrepareNativeInstall", true},
		"no intent":      {nil, "ConfirmNativeInstall", false},
	} {
		recorder, path := exitRecorderForTest(t)
		server := nativeInstallTestServer(t, test.prepare, nil)
		server.installSession.withExitRecord(recorder).vmUsed = test.vmUsed
		recorder.reach(nativeExitReady)
		rpc := dispatchInstall(server, test.method, nativeInstallPlanFixture)
		recorder.end(nil)
		if record := readExitRecord(t, path); rpc == nil || record.Stage != nativeExitPlanRefused || record.Error != rpc.Message {
			t.Errorf("%s: response %v, record %+v", name, rpc, record)
		}
	}
}

// A repeated request does not end a plan that is granted or installing.
func TestNativeExitRecordIgnoresARepeatedRequest(t *testing.T) {
	recorder, path := exitRecorderForTest(t)
	authority, plans := &fakeNativeInstallAuthority{intent: strings.Repeat("c", 32), expected: `{}`}, []InstallConfig{}
	server := nativeInstallTestServer(t, grantingPrepare(authority, &plans), func(InstallConfig) error { return nil })
	server.installSession.withExitRecord(recorder)
	for _, step := range []struct {
		method, params, stage string
		refused               bool
	}{
		{"PrepareNativeInstall", nativeInstallPlanFixture, nativeExitPlanGranted, false},
		{"PrepareNativeInstall", nativeInstallPlanFixture, nativeExitPlanGranted, true},
		{"ConfirmNativeInstall", `{}`, nativeExitConfirmed, false},
		{"ConfirmNativeInstall", `{}`, nativeExitConfirmed, true},
		{"PrepareNativeInstall", nativeInstallPlanFixture, nativeExitConfirmed, true},
	} {
		rpc := dispatchInstall(server, step.method, step.params)
		if record := readExitRecord(t, path); (rpc != nil) != step.refused || record.Stage != step.stage || record.Error != "" {
			t.Fatalf("%s: response %v, record %+v", step.method, rpc, record)
		}
	}
	server.startupValidate = func(context.Context) error { return errors.New("observation moved") }
	if rpc := dispatchInstall(server, "ConfirmNativeInstall", `{}`); rpc == nil {
		t.Fatal("changed observation accepted")
	}
	if record := readExitRecord(t, path); record.Stage != nativeExitConfirmed || record.Error != "" {
		t.Fatalf("record %+v", record)
	}
}
