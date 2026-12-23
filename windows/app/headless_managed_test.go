package main

// Tests for `assess` and `install --managed` (headless_managed.go). No case
// reaches the install engine or a reboot unless the stub records it.

import (
	"context"
	"encoding/json"
	"errors"
	"reflect"
	"strings"
	"testing"
)

type managedProbe struct {
	ran      []InstallConfig
	rebooted int
}

// eligibleDeps is a computer that may migrate, under the given policy.
func eligibleDeps(m ManagedPolicy, probe *managedProbe) managedDeps {
	return managedDeps{
		policy:  func() (ManagedPolicy, error) { return m, nil },
		catalog: func() ([]Image, error) { return policyTestCatalog, nil },
		support: func() SupportPolicy { return SupportPolicy{BitLockerSupported: false} },
		systemInfo: func() SystemInfo {
			return SystemInfo{IsUEFI: true, Is64Bit: true, BitLockerState: "off", OSVersion: "Windows 10.0.26100"}
		},
		account:      func() (string, error) { return "", nil },
		checkSpace:   func(context.Context, InstallConfig) error { return nil },
		stdin:        strings.NewReader(""),
		passwordFile: func(string) (string, error) { return "", errors.New("no password file in this test") },
		run: func(_ context.Context, cfg InstallConfig, emit func(ProgressEvent)) error {
			probe.ran = append(probe.ran, cfg)
			emit(ProgressEvent{Message: "armed", Percent: 100})
			return nil
		},
		reboot: func() error { probe.rebooted++; return nil },
	}
}

func runAssessJSON(t *testing.T, d managedDeps, args ...string) (AssessReport, int) {
	t.Helper()
	var out, errOut strings.Builder
	code := runAssess(append([]string{"--json"}, args...), d, &out, &errOut)
	var report AssessReport
	if err := json.Unmarshal([]byte(out.String()), &report); err != nil {
		t.Fatalf("stdout is not one JSON object: %q (%v)", out.String(), err)
	}
	if strings.Count(strings.TrimSpace(out.String()), "\n") != 0 {
		t.Fatalf("stdout holds more than one line: %q", out.String())
	}
	return report, code
}

func reasonCodes(r AssessReport) []string {
	var codes []string
	for _, reason := range r.Reasons {
		codes = append(codes, reason.Code)
	}
	return codes
}

func TestAssessEligibleExitsZeroWithContractJSON(t *testing.T) {
	probe := &managedProbe{}
	m := ManagedPolicy{Present: true, AllowedImages: []string{"dakota"}, Invalid: []string{},
		ManagedInstall: ManagedInstallPolicy{Enabled: true, Image: "dakota", PasswordFile: `C:\pw.txt`, RebootPolicy: "defer"}}
	var out, errOut strings.Builder
	if code := runAssess([]string{"--json"}, eligibleDeps(m, probe), &out, &errOut); code != exitManagedOK {
		t.Fatalf("exit = %d, stdout %s", code, out.String())
	}
	var raw map[string]json.RawMessage
	if err := json.Unmarshal([]byte(out.String()), &raw); err != nil {
		t.Fatal(err)
	}
	for _, key := range []string{"schemaVersion", "state", "image", "reasons", "policy", "system"} {
		if _, ok := raw[key]; !ok {
			t.Errorf("assess JSON lacks %q: %s", key, out.String())
		}
	}
	if string(raw["state"]) != `"eligible"` || string(raw["image"]) != `"dakota"` || string(raw["reasons"]) != `[]` {
		t.Fatalf("assess JSON = %s", out.String())
	}
	if strings.Contains(out.String(), `"password"`) {
		t.Fatalf("assess JSON carries a password field: %s", out.String())
	}
	if len(probe.ran) != 0 || probe.rebooted != 0 {
		t.Fatal("assess must never install or reboot")
	}
}

