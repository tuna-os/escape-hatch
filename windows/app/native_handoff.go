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
// (ADR 0006, decision 2): the assessment session, and at most one
// install-purpose session on a new pipe. The install pipe is listened on while
// the assessment connection is still open, so the shell keeps its assessment
// connection (reads and the drive channel) when it asks for the install.
// Nothing carries over: each session builds its own state. A failed assessment
// ends the process and any install session. After the assessment closes, an
// install connection that does not arrive within idle ends the process. When
// the install session ends, the process ends, and so does an assessment still
// open. The connect context of install ends the wait for the connection only.
func runNativeSessions(ctx context.Context, assessment func(context.Context) error, install func(ctx, connect context.Context) error, idle time.Duration) error {
	assessCtx, cancelAssess := context.WithCancel(ctx)
	defer cancelAssess()
	installCtx, cancelInstall := context.WithCancel(ctx)
	defer cancelInstall()
	connect, cancelConnect := context.WithCancel(installCtx)
	defer cancelConnect()
	installed := make(chan error, 1)
	go func() {
		err := install(installCtx, connect)
		cancelAssess()
		installed <- err
	}()
	err := assessment(assessCtx)
	if err != nil && ctx.Err() == nil && assessCtx.Err() == nil {
		// The assessment itself failed: serve no install.
		cancelInstall()
		<-installed
		return err
	}
	// The assessment closed, or the install session ended first. Wait idle for
	// the install connection; one that connected is served to its end.
	timer := time.AfterFunc(idle, cancelConnect)
	defer timer.Stop()
	return <-installed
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
