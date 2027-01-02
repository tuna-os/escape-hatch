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
		"new schema":        {with(`"schemaVersion":1`, `"schemaVersion":3,"new":1`), "config-schema-unsupported"},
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
	d := bootstrapDeps(ManagedPolicy{})
	d.systemInfo = func() SystemInfo {
		return SystemInfo{IsUEFI: true, Is64Bit: true, SecureBootKnown: true, BitLockerOn: true, BitLockerState: "on"}
	}
	r, code = assessConfigWith(t, d, strings.Replace(bootstrapTry, `"try"`, `"switch-keep"`, 1))
	if code != exitManagedNotEligible || strings.Join(reasonCodes(r), ",") != reasonBitLockerUnsupported {
		t.Errorf("keep on BitLocker: code %d, reasons %q", code, strings.Join(reasonCodes(r), ","))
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

func TestAssessConfigMatch(t *testing.T) {
	// The computer of every case; edit changes what can be read.
	computer := func() computerIdentity {
		return computerIdentity{SerialNumber: "Serial-Secret-1", AssetTag: "Tag-Secret-1", Hostname: "LAB-07",
			MACAddresses: []string{"02:00:5E:00:00:01", "02:00:5E:00:00:02"}}
	}
	const mismatch, unreadable = "config-match-mismatch", "config-match-unreadable"
	for name, tc := range map[string]struct {
		match, reasons, outcomes string
		edit                     func(*computerIdentity)
	}{
		"serial":                  {match: `{"serialNumbers":["other","serial-secret-1"]}`, outcomes: "serialNumbers=match"},
		"asset tag":               {match: `{"assetTags":["TAG-SECRET-1"]}`, outcomes: "assetTags=match"},
		"hostname pattern":        {match: `{"hostnames":["lab-*"]}`, outcomes: "hostnames=match"},
		"only * is a wildcard":    {match: `{"hostnames":["lab-0?","lab.07","lab"]}`, reasons: mismatch, outcomes: "hostnames=mismatch"},
		"mac with - separators":   {match: `{"macAddresses":["02-00-5e-00-00-02"]}`, outcomes: "macAddresses=match"},
		"mismatch":                {match: `{"serialNumbers":["other"]}`, reasons: mismatch, outcomes: "serialNumbers=mismatch"},
		"every kind must match":   {match: `{"serialNumbers":["serial-secret-1"],"hostnames":["office-*"]}`, reasons: mismatch, outcomes: "serialNumbers=match,hostnames=mismatch"},
		"several kinds":           {match: `{"serialNumbers":["serial-secret-1"],"assetTags":["tag-secret-1"],"hostnames":["lab-07"],"macAddresses":["02:00:5e:00:00:01"]}`, outcomes: "serialNumbers=match,assetTags=match,hostnames=match,macAddresses=match"},
		"mismatch and unreadable": {match: `{"serialNumbers":["other"],"assetTags":["x"]}`, reasons: mismatch + "," + unreadable, outcomes: "serialNumbers=mismatch,assetTags=unreadable", edit: func(c *computerIdentity) { c.AssetTag = "" }},
		"unreadable": {match: `{"serialNumbers":["x"],"assetTags":["x"],"hostnames":["*"],"macAddresses":["x"]}`, reasons: unreadable,
			outcomes: "serialNumbers=unreadable,assetTags=unreadable,hostnames=unreadable,macAddresses=unreadable",
			edit:     func(c *computerIdentity) { *c = computerIdentity{} }},
		"placeholder":          {match: `{"serialNumbers":["To be filled by O.E.M."]}`, reasons: unreadable, outcomes: "serialNumbers=unreadable", edit: func(c *computerIdentity) { c.SerialNumber = "To Be Filled By O.E.M. " }},
		"default string":       {match: `{"assetTags":["Default string"]}`, reasons: unreadable, outcomes: "assetTags=unreadable", edit: func(c *computerIdentity) { c.AssetTag = "Default string" }},
		"system serial number": {match: `{"serialNumbers":["x"]}`, reasons: unreadable, outcomes: "serialNumbers=unreadable", edit: func(c *computerIdentity) { c.SerialNumber = "System Serial Number" }},
		"zeros":                {match: `{"serialNumbers":["0000-0000"]}`, reasons: unreadable, outcomes: "serialNumbers=unreadable", edit: func(c *computerIdentity) { c.SerialNumber = "0000-0000" }},
		"zero mac":             {match: `{"macAddresses":["00:00:00:00:00:00"]}`, reasons: unreadable, outcomes: "macAddresses=unreadable", edit: func(c *computerIdentity) { c.MACAddresses = []string{"00:00:00:00:00:00"} }},
	} {
		d := bootstrapDeps(ManagedPolicy{})
		d.identity = func(context.Context) computerIdentity {
			c := computer()
			if tc.edit != nil {
				tc.edit(&c)
			}
			return c
		}
		config := strings.Replace(bootstrapTry, `"schemaVersion":1`, `"schemaVersion":2,"match":`+tc.match, 1)
		r, code := assessConfigWith(t, d, config)
		want := exitManagedOK
		if tc.reasons != "" {
			want = exitManagedNotEligible
		}
		if got := strings.Join(reasonCodes(r), ","); code != want || got != tc.reasons || r.Plan == nil {
			t.Errorf("%s: code %d, reasons %q, want %d %q", name, code, got, want, tc.reasons)
			continue
		}
		var outcomes []string
		for _, m := range r.Plan.Match {
			outcomes = append(outcomes, m.Kind+"="+m.Outcome)
		}
		if got := strings.Join(outcomes, ","); got != tc.outcomes {
			t.Errorf("%s: outcomes %q, want %q", name, got, tc.outcomes)
		}
		// The report never names what identifies the computer.
		report, _ := json.Marshal([]any{r.Reasons, r.Plan.Match})
		for _, secret := range []string{"serial-secret", "tag-secret", "00:5e"} {
			if strings.Contains(strings.ToLower(string(report)), secret) {
				t.Errorf("%s: the report names %q: %s", name, secret, report)
			}
		}
	}
}

func TestAssessConfigMatchRequiredWhenUnattended(t *testing.T) {
	for name, tc := range map[string]struct{ match, code string }{
		"no match":      {``, "config-match-required"},
		"hostname only": {`"match":{"hostnames":["*"]},`, "config-match-required"},
		"serial":        {`"match":{"serialNumbers":["sn1"]},`, ""},
		"asset tag":     {`"match":{"assetTags":["at1"]},`, ""},
	} {
		d := bootstrapDeps(ManagedPolicy{})
		d.identity = func(context.Context) computerIdentity {
			return computerIdentity{SerialNumber: "sn1", AssetTag: "at1", Hostname: "pc"}
		}
		config := strings.Replace(bootstrapTry, `"schemaVersion":1,`, `"schemaVersion":2,"interaction":"unattended",`+tc.match, 1)
		r, _ := assessConfigWith(t, d, config)
		if got := strings.Join(reasonCodes(r), ","); got != tc.code || r.Plan == nil {
			t.Errorf("%s: reasons %q, want %q", name, got, tc.code)
		}
	}
}

// bootstrapDeps has no identity observation, so a call panics.
func TestAssessConfigReadsNoIdentityWithoutMatch(t *testing.T) {
	for _, config := range []string{bootstrapTry, strings.Replace(bootstrapTry, `"schemaVersion":1`, `"schemaVersion":2`, 1)} {
		if r, code := assessConfig(t, ManagedPolicy{}, config); code != exitManagedOK {
			t.Errorf("code %d, report %+v", code, r)
		}
	}
}

func TestBootstrapVersion2Example(t *testing.T) {
	data, err := os.ReadFile(bootstrapExamples + "-v2/fleet-match.json")
	if err != nil {
		t.Fatal(err)
	}
	d := bootstrapDeps(ManagedPolicy{})
	d.catalog = func() ([]Image, error) { return catalogForBrand(brandFS, "tunaos") }
	d.identity = func(context.Context) computerIdentity {
		return computerIdentity{SerialNumber: "EXAMPLE-SN-0002", Hostname: "LAB-12", MACAddresses: []string{"02:00:5E:00:00:02"}}
	}
	if r, code := assessConfigWith(t, d, string(data)); code != exitManagedOK {
		t.Fatalf("code %d, reasons %q", code, reasonCodes(r))
	}
}

// signedBootstrap writes bootstrapTry beside an optional signature and runs
// `assess --config` with a policy that has the key, if any.
func signedBootstrap(t *testing.T, config string, policy ManagedPolicy, sig func(path string)) (AssessReport, int) {
	t.Helper()
	path := filepath.Join(t.TempDir(), "bootstrap.json")
	if err := os.WriteFile(path, []byte(config), 0o600); err != nil {
		t.Fatal(err)
	}
	if sig != nil {
		sig(path + ".sig")
	}
	var stdout, stderr bytes.Buffer
	d := bootstrapDeps(policy)
	d.identity = func(context.Context) computerIdentity { return computerIdentity{SerialNumber: "sn1"} }
	code := runAssess([]string{"--config", path, "--json"}, d, &stdout, &stderr)
	var report AssessReport
	if err := json.Unmarshal(stdout.Bytes(), &report); err != nil {
		t.Fatalf("%v: %s / %s", err, stdout.String(), stderr.String())
	}
	return report, code
}

func TestAssessConfigSignature(t *testing.T) {
	pub, priv, err := ed25519.GenerateKey(nil)
	if err != nil {
		t.Fatal(err)
	}
	_, other, _ := ed25519.GenerateKey(nil)
	keyed := ManagedPolicy{BootstrapPublicKey: hex.EncodeToString(pub)}
	write := func(sig []byte) func(string) {
		return func(path string) {
			if err := os.WriteFile(path, sig, 0o600); err != nil {
				t.Fatal(err)
			}
		}
	}
	good := ed25519.Sign(priv, []byte(bootstrapTry))
	changed := append([]byte(nil), good...)
	changed[0] ^= 1
	unattended := strings.Replace(bootstrapTry, `"schemaVersion":1,`, `"schemaVersion":2,"interaction":"unattended","match":{"serialNumbers":["sn1"]},`, 1)

	for name, tc := range map[string]struct {
		config    string
		policy    ManagedPolicy
		sig       func(string)
		signature string
		refused   bool
	}{
		"verified":          {bootstrapTry, keyed, write(good), signatureVerified, false},
		"no sig file":       {bootstrapTry, keyed, nil, signatureNone, false},
		"no sig, no key":    {bootstrapTry, ManagedPolicy{}, nil, signatureNone, false},
		"sig without key":   {bootstrapTry, ManagedPolicy{}, write(good), signatureNoKey, false},
		"malformed key":     {bootstrapTry, ManagedPolicy{Invalid: []string{"BootstrapPublicKey"}}, write(good), signatureNoKey, false},
		"changed file":      {bootstrapTry + "\n", keyed, write(good), "", true},
		"changed signature": {bootstrapTry, keyed, write(changed), "", true},
		"short signature":   {bootstrapTry, keyed, write(good[:63]), "", true},
		"long signature":    {bootstrapTry, keyed, write(append(append([]byte(nil), good...), 0)), "", true},
		"empty signature":   {bootstrapTry, keyed, write(nil), "", true},
		"other key":         {bootstrapTry, keyed, write(ed25519.Sign(other, []byte(bootstrapTry))), "", true},
		"unreadable sig": {bootstrapTry, keyed, func(path string) {
			if err := os.Mkdir(path, 0o700); err != nil {
				t.Fatal(err)
			}
		}, "", true},
		"dangling sig link": {bootstrapTry, keyed, func(path string) {
			if err := os.Symlink(filepath.Join(filepath.Dir(path), "missing"), path); err != nil {
				t.Skipf("no symlinks here: %v", err)
			}
		}, "", true},
		"dangling sig link, no key": {bootstrapTry, ManagedPolicy{}, func(path string) {
			if err := os.Symlink(filepath.Join(filepath.Dir(path), "missing"), path); err != nil {
				t.Skipf("no symlinks here: %v", err)
			}
		}, signatureNoKey, false},
	} {
		r, code := signedBootstrap(t, tc.config, tc.policy, tc.sig)
		if tc.refused {
			if code != exitManagedFailed || r.Plan != nil || strings.Join(reasonCodes(r), ",") != reasonConfigSignatureInvalid {
				t.Errorf("%s: code %d, report %+v", name, code, r)
			}
			continue
		}
		if code != exitManagedOK || r.Plan == nil || r.Plan.Signature != tc.signature ||
			r.Plan.Signed != (tc.signature == signatureVerified) {
			t.Errorf("%s: code %d, report %+v", name, code, r)
		}
	}

	// The interaction of an unsigned file is confirm-each; a verified one keeps it.
	// The match rule still reads the file's own interaction.
	for name, tc := range map[string]struct {
		sig  func(string)
		want string
	}{
		"verified": {write(ed25519.Sign(priv, []byte(unattended))), "unattended"},
		"none":     {nil, "confirm-each"},
		"no key":   {write(good), "confirm-each"},
	} {
		policy := keyed
		if name == "no key" {
			policy = ManagedPolicy{}
		}
		r, _ := signedBootstrap(t, unattended, policy, tc.sig)
		if r.Plan == nil || r.Plan.Interaction != tc.want {
			t.Errorf("%s: plan %+v", name, r.Plan)
		}
	}
	noMatch := strings.Replace(unattended, `"match":{"serialNumbers":["sn1"]},`, "", 1)
	if r, _ := signedBootstrap(t, noMatch, ManagedPolicy{}, nil); r.Plan == nil ||
		r.Plan.Interaction != "confirm-each" || strings.Join(reasonCodes(r), ",") != reasonConfigMatchRequired {
		t.Errorf("unsigned unattended without match: %+v", r)
	}
}

func TestAssessConfigSignatureNotReadWithoutKey(t *testing.T) {
	reads := 0
	orig := readSignatureFile
	readSignatureFile = func(path string) ([]byte, error) { reads++; return orig(path) }
	t.Cleanup(func() { readSignatureFile = orig })
	sig := func(path string) {
		if err := os.WriteFile(path, []byte("x"), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	for name, policy := range map[string]ManagedPolicy{
		"no key":        {},
		"invalid key":   {Invalid: []string{"BootstrapPublicKey"}},
		"short hex key": {BootstrapPublicKey: "abcd"},
	} {
		r, _ := signedBootstrap(t, bootstrapTry, policy, sig)
		if r.Plan == nil || r.Plan.Signature != signatureNoKey || reads != 0 {
			t.Errorf("%s: reads %d, plan %+v", name, reads, r.Plan)
		}
	}
}

func TestAssessConfigSignatureNeedsReadablePolicy(t *testing.T) {
	d := bootstrapDeps(ManagedPolicy{})
	d.policy = func() (ManagedPolicy, error) { return ManagedPolicy{}, errors.New("denied") }
	path := filepath.Join(t.TempDir(), "bootstrap.json")
	for _, name := range []string{path, path + ".sig"} {
		if err := os.WriteFile(name, []byte(bootstrapTry), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	var stdout, stderr bytes.Buffer
	if code := runAssess([]string{"--config", path, "--json"}, d, &stdout, &stderr); code != exitManagedFailed ||
		!strings.Contains(stdout.String(), reasonPolicyUnreadable) {
		t.Fatalf("code %d: %s", code, stdout.String())
	}
}

func TestParseBootstrapPublicKeyPolicy(t *testing.T) {
	good := strings.Repeat("Ab", 32)
	for name, tc := range map[string]struct {
		value   rawPolicyValue
		want    string
		invalid bool
	}{
		"hex":        {sz(good), strings.ToLower(good), false},
		"short":      {sz(good[:62]), "", true},
		"not hex":    {sz(strings.Repeat("zz", 32)), "", true},
		"wrong type": {dword(1), "", true},
		"empty":      {sz(""), "", true},
	} {
		m := parseManagedPolicy("wootc", rawPolicyKey{Values: map[string]rawPolicyValue{"bootstrappublickey": tc.value}}, true)
		if m.BootstrapPublicKey != tc.want || (len(m.Invalid) == 1) != tc.invalid {
			t.Errorf("%s: %+v", name, m)
		}
	}
}
