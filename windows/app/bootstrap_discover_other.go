//go:build !windows

package main

func windowsRemovableRoots() ([]string, error) { return nil, nil }
