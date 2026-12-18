package main

import (
	"strings"
	"testing"
)

// The default printer is per-user. An engine elevated by an administrator for
// a standard account must read the standard account's default, not its own
// (standard-account E2E run 50255226121 migrated no default printer).
func TestPrinterInventoryScriptForReadsTheMigratingPersonsDefault(t *testing.T) {
	if got := printerInventoryScriptFor(`HKCU:`); got != printerInventoryScript {
		t.Fatalf("the person's own engine must keep the Win32_Printer query:\n%s", got)
	}

	hive := `Registry::HKEY_USERS\S-1-5-21-3033411054-3663689035-3160468091-1001`
	got := printerInventoryScriptFor(hive)
	if strings.Contains(got, "Win32_Printer") {
		t.Fatalf("an engine acting for another person must not ask Win32_Printer (it answers for the administrator):\n%s", got)
	}
	want := `Get-ItemProperty -LiteralPath '` + hive + `\Software\Microsoft\Windows NT\CurrentVersion\Windows' -Name Device`
	if !strings.Contains(got, want) {
		t.Fatalf("script does not read the person's Device value:\nwant %s\ngot:\n%s", want, got)
	}
	if !strings.Contains(got, `($device -split ',', 2)[0]`) {
		t.Fatalf("script does not take the printer name from Device:\n%s", got)
	}
	// Everything but the default line is the same inventory.
	for _, line := range []string{"Get-Printer |", "Get-PrinterPort |", "ConvertTo-Json -Depth 4 -Compress"} {
		if !strings.Contains(got, line) {
			t.Fatalf("script lost %q:\n%s", line, got)
		}
	}

	for _, bad := range []string{"", `Registry::HKEY_USERS\S-1'; Remove-Item C:\`, "HKU\\x`$(evil)"} {
		got := printerInventoryScriptFor(bad)
		if strings.Contains(got, "Win32_Printer") || strings.Contains(got, "Get-ItemProperty") {
			t.Fatalf("hive %q: no default must be read:\n%s", bad, got)
		}
		if !strings.Contains(got, `$default = $null`) {
			t.Fatalf("hive %q: default must be empty:\n%s", bad, got)
		}
	}
}

func TestPrintersFromInventoryMarksTheHiveDefault(t *testing.T) {
	// What the person's-hive script prints for "Office Laser,winspool,Ne00:".
	out := []byte(`{"printers":[{"Name":"Office Laser","PortName":"IP_10.0.0.5","DriverName":"x","Shared":false},` +
		`{"Name":"Other","PortName":"IP_10.0.0.6","DriverName":"x","Shared":false}],` +
		`"ports":[{"Name":"IP_10.0.0.5","PrinterHostAddress":"10.0.0.5","PortNumber":631,"Protocol":1},` +
		`{"Name":"IP_10.0.0.6","PrinterHostAddress":"10.0.0.6","PortNumber":631,"Protocol":1}],"default":"Office Laser"}`)
	m, err := printersFromInventory(out)
	if err != nil {
		t.Fatal(err)
	}
	defaults := 0
	for _, p := range m.Printers {
		if p.Default {
			defaults++
			if p.Name != "Office Laser" {
				t.Fatalf("default is %q, want Office Laser", p.Name)
			}
		}
	}
	if defaults != 1 {
		t.Fatalf("%d defaults, want 1: %+v", defaults, m.Printers)
	}
}