func TestAssessExitCodes(t *testing.T) {
	cases := []struct {
		name  string
		edit  func(*managedDeps)
		image string
		exit  int
		codes []string
	}{
		{"policy-migrate-disabled", func(d *managedDeps) {
			d.policy = func() (ManagedPolicy, error) { return ManagedPolicy{DisableMigrate: true}, nil }
		}, "", exitManagedPolicy, []string{reasonPolicyMigrateDisabled}},
		{"policy-image-not-allowed", func(d *managedDeps) {
			d.policy = func() (ManagedPolicy, error) { return ManagedPolicy{AllowedImages: []string{"dakota"}}, nil }
		}, "bluefin", exitManagedPolicy, []string{reasonPolicyImageNotAllowed}},
		{"policy-before-machine", func(d *managedDeps) {
			d.policy = func() (ManagedPolicy, error) { return ManagedPolicy{DisableMigrate: true}, nil }
			d.account = func() (string, error) { return reasonInstallerAccount, errors.New("SYSTEM is not the signed-in user") }
		}, "", exitManagedPolicy, []string{reasonPolicyMigrateDisabled, reasonInstallerAccount}},
		{"system-account", func(d *managedDeps) {
			d.account = func() (string, error) { return reasonInstallerAccount, errors.New("SYSTEM is not the signed-in user") }
		}, "", exitManagedNotEligible, []string{reasonInstallerAccount}},
		{"bitlocker-and-bios", func(d *managedDeps) {
			d.systemInfo = func() SystemInfo { return SystemInfo{Is64Bit: true, BitLockerOn: true, BitLockerState: "on"} }
		}, "", exitManagedNotEligible, []string{reasonFirmwareNotUEFI, reasonBitLockerUnsupported}},
		{"disk-space", func(d *managedDeps) {
			d.checkSpace = func(context.Context, InstallConfig) error { return errors.New("not enough free space") }
		}, "dakota", exitManagedNotEligible, []string{reasonDiskSpace}},
		{"policy-unreadable", func(d *managedDeps) {
			d.policy = func() (ManagedPolicy, error) { return ManagedPolicy{}, errors.New("access denied") }
		}, "", exitManagedFailed, []string{reasonPolicyUnreadable}},
		{"image-unknown", func(*managedDeps) {}, "not an image", exitManagedFailed, []string{"image-unknown"}},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			d := eligibleDeps(ManagedPolicy{}, &managedProbe{})
			c.edit(&d)
			var args []string
			if c.image != "" {
				args = []string{"--image", c.image}
			}
			report, code := runAssessJSON(t, d, args...)
			if code != c.exit || report.State != "blocked" || strings.Join(reasonCodes(report), ",") != strings.Join(c.codes, ",") {
				t.Fatalf("exit %d state %s reasons %v; want %d %v", code, report.State, reasonCodes(report), c.exit, c.codes)
			}
		})
	}
}

func TestAssessUsesThePolicyDiskSizeForTheSpaceCheck(t *testing.T) {
	var checked InstallConfig
	d := eligibleDeps(ManagedPolicy{DiskSizeGB: 96}, &managedProbe{})
	d.checkSpace = func(_ context.Context, cfg InstallConfig) error { checked = cfg; return nil }
	if _, code := runAssessJSON(t, d, "--image", "dakota"); code != exitManagedOK {
		t.Fatalf("exit %d", code)
	}
	if checked.DiskSizeGB != 96 || checked.ImageRef != "ghcr.io/projectbluefin/dakota:latest" {
		t.Fatalf("space check saw %+v", checked)
	}
}

func managedTestPolicy() ManagedPolicy {
	return ManagedPolicy{Present: true, AllowedImages: []string{"dakota"}, DiskSizeGB: 64,
		ManagedInstall: ManagedInstallPolicy{Enabled: true, Image: "dakota", Username: "alice", RebootPolicy: "defer"}}
}

