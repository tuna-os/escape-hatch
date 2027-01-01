package main

import (
	"bytes"
	"context"
	"os"
	"path/filepath"
	"reflect"
	"regexp"
	"strings"
	"testing"
)

func TestParseComputerIdentity(t *testing.T) {
	full := computerIdentity{SerialNumber: "SN-1", AssetTag: "AT-1", Hostname: "LAB-07",
		MACAddresses: []string{"02:00:5E:00:00:01", "02:00:5E:00:00:02"}}
	const printed = `{"serialNumber":"SN-1","assetTag":"AT-1","hostname":"LAB-07","macAddresses":["02:00:5E:00:00:01","02:00:5E:00:00:02"]}`
	one := full
	one.MACAddresses = full.MACAddresses[:1]
	for name, tc := range map[string]struct {
		out  string
		want computerIdentity
	}{
		"two adapters":    {printed + "\r\n", full},
		"one adapter":     {strings.Replace(printed, `,"02:00:5E:00:00:02"`, ``, 1), one},
		"byte order mark": {"\ufeff" + printed + "\r\n", full},
		"empty, no adapter": {`{"serialNumber":"","assetTag":"","hostname":"","macAddresses":[]}`,
			computerIdentity{MACAddresses: []string{}}},
		"empty, null adapters": {`{"serialNumber":"","assetTag":"","hostname":"","macAddresses":null}`, computerIdentity{}},
		"no output":            {"", computerIdentity{}},
		"error text first":     {"Get-CimInstance : Access denied\r\n" + printed, computerIdentity{}},
		"error text after":     {printed + "\r\nAccess denied", computerIdentity{}},
		"MAC as a string":      {`{"serialNumber":"SN-1","macAddresses":"02:00:5E:00:00:01"}`, computerIdentity{}},
		"serial as a number":   {`{"serialNumber":7,"assetTag":"AT-1"}`, computerIdentity{}},
		"array":                {"[" + printed + "]", computerIdentity{}},
	} {
		if got := parseComputerIdentity(tc.out); !reflect.DeepEqual(got, tc.want) {
			t.Errorf("%s: %+v, want %+v", name, got, tc.want)
		}
	}
}

// The script runs only on Windows, so compare its property names with the ones
// that the parser reads.
func TestComputerIdentityScriptPrintsTheParsedFields(t *testing.T) {
	_, object, found := strings.Cut(computerIdentityScript, "[pscustomobject]@{")
	object, _, closed := strings.Cut(object, "}")
	if !found || !closed {
		t.Fatal("the script prints no object")
	}
	var printed, parsed []string
	for _, m := range regexp.MustCompile(`(?m)^\s*(\w+)\s*=`).FindAllStringSubmatch(object, -1) {
		printed = append(printed, m[1])
	}
	for _, f := range reflect.VisibleFields(reflect.TypeOf(computerIdentity{})) {
		parsed = append(parsed, f.Tag.Get("json"))
	}
	if !reflect.DeepEqual(printed, parsed) {
		t.Errorf("the script prints %q, the parser reads %q", printed, parsed)
	}
}

// Without --json the plan lists each kind and outcome, and no identifier.
func TestAssessConfigMatchText(t *testing.T) {
	d := bootstrapDeps(ManagedPolicy{})
	d.identity = func(context.Context) computerIdentity {
		return computerIdentity{SerialNumber: "Serial-Secret-1"}
	}
	path := filepath.Join(t.TempDir(), "bootstrap.json")
	config := strings.Replace(bootstrapTry, `"schemaVersion":1`,
		`"schemaVersion":2,"match":{"serialNumbers":["serial-secret-1"],"assetTags":["x"]}`, 1)
	if err := os.WriteFile(path, []byte(config), 0o600); err != nil {
		t.Fatal(err)
	}
	var stdout, stderr bytes.Buffer
	runAssess([]string{"--config", path}, d, &stdout, &stderr)
	out := stdout.String() + stderr.String()
	for _, want := range []string{"serialNumbers: match", "assetTags: unreadable"} {
		if !strings.Contains(out, want) {
			t.Errorf("no %q in %s", want, out)
		}
	}
	if strings.Contains(strings.ToLower(out), "serial-secret") {
		t.Errorf("the output names the serial number: %s", out)
	}
}
