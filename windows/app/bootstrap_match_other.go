//go:build !windows

package main

import "context"

// readComputerIdentity reads nothing outside Windows.
func readComputerIdentity(context.Context) computerIdentity { return computerIdentity{} }
