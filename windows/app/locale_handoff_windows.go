//go:build windows

package main

// windowsLocale reads the migrating person's language from Windows. A
// failure gives a record without a language.
func windowsLocale() LocaleHandoff {
	script := languageTagScriptFor(personHKCU())
	if script == "" {
		return localeHandoffFor("")
	}
	out, err := runPowerShellOutput(script)
	if err != nil {
		return localeHandoffFor("")
	}
	return localeHandoffFor(out)
}