func runManagedJSON(t *testing.T, d managedDeps, flags managedInstallFlags) (ManagedInstallResult, int) {
	t.Helper()
	flags.json = true
	var out, errOut strings.Builder
	code := runManagedInstall(d, flags, &out, &errOut)
	var result ManagedInstallResult
	if err := json.Unmarshal([]byte(out.String()), &result); err != nil {
		t.Fatalf("stdout is not one JSON object: %q (%v)", out.String(), err)
	}
	return result, code
}

func TestManagedInstallArmsFromPolicyWithStdinPassword(t *testing.T) {
	probe := &managedProbe{}
	d := eligibleDeps(managedTestPolicy(), probe)
	d.stdin = strings.NewReader("s3cret\r\nignored\n")
	result, code := runManagedJSON(t, d, managedInstallFlags{passwordStdin: true})
	if code != exitManagedOK || result.State != "armed" || probe.rebooted != 0 || len(probe.ran) != 1 {
		t.Fatalf("exit %d result %+v probe %+v", code, result, probe)
	}
	cfg := probe.ran[0]
	if cfg.ImageRef != "ghcr.io/projectbluefin/dakota:latest" || cfg.Username != "alice" || cfg.Password != "s3cret" ||
		cfg.DiskSizeGB != 64 || cfg.Hostname == "" || cfg.Bootloader != "auto" {
		t.Fatalf("install config %+v", cfg)
	}
}

// The form and the plan check accept these names too (#623).
func TestManagedInstallAcceptsEveryHyphenPosition(t *testing.T) {
	for _, username := range []string{"alice-", "a--b"} {
		probe := &managedProbe{}
		m := managedTestPolicy()
		m.ManagedInstall.Username = username
		d := eligibleDeps(m, probe)
		d.stdin = strings.NewReader("pw\n")
		result, code := runManagedJSON(t, d, managedInstallFlags{passwordStdin: true})
		if code != exitManagedOK || result.State != "armed" || len(probe.ran) != 1 || probe.ran[0].Username != username {
			t.Errorf("username %q: exit %d result %+v probe %+v", username, code, result, probe)
		}
	}
}

func TestManagedInstallRebootsNowAndReadsPasswordFile(t *testing.T) {
	probe := &managedProbe{}
	m := managedTestPolicy()
	m.ManagedInstall.RebootPolicy = "now"
	m.ManagedInstall.PasswordFile = `C:\ProgramData\Org\pw.txt`
	d := eligibleDeps(m, probe)
	var asked string
	d.passwordFile = func(path string) (string, error) { asked = path; return "from-file", nil }
	result, code := runManagedJSON(t, d, managedInstallFlags{})
	if code != exitManagedOK || result.State != "rebooting" || probe.rebooted != 1 || probe.ran[0].Password != "from-file" || asked != m.ManagedInstall.PasswordFile {
		t.Fatalf("exit %d result %+v probe %+v", code, result, probe)
	}
}

