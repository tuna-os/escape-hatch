//go:build !windows

package main

func windowsRemovableRoots() ([]string, error) { return nil, nil }

// noMediaError is false off Windows: only a Windows drive letter can be empty.
func noMediaError(error) bool { return false }
