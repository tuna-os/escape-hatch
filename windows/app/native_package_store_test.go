package main

import "testing"

const storeTestPackage = `C:\Program Files\WindowsApps\EscapeHatch.EscapeHatch_0.0.1.0_x64__fjygz19jrdjsa`

func TestStorePackageDirectoryIsExact(t *testing.T) {
	for _, tc := range []struct {
		name, directory, drive string
		want                   bool
	}{
		{"installed package", storeTestPackage, "C:", true},
		{"other letter case", `c:\PROGRAM FILES\windowsapps\escapehatch.escapehatch_0.0.1.0_x64__FJYGZ19JRDJSA`, "C:", true},
		{"other system drive", `D:` + storeTestPackage[2:], "D:", true},
		{"not the system drive", `D:` + storeTestPackage[2:], "C:", false},
		{"no system drive", storeTestPackage[2:], "", false},
		{"below the package", storeTestPackage + `\Assets`, "C:", false},
		{"nested folder", `C:\Program Files\WindowsApps\x\EscapeHatch.EscapeHatch_0.0.1.0_x64__fjygz19jrdjsa`, "C:", false},
		{"WindowsApps itself", `C:\Program Files\WindowsApps`, "C:", false},
		{"other parent", `C:\ProgramData\EscapeHatch.EscapeHatch_0.0.1.0_x64__fjygz19jrdjsa`, "C:", false},
		{"parent with a longer name", `C:\Program Files\WindowsApps2\EscapeHatch.EscapeHatch_0.0.1.0_x64__fjygz19jrdjsa`, "C:", false},
		{"other publisher", `C:\Program Files\WindowsApps\EscapeHatch.EscapeHatch_0.0.1.0_x64__aaaaaaaaaaaaa`, "C:", false},
		{"other name", `C:\Program Files\WindowsApps\Other.App_0.0.1.0_x64__fjygz19jrdjsa`, "C:", false},
		{"no version", `C:\Program Files\WindowsApps\EscapeHatch.EscapeHatch__fjygz19jrdjsa`, "C:", false},
		// Unicode case folding maps U+017F to "s"; Windows path names do not.
		{"non-ASCII look-alike", `C:\Program File` + "\u017f" + `\WindowsApps\EscapeHatch.EscapeHatch_0.0.1.0_x64__fjygz19jrdjsa`, "C:", false},
	} {
		t.Run(tc.name, func(t *testing.T) {
			if got := isStorePackageDirectory(tc.directory, tc.drive); got != tc.want {
				t.Fatalf("isStorePackageDirectory(%q, %q) = %v", tc.directory, tc.drive, got)
			}
		})
	}
}

func TestStoreOwnedFilesAreAcceptedOnlyInTheStorePackage(t *testing.T) {
	for _, name := range []string{"AppxManifest.xml", "AppxBlockMap.xml", "AppxSignature.p7x", "[Content_Types].xml", "AppxMetadata/CodeIntegrity.cat"} {
		if !mayBeUnrecorded(storeTestPackage, "C:", name) {
			t.Errorf("%s refused in the package", name)
		}
		if mayBeUnrecorded(`C:\Program Files\wootc Native\tunaos\bundle`, "C:", name) {
			t.Errorf("%s accepted outside WindowsApps", name)
		}
	}
	for _, name := range []string{"foreign.dll", "appxmanifest.xml", "Assets/AppxManifest.xml", "AppxMetadata/other.cat", "CodeIntegrity.cat", ""} {
		if mayBeUnrecorded(storeTestPackage, "C:", name) || mayBeUnrecorded(`C:\ProgramData\x`, "C:", name) {
			t.Errorf("%q accepted", name)
		}
	}
}

func TestConditionalRulesAreJudgedOnlyFromWindowsAppsDown(t *testing.T) {
	for path, want := range map[string]bool{
		`C:\`:                          false,
		`C:\Program Files`:             false,
		`C:\Program Files\WindowsApps`: true,
		storeTestPackage:               true,
		storeTestPackage + `\Assets`:   true,
		`C:\Program Files\WindowsApps\Other.App_1_x64__a`: false,
		storeTestPackage + `2`:                            false,
		`C:\wootc`:                                        false,
	} {
		if got := judgesConditionalRules(storeTestPackage, path, "C:"); got != want {
			t.Errorf("%s: %v", path, got)
		}
		if judgesConditionalRules(`C:\Program Files\wootc Native\tunaos\bundle`, path, "C:") {
			t.Errorf("%s: judged for another package folder", path)
		}
	}
}