func TestManagedInstallRefusals(t *testing.T) {
	cases := []struct {
		name  string
		edit  func(*ManagedPolicy, *managedDeps)
		flags managedInstallFlags
		exit  int
		state string
		code  string
	}{
		{"password-flag", nil, managedInstallFlags{explicit: []string{"password"}}, exitManagedPolicy, "blocked", "password-flag-refused"},
		{"override-flag", nil, managedInstallFlags{explicit: []string{"image", "disk-size"}}, exitManagedPolicy, "blocked", "policy-flag-override"},
		{"not-enabled", func(m *ManagedPolicy, _ *managedDeps) { m.ManagedInstall.Enabled = false }, managedInstallFlags{}, exitManagedPolicy, "blocked", "policy-managed-install-off"},
		{"migrate-disabled", func(m *ManagedPolicy, _ *managedDeps) { m.DisableMigrate = true }, managedInstallFlags{}, exitManagedPolicy, "blocked", reasonPolicyMigrateDisabled},
		{"image-not-allowed", func(m *ManagedPolicy, _ *managedDeps) { m.ManagedInstall.Image = "bluefin" }, managedInstallFlags{}, exitManagedPolicy, "blocked", reasonPolicyImageNotAllowed},
		{"bad-username", func(m *ManagedPolicy, _ *managedDeps) { m.ManagedInstall.Username = "Alice Smith" }, managedInstallFlags{}, exitManagedPolicy, "blocked", "policy-managed-username-invalid"},
		// With a password, so that only the username can stop these.
		{"reserved-username", func(m *ManagedPolicy, d *managedDeps) {
			m.ManagedInstall.Username = "root"
			d.stdin = strings.NewReader("pw\n")
		}, managedInstallFlags{passwordStdin: true}, exitManagedPolicy, "blocked", "policy-managed-username-invalid"},
		{"overlong-username", func(m *ManagedPolicy, d *managedDeps) {
			m.ManagedInstall.Username = strings.Repeat("a", 33)
			d.stdin = strings.NewReader("pw\n")
		}, managedInstallFlags{passwordStdin: true}, exitManagedPolicy, "blocked", "policy-managed-username-invalid"},
		{"no-password", nil, managedInstallFlags{}, exitManagedPolicy, "blocked", "policy-password-missing"},
		{"empty-stdin", nil, managedInstallFlags{passwordStdin: true}, exitManagedPolicy, "blocked", "policy-password-missing"},
		{"password-file-acl", func(m *ManagedPolicy, d *managedDeps) {
			m.ManagedInstall.PasswordFile = `C:\pw.txt`
			d.passwordFile = func(string) (string, error) { return "", errors.New("Users can read the password file") }
		}, managedInstallFlags{}, exitManagedPolicy, "blocked", "policy-password-file-refused"},
		{"system-account", func(_ *ManagedPolicy, d *managedDeps) {
			d.stdin = strings.NewReader("pw\n")
			d.account = func() (string, error) { return reasonInstallerAccount, errors.New("SYSTEM is not the signed-in user") }
		}, managedInstallFlags{passwordStdin: true}, exitManagedNotEligible, "blocked", reasonInstallerAccount},
		{"engine-failure", func(_ *ManagedPolicy, d *managedDeps) {
			d.stdin = strings.NewReader("pw\n")
			d.run = func(context.Context, InstallConfig, func(ProgressEvent)) error { return errors.New("root disk") }
		}, managedInstallFlags{passwordStdin: true}, exitManagedFailed, "failed", "install-failed"},
		{"policy-unreadable", func(_ *ManagedPolicy, d *managedDeps) {
			d.policy = func() (ManagedPolicy, error) { return ManagedPolicy{}, errors.New("access denied") }
		}, managedInstallFlags{}, exitManagedFailed, "failed", reasonPolicyUnreadable},
	}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			probe := &managedProbe{}
			m := managedTestPolicy()
			d := eligibleDeps(m, probe)
			if c.edit != nil {
				c.edit(&m, &d)
				if d.policy != nil {
					if _, err := d.policy(); err == nil {
						d.policy = func() (ManagedPolicy, error) { return m, nil }
					}
				}
			}
			result, code := runManagedJSON(t, d, c.flags)
			if code != c.exit || result.State != c.state || result.ReasonCode != c.code || result.NextAction == "" {
				t.Fatalf("exit %d result %+v; want %d %s %s", code, result, c.exit, c.state, c.code)
			}
			if c.code != "install-failed" && len(probe.ran) != 0 {
				t.Fatal("a refused managed install reached the install engine")
			}
			if probe.rebooted != 0 {
				t.Fatal("a refused managed install rebooted")
			}
		})
	}
}

func TestSystemAccountNextActionNamesTheSignedInUserPath(t *testing.T) {
	action := nextActionFor(reasonInstallerAccount)
	for _, want := range []string{"signed-in user", "administrator rights", "scheduled task", "SYSTEM"} {
		if !strings.Contains(action, want) {
			t.Errorf("nextAction lacks %q: %s", want, action)
		}
	}
}

