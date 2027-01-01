package main

import (
	"encoding/base64"
	"os/exec"
	"strings"
	"testing"
)

// The disk's kernel logs nothing to the serial console, and run 52929487946
// left only black pictures (#953). For this fixture boot only, this unit writes
// to the serial log how far the guest got. It reads the display manager's and
// the compositor's journals and the errors, never the account input.
const vmBootDiagnosticUnit = `[Unit]
Description=wootc fixture boot diagnostics
[Service]
StandardOutput=file:/dev/ttyS0
StandardError=inherit
RuntimeMaxSec=600
ExecStart=/bin/sh -c 'for minute in 1 2 3 4 5 6 7 8; do sleep 60; echo; echo WOOTC_DIAG begin; cat /proc/uptime; systemctl is-system-running; systemctl is-active graphical.target display-manager.service; systemctl list-jobs --no-pager; systemctl --failed --no-pager; loginctl list-sessions --no-pager; grep -H . /sys/class/drm/*/status /sys/class/drm/*/enabled; journalctl -b --no-pager -n 30 -u display-manager.service; journalctl -b --no-pager -n 30 _COMM=gnome-shell; journalctl -b --no-pager -n 30 -p err; journalctl -k -b --no-pager -n 20 --grep="drm|fb0"; echo WOOTC_DIAG end; done'
`

// vmBootDiagnosticArgs passes the unit to the guest's systemd as SMBIOS
// credentials, so nothing on the prepared disk is configured for it.
func vmBootDiagnosticArgs() []string {
	return vmCredentialArgs(
		[2]string{"systemd.extra-unit.wootc-fixture-diag.service", vmBootDiagnosticUnit},
		[2]string{"systemd.unit-dropin.multi-user.target", "[Unit]\nWants=wootc-fixture-diag.service\n"},
	)
}

// vmCredentialArgs are QEMU arguments for name and value pairs of credentials.
func vmCredentialArgs(credentials ...[2]string) []string {
	var args []string
	for _, c := range credentials {
		args = append(args, "-smbios", "type=11,value=io.systemd.credential.binary:"+c[0]+"="+base64.StdEncoding.EncodeToString([]byte(c[1])))
	}
	return args
}

// fixtureCredentials reads QEMU arguments as the guest's systemd does: SMBIOS
// type 11 strings that each hold one base64 credential.
func fixtureCredentials(t *testing.T, args []string) map[string]string {
	t.Helper()
	found := map[string]string{}
	for i := 0; i+1 < len(args); i += 2 {
		value, ok := strings.CutPrefix(args[i+1], "type=11,value=io.systemd.credential.binary:")
		if args[i] != "-smbios" || !ok {
			t.Fatalf("not a credential argument: %q %q", args[i], args[i+1])
		}
		name, encoded, _ := strings.Cut(value, "=")
		data, err := base64.StdEncoding.DecodeString(encoded)
		if err != nil {
			t.Fatal(err)
		}
		found[name] = string(data)
	}
	if len(args)%2 != 0 {
		t.Fatalf("odd argument count: %q", args)
	}
	return found
}

func TestVMBootDiagnostics(t *testing.T) {
	credentials := fixtureCredentials(t, vmBootDiagnosticArgs())
	const service = "wootc-fixture-diag.service"
	unit := credentials["systemd.extra-unit."+service]
	// An extra unit starts only if something wants it.
	if !strings.Contains(credentials["systemd.unit-dropin.multi-user.target"], "Wants="+service) {
		t.Fatalf("nothing starts the unit: %q", credentials)
	}
	if !strings.Contains(unit, "StandardOutput=file:/dev/ttyS0\n") {
		t.Fatalf("output does not reach the serial log: %q", unit)
	}
	_, script, ok := strings.Cut(unit, "ExecStart=/bin/sh -c '")
	script, _, closed := strings.Cut(script, "'\n")
	if !ok || !closed {
		t.Fatalf("no script in %q", unit)
	}
	// systemd expands both in ExecStart before the shell sees them.
	if strings.ContainsAny(script, "$%") {
		t.Fatalf("systemd would rewrite the script: %q", script)
	}
	if sh, err := exec.LookPath("sh"); err == nil {
		if out, err := exec.Command(sh, "-n", "-c", script).CombinedOutput(); err != nil {
			t.Fatalf("shell syntax: %v: %s", err, out)
		}
	}
}
