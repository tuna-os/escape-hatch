package main

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"fmt"
	"time"
)

// nativeInstallIdle is how long an elevated engine waits for the install
// connection after its assessment session closed before it exits.
const nativeInstallIdle = 15 * time.Minute

// runNativeSessions sequences what one elevated engine process serves
// (ADR 0006, decision 2): the assessment session, then at most one
// install-purpose session on a new pipe. Nothing carries over: each session
// builds its own state. A failed assessment ends the process, and an install
// connection that does not arrive within idle ends it too.
func runNativeSessions(ctx context.Context, assessment func(context.Context) error, install func(ctx, connect context.Context) error, idle time.Duration) error {
	if err := assessment(ctx); err != nil {
		return err
	}
	connect, cancel := context.WithTimeout(ctx, idle)
	defer cancel()
	return install(ctx, connect)
}

// nativeInstallPipeSession names the pipe of the install connection. The shell
// derives the same name; it carries no authority, the peer checks do.
func nativeInstallPipeSession(assessment string) string {
	sum := sha256.Sum256([]byte("wootc-install-connection:" + assessment))
	return hex.EncodeToString(sum[:16])
}

// nativeInstallSessionID takes the new session id the shell names in its hello
// for the install connection. It must be well formed and never the session
// of the assessment connection.
func nativeInstallSessionID(hello nativeHandshake, assessment string) (string, error) {
	if !lowerHexLength(hello.Session, 32) || hello.Session == assessment {
		return "", fmt.Errorf("the install connection needs a new session identity")
	}
	return hello.Session, nil
}
