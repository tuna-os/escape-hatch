package main

import (
	"fmt"
	"os"
	"path/filepath"
	"regexp"
	"strings"

	"github.com/tuna-os/wootc/slurp"
)

// LocaleHandoff is <storage root>\wootc\install\locale.json: the Windows
// language (a BCP-47 tag) and the XKB layout derived from it, for the
// deployer. It is written on every install. slurp.json is not: its presence
// tells the installed system to apply the Windows look, which is a choice.
// Both values are empty when Windows named no language.
type LocaleHandoff struct {
	SchemaVersion  int    `json:"schemaVersion"`
	Language       string `json:"language"`
	KeyboardLayout string `json:"keyboardLayout"`
}

var languageTagPattern = regexp.MustCompile(`^[A-Za-z]{2,3}(-[A-Za-z0-9]{1,8})*$`)

// localeHandoffFor is the record for what languageTagScriptFor printed.
// PowerShell errors arrive in the same output, so only a tag is accepted.
func localeHandoffFor(output string) LocaleHandoff {
	tag := strings.TrimSpace(output)
	if !languageTagPattern.MatchString(tag) {
		return LocaleHandoff{SchemaVersion: 1}
	}
	return LocaleHandoff{SchemaVersion: 1, Language: tag, KeyboardLayout: slurp.XKBFromLanguageTag(tag)}
}

// languageTagScriptFor prints the first language of the migrating person,
// whose registry hive personHKCU names. Get-WinUserLanguageList answers for
// the account that runs it, so for another person the script reads the list
// Windows keeps in their hive. An unknown hive ("") gives no script.
func languageTagScriptFor(hive string) string {
	switch {
	case hive == `HKCU:`:
		return `(Get-WinUserLanguageList)[0].LanguageTag`
	case hive == "" || strings.ContainsAny(hive, "'\r\n`$\""):
		return ""
	}
	return `@((Get-ItemProperty -LiteralPath '` + hive +
		`\Control Panel\International\User Profile' -Name Languages -ErrorAction SilentlyContinue).Languages)[0]`
}

// writeLocaleHandoff writes <root>\install\locale.json.
func writeLocaleHandoff(root string, handoff LocaleHandoff) error {
	dir := filepath.Join(root, "install")
	if err := os.MkdirAll(dir, 0o755); err != nil {
		return fmt.Errorf("mkdir %s: %w", dir, err)
	}
	return marshalJSONToFile(filepath.Join(dir, "locale.json"), handoff)
}
