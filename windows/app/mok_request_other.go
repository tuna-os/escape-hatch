//go:build !windows

package main

// The firmware's MOK variables are only written from Windows.

func writeMokObservationAtStartup(root string, needsMok bool) { clearMokObservationIn(root) }

func prepareMokRetry(root, imageRef string) (bool, error) { return false, nil }
