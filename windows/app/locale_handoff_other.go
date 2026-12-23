//go:build !windows

package main

// windowsLocale: dev builds have no Windows language to read.
func windowsLocale() LocaleHandoff { return localeHandoffFor("") }
