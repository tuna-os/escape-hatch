package main

import (
	"encoding/binary"
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"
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
		"aa:bb:cc:dd:ee:ff", "urlpass99", "utf16-secret", "escaped-secret",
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
			`"password_hash":"$6$saltsalt$AbCdEf0123456789hash","luks_passphrase":"correct horse battery"}`),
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
	for _, keep := range []string{"getty@tty1.service", testWootcGUID} {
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
