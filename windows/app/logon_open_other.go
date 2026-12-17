//go:build !windows

package main

// nativeShellRecord: the native app is Windows-only.
func nativeShellRecord(string) (string, string) { return "", "" }

// openAppAtLogon: there is no Windows logon to open the app at.
func openAppAtLogon() (string, error) { return "", nil }