func TestHeadlessInstallManagedFlagsNeedManaged(t *testing.T) {
	for _, args := range [][]string{{"-json"}, {"-password-stdin"}} {
		if got := headlessInstall(args); got != 2 {
			t.Errorf("headlessInstall(%v) = %d, want 2", args, got)
		}
	}
}

func TestHeadlessPolicyGateForPlainInstall(t *testing.T) {
	catalog := func() ([]Image, error) { return policyTestCatalog, nil }
	cfg := InstallConfig{ImageRef: "ghcr.io/projectbluefin/dakota:latest", DiskSizeGB: defaultHeadlessDiskSizeGB}
	fixed := func() (ManagedPolicy, error) {
		return ManagedPolicy{AllowedImages: []string{"dakota"}, DiskSizeGB: 80}, nil
	}
	if got, code := headlessPolicyGate(cfg, false, fixed, catalog); code != 0 || got.DiskSizeGB != 80 {
		t.Fatalf("default size must take the policy size: %d %+v", code, got)
	}
	if _, code := headlessPolicyGate(cfg, true, fixed, catalog); code != exitManagedPolicy {
		t.Fatalf("an explicit other -disk-size must be refused, exit %d", code)
	}
	off := func() (ManagedPolicy, error) { return ManagedPolicy{DisableMigrate: true}, nil }
	if _, code := headlessPolicyGate(cfg, false, off, catalog); code != exitManagedPolicy {
		t.Fatalf("DisableMigrate must refuse a plain install, exit %d", code)
	}
	if got, code := headlessPolicyGate(cfg, true, func() (ManagedPolicy, error) { return ManagedPolicy{}, nil }, catalog); code != 0 || !reflect.DeepEqual(got, cfg) {
		t.Fatalf("no policy must leave the install unchanged: %d %+v", code, got)
	}
}

func TestFirstPasswordLine(t *testing.T) {
	for in, want := range map[string]string{"pw": "pw", "pw\r\nrest": "pw", "\xef\xbb\xbfpw\n": "pw", "with space\n": "with space"} {
		if got, err := firstPasswordLine([]byte(in)); err != nil || got != want {
			t.Errorf("firstPasswordLine(%q) = %q, %v", in, got, err)
		}
	}
	for _, in := range []string{"", "\n", "\r\n", strings.Repeat("x", maxPasswordFileBytes+1)} {
		if _, err := firstPasswordLine([]byte(in)); err == nil {
			t.Errorf("firstPasswordLine(%q) accepted", in)
		}
	}
}

func TestCheckPasswordFileACL(t *testing.T) {
	admin := passwordFileACE{Type: aceTypeAllowed, Mask: 0x1F01FF, SID: sidAdministrators}
	system := passwordFileACE{Type: aceTypeAllowed, Mask: 0x1F01FF, SID: sidLocalSystem}
	users := "S-1-5-32-545"
	cases := []struct {
		name  string
		owner string
		dacl  bool
		aces  []passwordFileACE
		ok    bool
	}{
		{"admins-and-system", sidAdministrators, true, []passwordFileACE{admin, system}, true},
		{"owner-rights", sidLocalSystem, true, []passwordFileACE{system, {Type: aceTypeAllowed, Mask: 0x1, SID: sidOwnerRights}}, true},
		{"users-read", sidAdministrators, true, []passwordFileACE{admin, {Type: aceTypeAllowed, Mask: 0x120089, SID: users}}, false},
		{"users-generic-read", sidAdministrators, true, []passwordFileACE{admin, {Type: aceTypeAllowed, Mask: 0x80000000, SID: users}}, false},
		{"users-write-dac", sidAdministrators, true, []passwordFileACE{admin, {Type: aceTypeAllowed, Mask: 0x40000, SID: users}}, false},
		{"users-attributes-only", sidAdministrators, true, []passwordFileACE{admin, {Type: aceTypeAllowed, Mask: 0x80, SID: users}}, true},
		{"deny-does-not-excuse", sidAdministrators, true, []passwordFileACE{{Type: aceTypeDenied, Mask: 0x1, SID: users}, {Type: aceTypeAllowed, Mask: 0x1, SID: users}}, false},
		{"inherit-only-skipped", sidAdministrators, true, []passwordFileACE{admin, {Type: aceTypeAllowed, Mask: 0x1, SID: users, InheritOnly: true}}, true},
		{"user-owner", "S-1-5-21-1-2-3-1001", true, []passwordFileACE{admin}, false},
		{"null-dacl", sidAdministrators, false, nil, false},
		{"unknown-ace", sidAdministrators, true, []passwordFileACE{admin, {Type: 9}}, false},
	}
	for _, c := range cases {
		if err := checkPasswordFileACL(c.owner, c.dacl, c.aces); (err == nil) != c.ok {
			t.Errorf("%s: err = %v, want ok=%v", c.name, err, c.ok)
		}
	}
}

