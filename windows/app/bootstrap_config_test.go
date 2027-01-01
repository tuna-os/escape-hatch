package main

import (
	"bytes"
	"context"
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

const bootstrapExamples = "../../catalog/tests/fixtures/bootstrap"

func TestBootstrapExamplesParse(t *testing.T) {
	for _, name := range []string{"side-by-side-keep", "replace", "unattended-fleet", "pxe-delivered"} {
		data, err := os.ReadFile(filepath.Join(bootstrapExamples, name+".json"))
		if err != nil {
			t.Fatal(err)
		}
		c, code, err := parseBootstrapConfig(data)
		if err != nil {
			t.Fatalf("%s: %s: %v", name, code, err)
		}
		if c.Backup != "recommended" {
			t.Errorf("%s: backup = %q, want recommended", name, c.Backup)
		}
	}
}

func TestBootstrapDefaults(t *testing.T) {
	c, code, err := parseBootstrapConfig([]byte("\xef\xbb\xbf" + `{"schemaVersion":1,"image":"dakota","mode":"try","account":{"username":"alice"}}`))
	if err != nil {
		t.Fatalf("%s: %v", code, err)
	}
	if c.Backup != "recommended" || c.Interaction != "confirm-each" {
		t.Fatalf("defaults: backup %q, interaction %q", c.Backup, c.Interaction)
	}
}

func TestBootstrapRefusals(t *testing.T) {
	const base = `{"schemaVersion":1,"image":"dakota","mode":"try","account":{"username":"alice"}}`
	with := func(old, replacement string) string { return strings.Replace(base, old, replacement, 1) }
	for name, tc := range map[string]struct{ config, code string }{
		"not json":          {`mode: try`, "config-not-json"},
		"two documents":     {base + base, "config-not-json"},
		"unknown key":       {with(`"mode"`, `"wipe":true,"mode"`), "config-unknown-key"},
		"unknown inner key": {with(`"username"`, `"sudo":true,"username"`), "config-unknown-key"},
		"key in other case": {with(`"mode"`, `"Mode"`), "config-unknown-key"},
		"duplicate key":     {with(`"mode":"try"`, `"mode":"try","mode":"switch-replace"`), "config-duplicate-key"},
		"schema version":    {with(`"schemaVersion":1`, `"schemaVersion":2,"new":1`), "config-schema-unsupported"},
		"no schema version": {with(`"schemaVersion":1,`, ``), "config-schema-unsupported"},
		"password":          {with(`"username"`, `"password":"x","username"`), "config-password-inline"},
		"password hash":     {with(`"mode"`, `"passwordHash":"x","mode"`), "config-password-inline"},
		"image":             {with(`"dakota"`, `"not an image"`), "config-image-invalid"},
		"mode":              {with(`"try"`, `"wipe"`), "config-mode-unsupported"},
		"interaction":       {with(`"mode"`, `"interaction":"never","mode"`), "config-value-invalid"},
		"backup":            {with(`"mode"`, `"backup":"none","mode"`), "config-value-invalid"},
		"username":          {with(`"alice"`, `"root"`), "config-value-invalid"},
		"hostname":          {with(`"username"`, `"hostname":"A B","username"`), "config-value-invalid"},
		"disk size":         {with(`"mode"`, `"diskSizeGB":5,"mode"`), "config-value-invalid"},
		"signer":            {with(`"mode"`, `"signedBy":"x","mode"`), "config-value-invalid"},
		"wrong type":        {with(`"try"`, `7`), "config-value-invalid"},
	} {
		_, code, err := parseBootstrapConfig([]byte(tc.config))
		if err == nil || code != tc.code {
			t.Errorf("%s: code %q (%v), want %q", name, code, err, tc.code)
		}
	}
}

// assessConfig runs `assess --config` on a computer that can migrate. Every
// step that changes a computer fails the test.
func assessConfig(t *testing.T, policy ManagedPolicy, config string, args ...string) (AssessReport, int) {
	t.Helper()
	path := filepath.Join(t.TempDir(), "bootstrap.json")
	if err := os.WriteFile(path, []byte(config), 0o600); err != nil {
		t.Fatal(err)
	}
	d := managedDeps{
		policy:  func() (ManagedPolicy, error) { return policy, nil },
		catalog: func() ([]Image, error) { return []Image{{ID: "dakota", ImageRef: "ghcr.io/x/dakota:latest"}}, nil },
		support: func() SupportPolicy { return SupportPolicy{BitLockerSupported: true} },
		systemInfo: func() SystemInfo {
			return SystemInfo{IsUEFI: true, Is64Bit: true, SecureBootKnown: true, BitLockerState: "off"}
		},
		account:    func() (string, error) { return "", nil },
		checkSpace: func(context.Context, InstallConfig) error { return nil },
		run:        nil, // nil: a call panics
		reboot:     nil,
	}
	var stdout, stderr bytes.Buffer
	code := runAssess(append([]string{"--config", path, "--json"}, args...), d, &stdout, &stderr)
	var report AssessReport
	if code != 2 {
		if err := json.Unmarshal(stdout.Bytes(), &report); err != nil {
			t.Fatalf("%v: %s / %s", err, stdout.String(), stderr.String())
		}
	}
	return report, code
}

const bootstrapTry = `{"schemaVersion":1,"image":"dakota","mode":"try","diskSizeGB":64,"account":{"username":"alice"}}`

func TestAssessConfigPrintsThePlan(t *testing.T) {
	r, code := assessConfig(t, ManagedPolicy{}, bootstrapTry)
	if code != exitManagedOK || r.State != "eligible" || r.Plan == nil {
		t.Fatalf("code %d, report %+v", code, r)
	}
	p := r.Plan
	if p.ImageRef != "ghcr.io/x/dakota:latest" || p.Username != "alice" || p.Hostname == "" ||
		p.DiskSizeGB != 64 || p.Backup != "recommended" || p.Signed || len(p.ConfigSHA256) != 64 {
		t.Fatalf("plan %+v", p)
	}
}

func TestAssessConfigPolicyWins(t *testing.T) {
	for name, tc := range map[string]struct {
		policy ManagedPolicy
		code   string
	}{
		"disabled":  {ManagedPolicy{DisableMigrate: true}, reasonPolicyMigrateDisabled},
		"image":     {ManagedPolicy{AllowedImages: []string{"other"}}, reasonPolicyImageNotAllowed},
		"disk size": {ManagedPolicy{DiskSizeGB: 80}, reasonPolicyDiskSize},
	} {
		r, code := assessConfig(t, tc.policy, bootstrapTry)
		if code != exitManagedPolicy || strings.Join(reasonCodes(r), ",") != tc.code {
			t.Errorf("%s: code %d, reasons %q", name, code, strings.Join(reasonCodes(r), ","))
		}
	}
}

func TestAssessConfigRefusals(t *testing.T) {
	r, code := assessConfig(t, ManagedPolicy{}, `{"schemaVersion":1,"nope":1}`)
	if code != exitManagedFailed || r.Plan != nil || strings.Join(reasonCodes(r), ",") != "config-unknown-key" {
		t.Errorf("bad file: code %d, report %+v", code, r)
	}
	r, code = assessConfig(t, ManagedPolicy{}, strings.Replace(bootstrapTry, "dakota", "unlisted", 1))
	if code != exitManagedFailed || strings.Join(reasonCodes(r), ",") != "config-image-invalid" {
		t.Errorf("unknown image: code %d, reasons %q", code, strings.Join(reasonCodes(r), ","))
	}
	r, code = assessConfig(t, ManagedPolicy{}, strings.Replace(bootstrapTry, `"try"`, `"switch-replace"`, 1))
	if code != exitManagedNotEligible || r.State != "blocked" || strings.Join(reasonCodes(r), ",") != "config-mode-unavailable" {
		t.Errorf("replace: code %d, reasons %q", code, strings.Join(reasonCodes(r), ","))
	}
	if _, code = assessConfig(t, ManagedPolicy{}, bootstrapTry, "--image", "dakota"); code != 2 {
		t.Errorf("--image with --config: code %d, want 2", code)
	}
}

func TestInstallDoesNotTakeAConfig(t *testing.T) {
	if code := headlessInstall([]string{"--config", "bootstrap.json"}); code != 2 {
		t.Fatalf("install --config: code %d, want 2", code)
	}
}
