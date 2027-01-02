package main

import (
	"bytes"
	"context"
	"crypto/ed25519"
	"encoding/hex"
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

type installConfigRun struct {
	runs    []InstallConfig
	reboots int
}

// configInstallDeps is a computer that can migrate, with the engine and the
// restart recorded.
func configInstallDeps(policy ManagedPolicy, stdin string, rec *installConfigRun) managedDeps {
	d := bootstrapDeps(policy)
	d.identity = func(context.Context) computerIdentity { return computerIdentity{SerialNumber: "sn1"} }
	d.stdin = strings.NewReader(stdin)
	d.run = func(_ context.Context, cfg InstallConfig, _ func(ProgressEvent)) error {
		rec.runs = append(rec.runs, cfg)
		return nil
	}
	d.reboot = func() error { rec.reboots++; return nil }
	return d
}

func writeConfig(t *testing.T, config string) string {
	t.Helper()
	path := filepath.Join(t.TempDir(), "bootstrap.json")
	if err := os.WriteFile(path, []byte(config), 0o600); err != nil {
		t.Fatal(err)
	}
	return path
}

func installWithConfig(t *testing.T, d managedDeps, config string, noReboot bool) (ManagedInstallResult, int, string) {
	t.Helper()
	var stdout, stderr bytes.Buffer
	code := runInstallConfig(d, installConfigOptions{path: writeConfig(t, config), noReboot: noReboot, json: true}, &stdout, &stderr)
	var r ManagedInstallResult
	if err := json.Unmarshal(stdout.Bytes(), &r); err != nil {
		t.Fatalf("%v: %s / %s", err, stdout.String(), stderr.String())
	}
	return r, code, stderr.String()
}

func TestInstallConfigRefusesOtherFlags(t *testing.T) {
	for name, tc := range map[string]struct {
		args   []string
		reason string
	}{
		"managed":        {[]string{"--managed"}, "policy-flag-override"},
		"image":          {[]string{"--image", "dakota"}, "policy-flag-override"},
		"username":       {[]string{"--username", "bob"}, "policy-flag-override"},
		"switch-keep":    {[]string{"--switch-keep"}, "policy-flag-override"},
		"flatpaks":       {[]string{"--flatpaks", "a.b"}, "policy-flag-override"},
		"password":       {[]string{"--password", "x"}, "password-flag-refused"},
		"password-stdin": {[]string{"--password-stdin"}, "password-flag-refused"},
	} {
		set := map[string]bool{"config": true}
		for _, a := range tc.args {
			if strings.HasPrefix(a, "--") {
				set[strings.TrimPrefix(a, "--")] = true
			}
		}
		var stdout, stderr bytes.Buffer
		code, refused := refuseConfigFlags(set, true, &stdout, &stderr)
		var r ManagedInstallResult
		_ = json.Unmarshal(stdout.Bytes(), &r)
		if !refused || code != 2 || r.ReasonCode != tc.reason {
			t.Errorf("%s: refused %v, code %d, reason %q, want %q", name, refused, code, r.ReasonCode, tc.reason)
		}
		if strings.Contains(r.NextAction, "--managed") || strings.Contains(r.NextAction, "--password-stdin") {
			t.Errorf("%s: nextAction %q sends the caller to --managed", name, r.NextAction)
		}
	}
	if _, refused := refuseConfigFlags(map[string]bool{"config": true, "no-reboot": true, "json": true}, false, nil, nil); refused {
		t.Error("-no-reboot and -json must be allowed")
	}
}

func TestInstallConfigHeadlessRefusesFlagBeforeReading(t *testing.T) {
	saved := headlessManagedDeps
	t.Cleanup(func() { headlessManagedDeps = saved })
	headlessManagedDeps = func() managedDeps { t.Fatal("deps used before the flags were checked"); return managedDeps{} }
	if code := headlessInstall([]string{"--config", "missing.json", "--password", "x"}); code != 2 {
		t.Fatalf("code %d, want 2", code)
	}
}

func TestInstallConfigHeadlessRefusesStrayArguments(t *testing.T) {
	saved := headlessManagedDeps
	t.Cleanup(func() { headlessManagedDeps = saved })
	headlessManagedDeps = func() managedDeps { t.Fatal("deps used before the arguments were checked"); return managedDeps{} }
	for _, args := range [][]string{
		{"--config", "bootstrap.json", "--no-reboot", "false"},
		{"--config", "bootstrap.json", "stray", "--password", "x"},
	} {
		if code := headlessInstall(args); code != 2 {
			t.Errorf("%v: code %d, want 2", args, code)
		}
	}
}

func TestConfigBlockedResultNeverPointsAtManaged(t *testing.T) {
	for _, code := range []string{"policy-flag-override", "password-flag-refused", reasonPolicyDiskSize,
		reasonConfigModeUnavailable, reasonConfigInteractionUnavailable, reasonConfirmationDeclined, reasonPasswordMissing,
		"policy-password-missing", "policy-managed-image-missing"} {
		r := configBlockedResult(code)
		if r.ReasonCode != code || r.State != "blocked" || r.NextAction == "" ||
			strings.Contains(r.NextAction, "--managed") || strings.Contains(r.NextAction, "--password-stdin") ||
			strings.Contains(r.NextAction, "from the command") {
			t.Errorf("%s: %+v", code, r)
		}
	}
}

func TestInstallConfigUnsignedUnattendedPromptsInsteadOfRefusing(t *testing.T) {
	pub, _, _ := ed25519.GenerateKey(nil)
	config := strings.Replace(strings.Replace(bootstrapTry, `"schemaVersion":1`, `"schemaVersion":2`, 1), `"mode"`,
		`"interaction":"unattended","match":{"serialNumbers":["sn1"]},"mode"`, 1)
	for name, policy := range map[string]ManagedPolicy{
		"no-sig-file": {},
		"no-key":      {BootstrapPublicKey: ""},
		"keyed":       {BootstrapPublicKey: hex.EncodeToString(pub)},
	} {
		var rec installConfigRun
		r, code, _ := installWithConfig(t, configInstallDeps(policy, "yes\nsecret\n", &rec), config, true)
		if code != exitManagedOK || r.State != "armed" || len(rec.runs) != 1 {
			t.Errorf("%s: code %d state %q runs %d reason %q", name, code, r.State, len(rec.runs), r.ReasonCode)
		}
		rec = installConfigRun{}
		if _, code, _ := installWithConfig(t, configInstallDeps(policy, "", &rec), config, true); code == exitManagedOK || len(rec.runs) != 0 {
			t.Errorf("%s: an unsigned file ran without a confirmation", name)
		}
	}
}

func TestInstallConfigPlainOutput(t *testing.T) {
	var rec installConfigRun
	var stdout, stderr bytes.Buffer
	d := configInstallDeps(ManagedPolicy{}, "yes\nsecret\n", &rec)
	code := runInstallConfig(d, installConfigOptions{path: writeConfig(t, bootstrapTry), noReboot: true}, &stdout, &stderr)
	if code != exitManagedOK || len(rec.runs) != 1 {
		t.Fatalf("code %d, runs %d: %s", code, len(rec.runs), stderr.String())
	}
	if !strings.Contains(stdout.String(), "armed") || strings.Contains(stdout.String(), "secret") || strings.Contains(stderr.String(), "secret") {
		t.Fatalf("stdout %q, stderr %q", stdout.String(), stderr.String())
	}
	if json.Valid(stdout.Bytes()) {
		t.Fatal("plain output is not JSON")
	}

	rec = installConfigRun{}
	stdout.Reset()
	stderr.Reset()
	d = configInstallDeps(ManagedPolicy{}, "no\n", &rec)
	code = runInstallConfig(d, installConfigOptions{path: writeConfig(t, bootstrapTry), noReboot: true}, &stdout, &stderr)
	if code == exitManagedOK || len(rec.runs) != 0 || stderr.Len() == 0 {
		t.Fatalf("code %d, runs %d, stderr %q", code, len(rec.runs), stderr.String())
	}
}

func TestInstallConfigRefusalsNeverRun(t *testing.T) {
	pub, priv, _ := ed25519.GenerateKey(nil)
	keyed := ManagedPolicy{BootstrapPublicKey: hex.EncodeToString(pub)}
	signedTry := func(config string) (string, string) {
		path := writeConfig(t, config)
		if err := os.WriteFile(path+".sig", ed25519.Sign(priv, []byte(config)), 0o600); err != nil {
			t.Fatal(err)
		}
		return path, config
	}
	v2 := func(extra string) string {
		return strings.Replace(strings.Replace(bootstrapTry, `"schemaVersion":1`, `"schemaVersion":2`, 1), `"mode"`, extra+`"mode"`, 1)
	}
	cases := []struct {
		name   string
		policy ManagedPolicy
		config string
		signed bool
		edit   func(*managedDeps)
		code   int
		reason string
	}{
		{"not-json", ManagedPolicy{}, "mode: try", false, nil, exitManagedFailed, reasonConfigNotJSON},
		{"migrate-disabled", ManagedPolicy{DisableMigrate: true}, bootstrapTry, false, nil, exitManagedPolicy, reasonPolicyMigrateDisabled},
		{"image-not-allowed", ManagedPolicy{AllowedImages: []string{"bluefin"}}, bootstrapTry, false, nil, exitManagedPolicy, reasonPolicyImageNotAllowed},
		{"keep-bitlocker", ManagedPolicy{}, bootstrapKeep, false, func(d *managedDeps) {
			d.systemInfo = func() SystemInfo {
				return SystemInfo{IsUEFI: true, Is64Bit: true, SecureBootKnown: true, BitLockerOn: true, BitLockerState: "on"}
			}
		}, exitManagedNotEligible, reasonBitLockerUnsupported},
		{"keep-unattended", keyed, strings.Replace(v2(`"interaction":"unattended","match":{"serialNumbers":["sn1"]},`), `"try"`, `"switch-keep"`, 1), true, nil, exitManagedNotEligible, reasonConfigInteractionUnavailable},
		{"keep-confirm-once", keyed, strings.Replace(v2(`"interaction":"confirm-once",`), `"try"`, `"switch-keep"`, 1), true, nil, exitManagedNotEligible, reasonConfigInteractionUnavailable},
		{"switch-replace", ManagedPolicy{}, strings.Replace(bootstrapTry, `"try"`, `"switch-replace"`, 1), false, nil, exitManagedNotEligible, reasonConfigModeUnavailable},
		{"verified-unattended", keyed, v2(`"interaction":"unattended","match":{"serialNumbers":["sn1"]},`), true, nil, exitManagedNotEligible, reasonConfigInteractionUnavailable},
		{"verified-confirm-once", keyed, v2(`"interaction":"confirm-once",`), true, nil, exitManagedNotEligible, reasonConfigInteractionUnavailable},
		{"match-refused", ManagedPolicy{}, v2(`"match":{"serialNumbers":["other"]},`), false, nil, exitManagedNotEligible, ""},
		{"machine-not-eligible", ManagedPolicy{}, bootstrapTry, false, func(d *managedDeps) {
			d.systemInfo = func() SystemInfo { return SystemInfo{IsUEFI: false, Is64Bit: true, BitLockerState: "off"} }
		}, exitManagedNotEligible, reasonFirmwareNotUEFI},
	}
	for _, tc := range cases {
		var rec installConfigRun
		d := configInstallDeps(tc.policy, "yes\nyes\nsecret\nyes\n", &rec)
		if tc.edit != nil {
			tc.edit(&d)
		}
		path := writeConfig(t, tc.config)
		if tc.signed {
			path, _ = signedTry(tc.config)
		}
		var stdout, stderr bytes.Buffer
		code := runInstallConfig(d, installConfigOptions{path: path, noReboot: true, json: true}, &stdout, &stderr)
		var r ManagedInstallResult
		_ = json.Unmarshal(stdout.Bytes(), &r)
		if code != tc.code || (tc.reason != "" && r.ReasonCode != tc.reason) {
			t.Errorf("%s: code %d reason %q, want %d %q", tc.name, code, r.ReasonCode, tc.code, tc.reason)
		}
		if strings.Contains(r.NextAction, "--managed") || strings.Contains(r.NextAction, "--password-stdin") {
			t.Errorf("%s: nextAction %q", tc.name, r.NextAction)
		}
		if len(rec.runs) != 0 || rec.reboots != 0 {
			t.Errorf("%s: the install ran", tc.name)
		}
	}
}

func TestInstallConfigDeclinesWithoutRunning(t *testing.T) {
	for name, stdin := range map[string]string{"no": "no\n", "eof": "", "blank": "\n", "empty-password": "yes\n\n", "password-eof": "yes\n"} {
		var rec installConfigRun
		r, code, _ := installWithConfig(t, configInstallDeps(ManagedPolicy{}, stdin, &rec), bootstrapTry, true)
		if code == exitManagedOK || r.State == "armed" || len(rec.runs) != 0 {
			t.Errorf("%s: code %d state %q runs %d", name, code, r.State, len(rec.runs))
		}
	}
}

func TestInstallConfigRequiredBackupNeedsItsOwnYes(t *testing.T) {
	required := strings.Replace(bootstrapTry, `"mode"`, `"backup":"required","mode"`, 1)
	var rec installConfigRun
	if _, code, _ := installWithConfig(t, configInstallDeps(ManagedPolicy{}, "yes\nno\nsecret\n", &rec), required, true); code == exitManagedOK || len(rec.runs) != 0 {
		t.Fatalf("code %d, runs %d", code, len(rec.runs))
	}
	rec = installConfigRun{}
	if _, code, _ := installWithConfig(t, configInstallDeps(ManagedPolicy{}, "yes\nyes\nsecret\n", &rec), required, true); code != exitManagedOK || len(rec.runs) != 1 {
		t.Fatalf("code %d, runs %d", code, len(rec.runs))
	}
}

func TestInstallConfigTry(t *testing.T) {
	var rec installConfigRun
	r, code, stderr := installWithConfig(t, configInstallDeps(ManagedPolicy{}, "yes\nhunter2\r\n", &rec), bootstrapTry, true)
	if code != exitManagedOK || r.State != "armed" || len(rec.runs) != 1 || rec.reboots != 0 {
		t.Fatalf("code %d state %q runs %d reboots %d: %s", code, r.State, len(rec.runs), rec.reboots, stderr)
	}
	c := rec.runs[0]
	if c.ImageRef != "ghcr.io/x/dakota:latest" || c.Username != "alice" || c.Password != "hunter2" || c.DiskSizeGB != 64 ||
		c.SwitchKeep || c.ReplaceWindows || c.Bootloader != "auto" || c.Encryption != "none" || c.Flatpaks == nil || len(c.Flatpaks) != 0 {
		t.Fatalf("config %+v", c)
	}
	if strings.Contains(stderr, "hunter2") {
		t.Fatal("the password was printed")
	}
}

const bootstrapKeep = `{"schemaVersion":1,"image":"dakota","mode":"switch-keep","diskSizeGB":64,"account":{"username":"alice"}}`

func TestInstallConfigSwitchKeep(t *testing.T) {
	var rec installConfigRun
	r, code, stderr := installWithConfig(t, configInstallDeps(ManagedPolicy{}, "yes\nhunter2\n", &rec), bootstrapKeep, true)
	if code != exitManagedOK || r.State != "armed" || len(rec.runs) != 1 {
		t.Fatalf("code %d state %q runs %d: %s", code, r.State, len(rec.runs), stderr)
	}
	if c := rec.runs[0]; !c.SwitchKeep || c.ReplaceWindows || c.Bootloader != "auto" || c.Encryption != "none" {
		t.Fatalf("config %+v", c)
	}
}

func TestInstallConfigBadSignatureIsRefusedBeforeAnyPrompt(t *testing.T) {
	// A bad signature with a key in the policy is refused before any prompt.
	pub, _, _ := ed25519.GenerateKey(nil)
	path := writeConfig(t, bootstrapTry)
	if err := os.WriteFile(path+".sig", make([]byte, ed25519.SignatureSize), 0o600); err != nil {
		t.Fatal(err)
	}
	var rec installConfigRun
	d := configInstallDeps(ManagedPolicy{BootstrapPublicKey: hex.EncodeToString(pub)}, "yes\nsecret\n", &rec)
	var stdout, stderr bytes.Buffer
	if code := runInstallConfig(d, installConfigOptions{path: path, noReboot: true, json: true}, &stdout, &stderr); code != exitManagedFailed || len(rec.runs) != 0 {
		t.Fatalf("code %d, runs %d", code, len(rec.runs))
	}
}

func TestInstallConfigRebootNeedsConfirmation(t *testing.T) {
	for name, tc := range map[string]struct {
		stdin   string
		reboots int
		state   string
	}{
		"confirmed": {"yes\nsecret\nyes\n", 1, "rebooting"},
		"declined":  {"yes\nsecret\nno\n", 0, "armed"},
		"eof":       {"yes\nsecret\n", 0, "armed"},
	} {
		var rec installConfigRun
		r, code, _ := installWithConfig(t, configInstallDeps(ManagedPolicy{}, tc.stdin, &rec), bootstrapTry, false)
		if code != exitManagedOK || r.State != tc.state || rec.reboots != tc.reboots || len(rec.runs) != 1 {
			t.Errorf("%s: code %d state %q reboots %d", name, code, r.State, rec.reboots)
		}
	}
}

func TestInstallConfigEngineFailure(t *testing.T) {
	var rec installConfigRun
	d := configInstallDeps(ManagedPolicy{}, "yes\nsecret\nyes\n", &rec)
	d.run = func(context.Context, InstallConfig, func(ProgressEvent)) error { return errors.New("boom") }
	r, code, _ := installWithConfig(t, d, bootstrapTry, false)
	if code != exitManagedFailed || r.State != "failed" || rec.reboots != 0 {
		t.Fatalf("code %d state %q reboots %d", code, r.State, rec.reboots)
	}
}
