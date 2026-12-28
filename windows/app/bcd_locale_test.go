package main

import (
	"reflect"
	"strings"
	"testing"
)

// bcdedit translates the headings and the label of the identifier line, and
// keeps every other element name in English (#607). The last cases are not a
// known translation: they pin that no label text or spacing is assumed.
var bcdIdentifierLabels = map[string]string{
	"English":             "identifier              ",
	"German":              "Bezeichner              ",
	"French":              "identificateur          ",
	"Spanish":             "identificador           ",
	"Dutch":               "id                      ",
	"Japanese":            "識別子                  ",
	"Japanese, CP932":     "\x8e\xaf\x95\xca\x8e\x71                  ",
	"Russian":             "идентификатор           ",
	"label with a space":  "object id               ",
	"label fills columns": "a-label-of-exactly-23-c ",
}

func localizedFirmwareDump(label string) string {
	dump := firmwareDump([]string{"{bootmgr}", testWootcGUID}, []string{testWootcGUID}, wootcApp)
	dump = strings.ReplaceAll(dump, "identifier              ", label)
	return strings.ReplaceAll(dump, "Firmware Boot Manager", "Start-Manager für Firmware")
}

func TestObserveFirmwareOnLocalizedWindows(t *testing.T) {
	for name, label := range bcdIdentifierLabels {
		t.Run(name, func(t *testing.T) {
			env := bootChainEnv{bcdedit: func(...string) (string, error) { return localizedFirmwareDump(label), nil }}
			objs, err := observeFirmware(env)
			if err != nil {
				t.Fatal(err)
			}
			if len(objs) != 3 {
				t.Fatalf("parsed %d objects, want 3: %+v", len(objs), objs)
			}
			fw := findBCDObject(objs, "{fwbootmgr}")
			if got := fw.Fields["displayorder"]; !reflect.DeepEqual(got, []string{"{bootmgr}", testWootcGUID}) {
				t.Errorf("displayorder = %v", got)
			}
			if got := fw.Fields["bootsequence"]; !reflect.DeepEqual(got, []string{testWootcGUID}) {
				t.Errorf("bootsequence = %v", got)
			}
			if got := wootcEntryIDs(objs, ""); !reflect.DeepEqual(got, []string{testWootcGUID}) {
				t.Errorf("wootc entries = %v", got)
			}
			if got := findBCDObject(objs, testWootcGUID).first("path"); got != `\EFI\fedora\shimx64.efi` {
				t.Errorf("wootc path = %q", got)
			}
		})
	}
}

func TestPlanBootRepairOnLocalizedWindows(t *testing.T) {
	want := planBootRepair(armedObservation(localizedFirmwareDump(bcdIdentifierLabels["English"])))
	if want.BootState == BootStateUnknown {
		t.Fatalf("English dump: %+v", want)
	}
	for name, label := range bcdIdentifierLabels {
		t.Run(name, func(t *testing.T) {
			dump := localizedFirmwareDump(label)
			entries := parseBCDEntries(dump)
			var ids []string
			for _, e := range entries {
				ids = append(ids, e.ID)
			}
			if !reflect.DeepEqual(ids, []string{"{fwbootmgr}", "{bootmgr}", testWootcGUID}) {
				t.Fatalf("ids = %v", ids)
			}
			if entries[2].Description != "wootc" || !reflect.DeepEqual(entries[2].Fields["path"], []string{`\EFI\fedora\shimx64.efi`}) {
				t.Errorf("wootc entry = %+v", entries[2])
			}
			if got := planBootRepair(armedObservation(dump)); !reflect.DeepEqual(got, want) {
				t.Errorf("report = %+v\nwant     %+v", got, want)
			}
		})
	}
}

// Only the first line of a section names the object. Other elements also hold
// a braced identifier, and must never be taken for one.
func TestBCDParsersTakeOnlyTheFirstLineAsIdentifier(t *testing.T) {
	const rest = "default                 {current}\r\nresumeobject            " + testForeignGUID + "\r\n"
	const heading = "Windows-Start-Manager\r\n---------------------\r\n"

	objs := parseBCDEnum(heading + "Bezeichner              {bootmgr}\r\n" + rest)
	if len(objs) != 1 || objs[0].ID != "{bootmgr}" || objs[0].first("default") != "{current}" {
		t.Errorf("parseBCDEnum = %+v", objs)
	}
	entries := parseBCDEntries(heading + "Bezeichner              {bootmgr}\r\n" + rest)
	if len(entries) != 1 || entries[0].ID != "{bootmgr}" {
		t.Errorf("parseBCDEntries = %+v", entries)
	}

	// A section whose first line is no identifier has no known object.
	noID := heading + "timeout                 0\r\n" + rest
	if objs := parseBCDEnum(noID); len(objs) != 0 {
		t.Errorf("parseBCDEnum without an identifier line = %+v", objs)
	}
	if entries := parseBCDEntries(noID); len(entries) != 1 || entries[0].ID != "" {
		t.Errorf("parseBCDEntries without an identifier line = %+v", entries)
	}
}
