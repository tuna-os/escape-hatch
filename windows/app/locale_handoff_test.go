package main

import (
	"encoding/json"
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"testing"
)

// The deployer reads locale.json (slurp_recipe_settings in deploy.sh);
// tests/unit/settings-carry.bats feeds it this same golden, so the keys
// cannot drift apart.
func TestWriteLocaleHandoffMatchesTheDeployerGolden(t *testing.T) {
	root := t.TempDir()
	if err := writeLocaleHandoff(root, localeHandoffFor("de-DE\r\n")); err != nil {
		t.Fatal(err)
	}
	got, err := os.ReadFile(filepath.Join(root, "install", "locale.json"))
	if err != nil {
		t.Fatal(err)
	}
	golden, err := os.ReadFile("../tests/unit/fixtures/locale-handoff/german.json")
	if err != nil {
		t.Fatal(err)
	}
	var gotValue, wantValue map[string]any
	if err := json.Unmarshal(got, &gotValue); err != nil {
		t.Fatal(err)
	}
	if err := json.Unmarshal(golden, &wantValue); err != nil {
		t.Fatal(err)
	}
	if !reflect.DeepEqual(gotValue, wantValue) {
		t.Fatalf("locale.json = %s, want %s", got, golden)
	}
}

// PowerShell writes errors to the same output as the tag.
func TestLocaleHandoffForRefusesWhatIsNotALanguageTag(t *testing.T) {
	for _, out := range []string{"", "Cannot index into a null array.", "de-DE\nfr-FR", "-DE"} {
		if got := localeHandoffFor(out); got != (LocaleHandoff{SchemaVersion: 1}) {
			t.Errorf("localeHandoffFor(%q) = %+v, want no language", out, got)
		}
	}
	if got := localeHandoffFor("zh-Hant-TW"); got.Language != "zh-Hant-TW" || got.KeyboardLayout == "" {
		t.Errorf("localeHandoffFor(zh-Hant-TW) = %+v", got)
	}
}

// Get-WinUserLanguageList answers for the account that runs it. An engine
// that an administrator elevated for a standard account must read the
// standard account's hive.
func TestLanguageTagScriptForReadsTheMigratingPersonsLanguage(t *testing.T) {
	if got := languageTagScriptFor(`HKCU:`); !strings.Contains(got, "Get-WinUserLanguageList") {
		t.Fatalf("the person's own engine must ask Windows:\n%s", got)
	}
	hive := `Registry::HKEY_USERS\S-1-5-21-3033411054-3663689035-3160468091-1001`
	got := languageTagScriptFor(hive)
	if strings.Contains(got, "Get-WinUserLanguageList") || !strings.Contains(got, `'`+hive+`\Control Panel\International\User Profile'`) {
		t.Fatalf("script does not read the person's hive:\n%s", got)
	}
	for _, bad := range []string{"", `Registry::HKEY_USERS\S-1'; Remove-Item C:\`, "HKU\\x`$(evil)"} {
		if got := languageTagScriptFor(bad); got != "" {
			t.Fatalf("hive %q: no language must be read:\n%s", bad, got)
		}
	}
}
