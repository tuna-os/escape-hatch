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
		"null document":     {`null`, "config-not-json"},
		"two documents":     {base + base, "config-not-json"},
		"key in other case": {with(`"mode"`, `"Mode"`), "config-unknown-key"},
		"duplicate key":     {with(`"mode":"try"`, `"mode":"try","mode":"switch-replace"`), "config-duplicate-key"},
		"new schema":        {with(`"schemaVersion":1`, `"schemaVersion":2,"new":1`), "config-schema-unsupported"},
		"no schema version": {with(`"schemaVersion":1,`, ``), "config-schema-unsupported"},
	} {
		_, code, err := parseBootstrapConfig([]byte(tc.config))
		if err == nil || code != tc.code {
			t.Errorf("%s: code %q (%v), want %q", name, code, err, tc.code)
		}
	}
	// The schema tests read the same files.
	data, err := os.ReadFile(bootstrapExamples + "-invalid.json")
	if err != nil {
		t.Fatal(err)
	}
	var shared []struct {
		Name, Code string
		Config     json.RawMessage
	}
	if err := json.Unmarshal(data, &shared); err != nil || len(shared) == 0 {
		t.Fatalf("%d cases: %v", len(shared), err)
	}
	for _, tc := range shared {
		_, code, err := parseBootstrapConfig(tc.Config)
		if err == nil || code != tc.Code {
			t.Errorf("%s: code %q (%v), want %q", tc.Name, code, err, tc.Code)
		}
	}
}

// A JSON Schema integer can have a zero fraction.
func TestBootstrapIntegersAsInTheSchema(t *testing.T) {
	c, code, err := parseBootstrapConfig([]byte(`{"schemaVersion":1.0,"image":"dakota","mode":"try","diskSizeGB":64.0,"account":{"username":"alice","hostname":""}}`))
	if err != nil {
		t.Fatalf("%s: %v", code, err)
	}
	if c.SchemaVersion != 1 || c.DiskSizeGB != 64 {
		t.Fatalf("config %+v", c)
	}
}

// assessConfig runs `assess --config` on a computer that can migrate. Every
// step that changes a computer fails the test.
func assessConfig(t *testing.T, policy ManagedPolicy, config string, args ...string) (AssessReport, int) {
	t.Helper()
	return assessConfigWith(t, bootstrapDeps(policy), config, args...)
}

func bootstrapDeps(policy ManagedPolicy) managedDeps {
	return managedDeps{
		policy: func() (ManagedPolicy, error) { return policy, nil },
		catalog: func() ([]Image, error) {
			return []Image{{ID: "dakota", ImageRef: "ghcr.io/x/dakota:latest"}}, nil
		},
		// A beta installer: custom images are offered.
		support: func() SupportPolicy {
			return policy.applySupport(SupportPolicy{Channel: "beta", BitLockerSupported: true, CustomImageAllowed: true})
		},
		systemInfo: func() SystemInfo {
			return SystemInfo{IsUEFI: true, Is64Bit: true, SecureBootKnown: true, BitLockerState: "off"}
		},
		account:    func() (string, error) { return "", nil },
		checkSpace: func(context.Context, InstallConfig) error { return nil },
		run:        nil, // nil: a call panics
		reboot:     nil,
	}
}

