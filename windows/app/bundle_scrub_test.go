package main

import (
	"encoding/binary"
	"encoding/json"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"testing"
	"time"
	"unicode/utf16"
)

// A repair bundle goes on a public issue, so no planted secret or identifier
// may be in any file of it (#1136).
func TestRepairBundleHoldsNoSecretsOrPersonalData(t *testing.T) {
	t.Setenv("USERNAME", "zelda.envuser")
	t.Setenv("COMPUTERNAME", "ZELDA-LAPTOP")
	planted := []string{
		"hunter2-plain", "correct horse battery", "$6$saltsalt$AbCdEf0123456789hash", "$y$j9T$saltsalt$yescrypthash",
		"111111-222222-333333-444444-555555-666666-777777-888888",
		"ghp_abcdefghijklmnopqrstuvwxyz0123456789", "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.sigsigsig",
		"bearer-opaque-value", "MIIEvQIBADANBgkqPRIVATE", "wifi-secret-key", "xml-wifi-key", "HomeNetSSID",
		"zelda@example.org", "Zelda Fitzgerald", "Fitzgerald", "zfitz", "other.person", "linuxhost-zf",
		"zelda.envuser", "ZELDA-LAPTOP", "S-1-5-21-1111111111-2222222222-3333333333-1001",
		"aa:bb:cc:dd:ee:ff", "urlpass99", "utf16-secret", "escaped-secret", "Second Person", "secondacct",
	}
	logText := strings.Join([]string{
		`password=hunter2-plain`,
		`reply {\"password\": \"escaped-secret\"}`,
		`luks passphrase: "correct horse battery"`,
		`hash $6$saltsalt$AbCdEf0123456789hash and $y$j9T$saltsalt$yescrypthash`,
		`recovery 111111-222222-333333-444444-555555-666666-777777-888888`,
		`GITHUB_TOKEN=ghp_abcdefghijklmnopqrstuvwxyz0123456789`,
		`jwt eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.sigsigsig`,
		`Authorization: Bearer bearer-opaque-value`,
		"-----BEGIN RSA PRIVATE KEY-----\nMIIEvQIBADANBgkqPRIVATE\n-----END RSA PRIVATE KEY-----",
		`    Key Content            : wifi-secret-key`,
		`<keyMaterial>xml-wifi-key</keyMaterial>`,
		`    SSID name              : HomeNetSSID`,
		`mail zelda@example.org from Zelda Fitzgerald (zfitz) on linuxhost-zf`,
		`copying C:\Users\other.person\Documents\a.txt and /mnt/ntfs/Users/other.person/b`,
		`later other.person signed in as zelda.envuser on ZELDA-LAPTOP`,
		`sid S-1-5-21-1111111111-2222222222-3333333333-1001 mac aa:bb:cc:dd:ee:ff`,
		`pull https://bob:urlpass99@registry.example/v2/`,
		`Second Person owns secondacct`,
		`Creating user 'gdm' (GNOME Display Manager). new group: name=docker`,
		`the gdm and docker units, a no-token error`,
		`unit getty@tty1.service failed; entry ` + testWootcGUID,
	}, "\r\n")

	root := t.TempDir()
	utf16Log := []byte{0xff, 0xfe}
	for _, u := range utf16.Encode([]rune("password=utf16-secret\r\n")) {
		utf16Log = binary.LittleEndian.AppendUint16(utf16Log, u)
	}
	stateJSON, err := json.Marshal(LifecycleState{State: "failed", Phase: "deploy", Error: "exit 7\n" + logText})
	if err != nil {
		t.Fatal(err)
	}
	sources := map[string][]byte{
		"install/vault.json": []byte(`{"username":"zfitz","full_name":"Zelda Fitzgerald","hostname":"linuxhost-zf",` +
			`"password_hash":"$6$saltsalt$AbCdEf0123456789hash","luks_passphrase":"correct horse battery",` +
			`"profile_map":{"Second Person":"secondacct"}}`),
		"state.json":         stateJSON,
		"install/armed.json": []byte(`{"personSid":"S-1-5-21-1111111111-2222222222-3333333333-1001","shellPath":"C:\\Users\\other.person\\app.exe","bootParams":{"hostname":"linuxhost-zf"}}`),
		"logs/deployer.log":  []byte(logText),
		"install.log":        utf16Log,
		// A truncated record is not JSON, and is still scrubbed.
		"install/recovery-verdict.json": []byte(`{"logTail":["password=hunter2-plain","C:\\Users\\other.person`),
	}
	for name, data := range sources {
		path := filepath.Join(root, filepath.FromSlash(name))
		if err := os.MkdirAll(filepath.Dir(path), 0o700); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(path, data, 0o600); err != nil {
			t.Fatal(err)
		}
	}

	obs := armedObservation(firmwareDump([]string{"{bootmgr}"}, []string{testWootcGUID}, wootcApp) + logText)
	obs.Lifecycle = LifecycleState{State: "failed", Phase: "deploy", Error: logText}
	report := planBootRepair(obs)
	report.Findings = append(report.Findings, logText)
	dir, err := writeRepairBundle(root, obs, report)
	if err != nil {
		t.Fatal(err)
	}

	entries, err := os.ReadDir(dir)
	if err != nil {
		t.Fatal(err)
	}
	for _, entry := range entries {
		data, err := os.ReadFile(filepath.Join(dir, entry.Name()))
		if err != nil {
			t.Fatal(err)
		}
		lower := strings.ToLower(string(data))
		for _, secret := range planted {
			if strings.Contains(lower, strings.ToLower(secret)) {
				t.Errorf("%s holds %q", entry.Name(), secret)
			}
		}
		if strings.HasSuffix(entry.Name(), ".json") && entry.Name() != "install__recovery-verdict.json" && !json.Valid(data) {
			t.Errorf("%s is no longer JSON", entry.Name())
		}
	}

	// What a maintainer needs stays.
	log, _ := os.ReadFile(filepath.Join(dir, "logs__deployer.log"))
	for _, keep := range []string{"getty@tty1.service", testWootcGUID, "the gdm and docker units, a no-token error"} {
		if !strings.Contains(string(log), keep) {
			t.Errorf("the log lost %q", keep)
		}
	}
	var diag bundleDiagnostics
	data, err := os.ReadFile(filepath.Join(dir, "diagnostics.json"))
	if err != nil {
		t.Fatal(err)
	}
	if err := json.Unmarshal(data, &diag); err != nil {
		t.Fatal(err)
	}
	if diag.Version != buildVersion() || diag.State != "failed" || diag.Phase != "deploy" || diag.Error == "" || diag.Preflight == nil {
		t.Errorf("diagnostics are incomplete: %+v", diag)
	}

	for name, want := range sources {
		got, err := os.ReadFile(filepath.Join(root, filepath.FromSlash(name)))
		if err != nil || string(got) != string(want) {
			t.Errorf("source %s changed: %v", name, err)
		}
	}
}

