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
	return newNativeExitRecorder(path, handoffFirst), path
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
		recorder := newNativeExitRecorder(filepath.Join(dir, nativeExitRecordName), handoffFirst)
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
	if !utf8.ValidString(text) || utf8.RuneCountInString(text) != 300 {
		t.Fatalf("%d characters", utf8.RuneCountInString(text))
	}
}

func TestNativeExitRecordNeverCreatesItsDirectory(t *testing.T) {
	t.Setenv("WOOTC_E2E_DRIVE", "1")
	dir := filepath.Join(t.TempDir(), "absent")
	newNativeExitRecorder(filepath.Join(dir, nativeExitRecordName), handoffFirst).end(errors.New("x"))
	if _, err := os.Stat(dir); !os.IsNotExist(err) {
		t.Fatalf("directory created: %v", err)
	}
}