func assessConfigWith(t *testing.T, d managedDeps, config string, args ...string) (AssessReport, int) {
	t.Helper()
	path := filepath.Join(t.TempDir(), "bootstrap.json")
	if err := os.WriteFile(path, []byte(config), 0o600); err != nil {
		t.Fatal(err)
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

// A plan must not say eligible for an image that an install refuses.
func TestAssessConfigRunsTheInstallImageGates(t *testing.T) {
	const digest = "@sha256:0000000000000000000000000000000000000000000000000000000000000000"
	alpha := func() SupportPolicy { return SupportPolicy{Channel: "alpha"} }
	for name, tc := range map[string]struct {
		image, signedBy string
		support         func() SupportPolicy
		code, signer    string
	}{
		"catalog image":               {image: "dakota"},
		"default signer":              {image: "ghcr.io/o/n:latest", signer: "o/n"},
		"named signer":                {image: "quay.io/o/n:latest", signedBy: "o/n", signer: "o/n"},
		"custom images not offered":   {image: "ghcr.io/o/n:latest", signedBy: "o/n", support: alpha, code: "config-custom-image-refused"},
		"default signer, not offered": {image: "ghcr.io/o/n:latest", support: alpha, code: "config-custom-image-refused"},
		"signer for a catalog image":  {image: "dakota", signedBy: "o/n", support: alpha, code: "config-custom-image-refused"},
		"digest with a signer":        {image: "ghcr.io/o/n" + digest, signedBy: "o/n", code: "config-custom-image-refused"},
		"digest without a signer":     {image: "ghcr.io/o/n" + digest, code: "config-signer-required"},
		"other host, no signer":       {image: "quay.io/o/n:latest", code: "config-signer-required"},
		"longer path, no signer":      {image: "ghcr.io/o/n/m:latest", code: "config-signer-required"},
		"no tag, no signer":           {image: "ghcr.io/o/n", code: "config-signer-required"},
		"host the helper refuses":     {image: "registry.example.org:5000/o/n:latest", signedBy: "o/n", code: "config-custom-image-refused"},
		"path the helper refuses":     {image: "ghcr.io/n:latest", signedBy: "o/n", code: "config-custom-image-refused"},
	} {
		d := bootstrapDeps(ManagedPolicy{})
		if tc.support != nil {
			d.support = tc.support
		}
		config := strings.Replace(bootstrapTry, "dakota", tc.image, 1)
		if tc.signedBy != "" {
			config = strings.Replace(config, `"mode"`, `"signedBy":"`+tc.signedBy+`","mode"`, 1)
		}
		r, code := assessConfigWith(t, d, config)
		want := exitManagedOK
		if tc.code != "" {
			want = exitManagedNotEligible
		}
		if code != want || strings.Join(reasonCodes(r), ",") != tc.code {
			t.Errorf("%s: code %d, reasons %q, want %d %q", name, code, strings.Join(reasonCodes(r), ","), want, tc.code)
		}
		if tc.code == "" && (r.Plan == nil || r.Plan.SignedBy != tc.signer) {
			t.Errorf("%s: plan %+v, want signer %q", name, r.Plan, tc.signer)
		}
	}
}

// Every published example must be a file that this release can install,
// except for the mode that it does not have.
func TestBootstrapExamplesPassTheInstallGates(t *testing.T) {
	for name, want := range map[string]string{
		"side-by-side-keep": "", "replace": "config-mode-unavailable", "unattended-fleet": "", "pxe-delivered": "",
	} {
		data, err := os.ReadFile(filepath.Join(bootstrapExamples, name+".json"))
		if err != nil {
			t.Fatal(err)
		}
		d := bootstrapDeps(ManagedPolicy{})
		d.catalog = func() ([]Image, error) { return catalogForBrand(brandFS, "tunaos") }
		r, _ := assessConfigWith(t, d, string(data))
		if got := strings.Join(reasonCodes(r), ","); got != want {
			t.Errorf("%s: reasons %q, want %q", name, got, want)
		}
	}
}

func TestBootstrapExampleModes(t *testing.T) {
	data, err := os.ReadFile(filepath.Join(bootstrapExamples, "side-by-side-keep.json"))
	if err != nil {
		t.Fatal(err)
	}
	if c, code, err := parseBootstrapConfig(data); err != nil || c.Mode != modeSwitchKeep {
		t.Fatalf("side-by-side-keep: mode %q (%s, %v)", c.Mode, code, err)
	}
}

func TestAssessConfigTextShowsTheSigner(t *testing.T) {
	path := filepath.Join(t.TempDir(), "bootstrap.json")
	config := `{"schemaVersion":1,"image":"ghcr.io/o/n:latest","signedBy":"the-org/the-repo@release","mode":"try","account":{"username":"alice"}}`
	if err := os.WriteFile(path, []byte(config), 0o600); err != nil {
		t.Fatal(err)
	}
	var stdout, stderr bytes.Buffer
	code := runAssess([]string{"--config", path}, bootstrapDeps(ManagedPolicy{}), &stdout, &stderr)
	if code != exitManagedOK || !strings.Contains(stdout.String(), "the-org/the-repo@release") {
		t.Fatalf("code %d: %s%s", code, stdout.String(), stderr.String())
	}
}

func TestAssessEmptyConfigPath(t *testing.T) {
	for name, tc := range map[string]struct {
		args []string
		code int
	}{
		"empty path":             {[]string{"--config", ""}, exitManagedFailed},
		"empty path with equals": {[]string{"--config="}, exitManagedFailed},
		"empty path and image":   {[]string{"--config", "", "--image", "dakota"}, 2},
		"config and empty image": {[]string{"--config", "x.json", "--image", ""}, 2},
	} {
		var stdout, stderr bytes.Buffer
		if code := runAssess(tc.args, bootstrapDeps(ManagedPolicy{}), &stdout, &stderr); code != tc.code {
			t.Errorf("%s: code %d, want %d: %s", name, code, tc.code, stdout.String())
		}
	}
}

func TestInstallDoesNotTakeAConfig(t *testing.T) {
	if code := headlessInstall([]string{"--config", "bootstrap.json"}); code != 2 {
		t.Fatalf("install --config: code %d, want 2", code)
	}
}