func bundleLog(t *testing.T, sources map[string]string, obs BootObservation) string {
	t.Helper()
	root := t.TempDir()
	for name, data := range sources {
		writePolicyFixture(t, root, name)
		if err := os.WriteFile(filepath.Join(root, filepath.FromSlash(name)), []byte(data), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	dir, err := writeRepairBundle(root, obs, planBootRepair(obs))
	if err != nil {
		t.Fatal(err)
	}
	var all strings.Builder
	entries, err := os.ReadDir(dir)
	if err != nil {
		t.Fatal(err)
	}
	for _, entry := range entries {
		data, err := os.ReadFile(filepath.Join(dir, entry.Name()))
		if err != nil {
			t.Fatal(err)
		}
		all.Write(data)
		all.WriteByte('\n')
	}
	return strings.ToLower(all.String())
}

// The deployer shreds the vault after a finished deploy, so names are also
// learned from what the logs and records say (#1136).
func TestRepairBundleWithoutAVaultHoldsNoNames(t *testing.T) {
	t.Setenv("USERNAME", "Envy Person")
	t.Setenv("COMPUTERNAME", "ZELDAS-GAMING-P")
	log := strings.Join([]string{
		`  account full name from Windows: Zelda Fitzgerald`,
		`  creating user zfitz`,
		`  [WARN] the image has no wheel group; wheelless is created without it`,
		`  [FAIL] useradd left no passwd entry for noentry`,
		`useradd[9]: new user: name=journaluser, UID=1000`,
		`  [PASS] created locked account for Windows profile 'Sean O'Casey' (no password set)`,
		`Windows profile "Quoted Person" will use Linux account "quotedlinux".`,
		`Command line: wootc.hostname=cmdline-host rd.keepme=1`,
		`systemd[1]: Hostname set to <journal-host>.`,
		`later: Zelda, Fitzgerald, zfitz, wheelless, noentry, journaluser, Sean O'Casey`,
		`later: Quoted Person, quotedlinux, cmdline-host, journal-host, recorded-host`,
		`later: host zeldas-gaming-pc up, envy-person signed in`,
	}, "\n")
	got := bundleLog(t, map[string]string{
		"logs/deployer.log":  log,
		"install/armed.json": `{"bootParams":{"hostname":"zeldas-gaming-pc"},"other":{"hostname":"recorded-host"}}`,
	}, BootObservation{})
	for _, name := range []string{"zelda", "fitzgerald", "zfitz", "wheelless", "noentry", "journaluser", "casey",
		"quoted person", "quotedlinux", "cmdline-host", "journal-host", "recorded-host", "gaming-pc", "envy-person"} {
		if strings.Contains(got, name) {
			t.Errorf("the bundle holds %q", name)
		}
	}
	// A host name is one word, so the rest of a kernel command line stays.
	if !strings.Contains(got, "rd.keepme=1") {
		t.Error("the bundle lost the kernel argument after the host name")
	}
}

func TestBundleScrubberRemovesTheWholeValue(t *testing.T) {
	s := newBundleScrubber(nil)
	for _, in := range []string{
		`    Key Content            : my wifi zzz phrase`,
		`    SSID                   : Home zzz Five`,
		`    SSID 1 : Home zzz`,
		`    All User Profile     : Home zzz`,
		`password: correct zzz battery`,
		`password=ab;cd&ef}zzz`,
		`password=<zzz>`,
		`password='O'zzz pass'`,
		`net --password zzz`,
		`tool --token zzz more`,
		`AWS_SECRET_ACCESS_KEY=zzz`,
		`secret_key: zzz`,
		`PRIVATE_KEY=zzz`,
		`copying C:\Users\O'zzz\x`,
		`copying /home/o'zzz`,
		`copying C:\Users\Chris' zzz\x`,
		`    User Name              : zzz`,
		`mail o'zzz@example.org`,
		`mail josézzz@exämple.org`,
		`pull https://bob:pa'ss"@zzz@host/v2/`,
		`the Linux account name for "zzz" must be short`,
		`could not map Linux user "zzz" to one Windows profile`,
		`the recorded computer name "zzz" is not valid`,
	} {
		if got := s.text(in); strings.Contains(got, "zzz") {
			t.Errorf("%q became %q", in, got)
		}
	}
	got := string(s.file("x.json", `{"secretAccessKey":"zzz","password":918273}`))
	if strings.Contains(got, "zzz") || strings.Contains(got, "918273") {
		t.Errorf("JSON kept a secret: %s", got)
	}
}

// A name with an apostrophe is learned whole, so it also goes where it stands
// alone. A quote that closes a path is not part of the name.
func TestBundleScrubberLearnsProfileNames(t *testing.T) {
	s := newBundleScrubber(map[string]string{"a.log": `C:\Users\O'Brien\x and '/home/quoted' and '/etc/y'`})
	if got := s.text("then O'Brien and quoted left"); strings.Contains(got, "Brien") || strings.Contains(got, "quoted") {
		t.Errorf("got %q", got)
	}
}

// The boot check has a deadline, so a long log that names the same people
// thousands of times must stay quick. 256 KB is enough to show one pattern per
// mention, and stays short under the race detector.
func TestBundleScrubberIsQuickOnALongLog(t *testing.T) {
	var log strings.Builder
	for i := 0; log.Len() < 256<<10; i++ {
		log.WriteString(`copy C:\Users\` + []string{"zelda", "maria", "bruno"}[i%3] + "\\f ok\n")
	}
	start := time.Now()
	s := newBundleScrubber(map[string]string{"a.log": log.String()})
	got := s.text(log.String())
	if took := time.Since(start); took > 15*time.Second {
		t.Errorf("scrubbing 256 KB took %s", took)
	}
	if strings.Contains(got, "zelda") {
		t.Error("a name stayed")
	}
}

// Partition removal refuses a file the policy does not name. This needs no
// PowerShell, so it also fails on a Linux run.
func TestPartitionPolicyNamesEveryBundleFile(t *testing.T) {
	policy, err := os.ReadFile("partition-policy.ps1")
	if err != nil {
		t.Fatal(err)
	}
	m := regexp.MustCompile(`"\$repair/(\(.*\))"`).FindSubmatch(policy)
	if m == nil {
		t.Fatal("no repair bundle pattern in partition-policy.ps1")
	}
	allowed := regexp.MustCompile(`\A` + string(m[1]) + `\z`)
	root := t.TempDir()
	for _, source := range repairBundleSources {
		writePolicyFixture(t, root, filepath.ToSlash(source))
	}
	dir, err := writeRepairBundle(root, BootObservation{}, BootRepairReport{})
	if err != nil {
		t.Fatal(err)
	}
	entries, err := os.ReadDir(dir)
	if err != nil {
		t.Fatal(err)
	}
	for _, entry := range entries {
		if !allowed.MatchString(strings.ToLower(entry.Name())) {
			t.Errorf("the partition policy does not name %s", entry.Name())
		}
	}
}

// App IDs say which programs the person has, so no file of the bundle holds
// one (#1162). The logs and records around them stay readable.
func TestRepairBundleHoldsNoAppIDs(t *testing.T) {
	// A name that is also part of an ID must not split the ID.
	t.Setenv("USERNAME", "mozilla")
	const (
		inTable     = "org.inkscape.Inkscape"
		alsoInTable = "org.mozilla.firefox"
		selected    = "org.example.OnlySelected"
		installed   = "io.example.OutsideTable"
		retried     = "io.example.Retried"
		failed      = "io.example.Broken"
		invalid     = "not-an-app-id"
	)
	ids := []string{inTable, alsoInTable, "firefox", selected, installed, retried, failed, invalid}
	reason := "error: app/" + failed + "/x86_64/stable not found for " + failed + ".Locale"
	keep := []string{"getty@tty1.service", "ghcr.io/ublue-os/bluefin:stable", "org.freedesktop.systemd1.service",
		"attempt 1/3 failed: network is unreachable", "not found for", "not a Flatpak application ID"}
	journal := strings.Join([]string{
		"  wootc: flatpak installed: " + installed,
		"  wootc: flatpak " + retried + ": attempt 1/3 failed: network is unreachable",
		"  wootc: flatpak FAILED: " + failed + ": " + reason,
		"  wootc: flatpak FAILED: " + invalid + ": not a Flatpak application ID",
		"unit getty@tty1.service org.freedesktop.systemd1.service pull ghcr.io/ublue-os/bluefin:stable",
	}, "\r\n")
	verdict, err := json.Marshal(RecoveryVerdict{
		Details: "could not install " + selected,
		LogTail: []string{"wootc: flatpak FAILED: " + failed + ": " + reason, "ref runtime/" + inTable + ".Locale"},
	})
	if err != nil {
		t.Fatal(err)
	}
	sources := map[string]string{
		"install/apps.json":              `{"schemaVersion":1,"flatpaks":["` + selected + `"]}`,
		"logs/deployer.log":              journal,
		"logs/deployer-last-journal.log": journal + "\nscope app-flatpak-" + inTable + "-42.scope",
		"install.log":                    "chosen: " + alsoInTable + ", " + selected + "," + inTable + "\nlater " + installed + " " + retried,
		"install/recovery-verdict.json":  string(verdict),
		"state.json":                     `{"error":"` + failed + `","apps":{"` + selected + `":"x"}}`,
	}
	got := bundleLog(t, sources, BootObservation{})
	for _, id := range ids {
		if strings.Contains(got, strings.ToLower(id)) {
			t.Errorf("the bundle holds %q", id)
		}
	}
	for _, want := range keep {
		if !strings.Contains(got, strings.ToLower(want)) {
			t.Errorf("the bundle lost %q", want)
		}
	}
}