// An image whose catalog minDiskGiB is above the default gets that disk when
// no policy fixes the size; a policy size is never changed.
func TestManagedInstallRaisesTheDefaultDiskToTheImageMinimum(t *testing.T) {
	big := append([]Image(nil), policyTestCatalog...)
	found := false
	for i := range big {
		if big[i].ID == "dakota" {
			big[i].MinDiskGiB = defaultHeadlessDiskSizeGB + 15
			found = true
		}
	}
	if !found {
		t.Fatal("policyTestCatalog has no dakota entry")
	}
	m := managedTestPolicy()
	m.DiskSizeGB = 0
	probe := &managedProbe{}
	d := eligibleDeps(m, probe)
	d.catalog = func() ([]Image, error) { return big, nil }
	d.stdin = strings.NewReader("s3cret\n")
	if _, code := runManagedJSON(t, d, managedInstallFlags{passwordStdin: true}); code != exitManagedOK || len(probe.ran) != 1 {
		t.Fatalf("exit %d probe %+v", code, probe)
	}
	if got := probe.ran[0].DiskSizeGB; got != defaultHeadlessDiskSizeGB+15 {
		t.Errorf("disk = %d, want the image minimum %d", got, defaultHeadlessDiskSizeGB+15)
	}
	m.DiskSizeGB = 50
	probe = &managedProbe{}
	d = eligibleDeps(m, probe)
	d.catalog = func() ([]Image, error) { return big, nil }
	d.stdin = strings.NewReader("s3cret\n")
	runManagedJSON(t, d, managedInstallFlags{passwordStdin: true})
	if len(probe.ran) != 1 || probe.ran[0].DiskSizeGB != 50 {
		t.Errorf("the policy size was changed: %+v", probe.ran)
	}
}

// A change report repeats the event that the view shows (installHostChange).
// The console prints that line once.
func TestManagedInstallPrintsAChangeReportOnce(t *testing.T) {
	probe := &managedProbe{}
	d := eligibleDeps(managedTestPolicy(), probe)
	d.stdin = strings.NewReader("s3cret\n")
	started := installStepProgress(StepInstallerPreparingWindows, 5)
	next := installStepProgress(StepInstallerSettingThingsUp, 8)
	d.run = func(_ context.Context, _ InstallConfig, emit func(ProgressEvent)) error {
		for _, event := range []ProgressEvent{started, installHostChange(started, HostChangeAppsEntry), installHostChange(started, HostChangePower), next} {
			emit(event)
		}
		return nil
	}
	var out, errOut strings.Builder
	if code := runManagedInstall(d, managedInstallFlags{passwordStdin: true}, &out, &errOut); code != exitManagedOK {
		t.Fatalf("exit %d: %s%s", code, out.String(), errOut.String())
	}
	printed := out.String() + errOut.String()
	for _, event := range []ProgressEvent{started, next} {
		if got := strings.Count(printed, event.Message); got != 1 {
			t.Errorf("%q printed %d times in %q", event.Message, got, printed)
		}
	}
}
