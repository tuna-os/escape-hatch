package main

import (
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
)

const vmMarkerService = "wootc-fixture-marker.service"

// The file that the first boot writes and the second boot reads (#953). It is
// on the prepared disk: /var is persistent on an installed image.
const vmMarkerPath = "/var/lib/wootc-fixture-marker"

// vmMarkerScript is the fixture unit's shell script. The first boot (write)
// also turns on automatic login, so that a picture can show the desktop. It
// takes the user name only, never the password or its hash. systemd passes it
// to sh unchanged only without $, %, backslashes and single quotes. An empty
// line comes before each report, which must start a line of the serial log.
func vmMarkerScript(nonce, user string, write bool) string {
	if !write {
		return "if grep -qxF " + nonce + " " + vmMarkerPath + "; then echo; echo WOOTC_MARKER=present; else echo; echo WOOTC_MARKER=absent; fi"
	}
	return `mkdir -p /etc/gdm; { echo "[daemon]"; echo AutomaticLoginEnable=True; echo AutomaticLogin=` + user + `; } > /etc/gdm/custom.conf; ` +
		"if echo " + nonce + " > " + vmMarkerPath + " && sync; then echo; echo WOOTC_MARKER=written; else echo; echo WOOTC_MARKER=write-failed; fi"
}

// vmMarkerArgs passes the unit as SMBIOS credentials, as the diagnostics unit.
func vmMarkerArgs(nonce, user string, write bool) []string {
	unit := "[Unit]\nDescription=wootc fixture marker\nBefore=display-manager.service gdm.service\n" +
		"[Service]\nType=oneshot\nStandardOutput=file:/dev/ttyS0\nStandardError=inherit\n" +
		"ExecStart=/bin/sh -c '" + vmMarkerScript(nonce, user, write) + "'\n"
	return vmCredentialArgs(
		[2]string{"systemd.extra-unit." + vmMarkerService, unit},
		[2]string{"systemd.unit-dropin.graphical.target", "[Unit]\nWants=" + vmMarkerService + "\n"},
	)
}

// vmMarkerReport is the unit's last line in a serial log.
func vmMarkerReport(serialPath string) string {
	data, _ := os.ReadFile(serialPath)
	report := "no report"
	for _, line := range strings.Split(string(data), "\n") {
		switch value, found := strings.CutPrefix(strings.TrimSpace(line), "WOOTC_MARKER="); value {
		case "present", "absent", "written", "write-failed":
			if found {
				report = value
			}
		}
	}
	return report
}

func TestVMMarkerUnit(t *testing.T) {
	for _, write := range []bool{true, false} {
		credentials := fixtureCredentials(t, vmMarkerArgs("0123abcd", "tfixture", write))
		unit := credentials["systemd.extra-unit."+vmMarkerService]
		// The boot diagnostics use the multi-user.target drop-in: a second one
		// of the same name would replace it.
		if !strings.Contains(credentials["systemd.unit-dropin.graphical.target"], "Wants="+vmMarkerService) {
			t.Fatalf("nothing starts the unit: %q", credentials)
		}
		for _, line := range []string{"Before=display-manager.service gdm.service\n", "Type=oneshot\n", "StandardOutput=file:/dev/ttyS0\n"} {
			if !strings.Contains(unit, line) {
				t.Fatalf("no %q in %q", line, unit)
			}
		}
		_, script, ok := strings.Cut(unit, "ExecStart=/bin/sh -c '")
		script, _, closed := strings.Cut(script, "'\n")
		if !ok || !closed || strings.ContainsAny(script, "$%'\\") {
			t.Fatalf("systemd would not pass this script unchanged: %q", unit)
		}
		if writes := strings.Contains(script, "> "+vmMarkerPath); writes != write {
			t.Fatalf("write=%v, script writes the marker=%v: %q", write, writes, script)
		}
		sh, err := exec.LookPath("sh")
		if err != nil {
			continue
		}
		if out, err := exec.Command(sh, "-n", "-c", script).CombinedOutput(); err != nil {
			t.Fatalf("shell syntax: %v: %s", err, out)
		}
	}
}

// Run the two scripts against a scratch directory, as the two boots do.
func TestVMMarkerScripts(t *testing.T) {
	sh, err := exec.LookPath("sh")
	if err != nil {
		t.Skip("no shell")
	}
	dir := filepath.ToSlash(t.TempDir())
	// The serial log also holds firmware, GRUB and install-check output, so a
	// report can follow an escape sequence or a line that is not ended.
	run := func(write bool, nonce string) string {
		script := strings.NewReplacer(vmMarkerPath, dir+"/marker", "/etc/gdm", dir).Replace(vmMarkerScript(nonce, "tfixture", write))
		out, err := exec.Command(sh, "-c", script).Output()
		if err != nil {
			t.Fatal(err)
		}
		want := strings.TrimPrefix(strings.TrimSpace(string(out)), "WOOTC_MARKER=")
		serial := filepath.Join(t.TempDir(), "serial.log")
		for _, before := range []string{"\x1b[0m\x1b[37m\x1b[40m", "\x1b[2J\x1b[01;01H", "check 3 of 16: "} {
			if err := os.WriteFile(serial, append([]byte(before), out...), 0600); err != nil {
				t.Fatal(err)
			}
			if got := vmMarkerReport(serial); got != want {
				t.Fatalf("write=%v, after %q: report %q, want %q", write, before, got, want)
			}
		}
		return strings.TrimSpace(string(out))
	}
	if got := run(false, "one"); got != "WOOTC_MARKER=absent" {
		t.Fatalf("before the write: %q", got)
	}
	if got := run(true, "one"); got != "WOOTC_MARKER=written" {
		t.Fatalf("write: %q", got)
	}
	if got := run(false, "one"); got != "WOOTC_MARKER=present" {
		t.Fatalf("after the write: %q", got)
	}
	if got := run(false, "two"); got != "WOOTC_MARKER=absent" {
		t.Fatalf("marker of another run: %q", got)
	}
	if err := os.Remove(dir + "/marker"); err != nil {
		t.Fatal(err)
	}
	if err := os.Mkdir(dir+"/marker", 0700); err != nil {
		t.Fatal(err)
	}
	if got := run(true, "one"); got != "WOOTC_MARKER=write-failed" {
		t.Fatalf("failed write: %q", got)
	}
	conf, err := os.ReadFile(dir + "/custom.conf")
	if want := "[daemon]\nAutomaticLoginEnable=True\nAutomaticLogin=tfixture\n"; err != nil || string(conf) != want {
		t.Fatalf("login configuration %q: %v", conf, err)
	}
}

func TestVMMarkerReport(t *testing.T) {
	path := filepath.Join(t.TempDir(), "serial.log")
	if got := vmMarkerReport(path); got != "no report" {
		t.Fatalf("absent log = %q", got)
	}
	for content, want := range map[string]string{
		"boot\r\n":                              "no report",
		"boot\r\nWOOTC_MARKER=present\r\nx\r\n": "present",
		"WOOTC_MARKER=absent\n":                 "absent",
		"WOOTC_MARKER=written\n":                "written",
		"WOOTC_MARKER=write-failed\n":           "write-failed",
		"sh -c echo WOOTC_MARKER=present; fi\n": "no report",
	} {
		if err := os.WriteFile(path, []byte(content), 0600); err != nil {
			t.Fatal(err)
		}
		if got := vmMarkerReport(path); got != want {
			t.Fatalf("%q = %q, want %q", content, got, want)
		}
	}
}
