//go:build windows

package main

import (
	"context"
	"time"
)

func readComputerIdentity(ctx context.Context) computerIdentity {
	ctx, cancel := context.WithTimeout(ctx, time.Minute)
	defer cancel()
	out, err := runPowerShellContext(ctx, computerIdentityScript)
	if err != nil {
		return computerIdentity{}
	}
	return parseComputerIdentity(out)
}
