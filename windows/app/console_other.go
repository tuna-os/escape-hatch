//go:build !windows

package main

import "io"

func attachParentConsole() {}

// disableConsoleEcho has nothing to switch off here: no terminal of this
// build reads a password from a Windows console.
func disableConsoleEcho(io.Reader) (func(), error) { return func() {}, nil }
