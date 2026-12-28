//go:build windows

package main

import (
	"bufio"
	"context"
	"flag"
	"fmt"
	"io"
	"os"
	"os/signal"
	"path/filepath"
	"strings"
	"time"

	"golang.org/x/sys/windows"
)

func runNativeServe(args []string) int {
	flags := flag.NewFlagSet("native-serve", flag.ContinueOnError)
	flags.SetOutput(io.Discard)
	var session, purpose string
	var sourcePID uint
	var thenInstall bool
	flags.StringVar(&session, "session", "", "native session")
	flags.UintVar(&sourcePID, "source-pid", 0, "retained source process")
	flags.StringVar(&purpose, "purpose", "", "native session purpose")
	flags.BoolVar(&thenInstall, "then-install", false, "serve one install session after the assessment")
	if len(args) < 2 || flags.Parse(args[2:]) != nil || len(flags.Args()) != 0 ||
		!lowerHexLength(session, 32) || sourcePID == 0 || uint64(sourcePID) > 0xffffffff ||
		(purpose != "" && purpose != nativePurposeInstall) || (thenInstall && purpose != "") {
		fmt.Fprintln(os.Stderr, "native-serve: invalid launch arguments")
		return 1
	}
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt)
	defer stop()
	if err := serveNativeSession(ctx, uint32(sourcePID), session, purpose, thenInstall); err != nil {
		fmt.Fprintf(os.Stderr, "native-serve: %v\n", err)
		return 1
	}
	return 0
}

// serveNativeSession serves the shell's connection. With thenInstall, the same
// elevated process then waits for one more connection, a new install-purpose
// session (ADR 0006, decision 2), so the person is asked for permission once.
func serveNativeSession(ctx context.Context, sourcePID uint32, session, purpose string, thenInstall bool) error {
	source, err := observeNativeProcessPeer(sourcePID)
	if err != nil {
		return err
	}
	defer source.close()
	engine, err := observeNativeProcessPeer(uint32(os.Getpid()))
	if err != nil {
		return err
	}
	defer engine.close()
	// The engine serves its own account's shell, or the shell of a standard
	// account whose administrator typed their password at the UAC prompt.
	// An administrator's shell never gets another administrator's engine.
	account, err := nativeEngineAccountFor(nativeAccountFacts{
		SourceSID: source.userSID, EngineSID: engine.userSID,
		SourceSession: source.sessionID, EngineSess: engine.sessionID,
		SourceStandard: source.standard, EngineElevated: engine.elevated,
	})
	if err != nil {
		return err
	}
	enginePath, err := os.Executable()
	if err != nil {
		return err
	}
	if !thenInstall {
		return serveNativeConnection(ctx, source, engine, account, enginePath, `\\.\pipe\wootc-preview-`+session, session, "", purpose, 15*time.Second, ctx, nil)
	}
	exit := newNativeExitRecorder(e2eDrivePath(nativeExitRecordName), session, source.checkAlive)
	return runNativeSessions(ctx,
		exit.watchAssessment(func(ctx context.Context) error {
			return serveNativeConnection(ctx, source, engine, account, enginePath, `\\.\pipe\wootc-preview-`+session, session, "", "", 15*time.Second, ctx, nil)
		}),
		func(ctx, connect context.Context) error {
			exit.reach(nativeExitWaiting)
			// A shell that exits ends the wait at once.
			waitCtx, cancelWait := context.WithCancel(connect)
			defer cancelWait()
			go func() {
				ticker := time.NewTicker(250 * time.Millisecond)
				defer ticker.Stop()
				for {
					select {
					case <-waitCtx.Done():
						return
					case <-ticker.C:
						if source.checkAlive() != nil {
							cancelWait()
							return
						}
					}
				}
			}()
			err := serveNativeConnection(ctx, source, engine, account, enginePath, `\\.\pipe\wootc-preview-`+nativeInstallPipeSession(session), "", session, nativePurposeInstall, 0, waitCtx, exit)
			exit.end(err)
			return err
		}, nativeInstallIdle)
}

// serveNativeConnection serves one authenticated pipe connection with its own
// state. A non-empty session is the id the hello must carry. An empty one is
// the install connection: the hello names a new id, never assessmentSession.
// exit records how far that connection got in E2E drive mode; it may be nil.
func serveNativeConnection(ctx context.Context, source, engine *nativeProcessPeer, account nativeEngineAccount, enginePath, name, session, assessmentSession, purpose string, connectTimeout time.Duration, connectParent context.Context, exit *nativeExitRecorder) error {
	// Every connection checks the protected package and the source process's
	// image path again, as the first one did.
	manifest, err := readNativePackage(enginePath)
	if err != nil {
		return err
	}
	expectedShell := filepath.Join(filepath.Dir(enginePath), "Wootc.Shell.exe")
	if !strings.EqualFold(filepath.Clean(source.imagePath), filepath.Clean(expectedShell)) {
		return fmt.Errorf("native source process is outside this protected package")
	}
	pipe, err := createNativePipe(name, source)
	if err != nil {
		return err
	}
	rawOwned := true
	defer func() {
		if rawOwned {
			windows.CloseHandle(pipe)
		}
	}()
	// No timeout: the install pipe is listened on while the assessment is open,
	// and runNativeSessions ends the wait once the assessment has closed.
	connectCtx, cancel := context.WithCancel(connectParent)
	if connectTimeout > 0 {
		cancel()
		connectCtx, cancel = context.WithTimeout(connectParent, connectTimeout)
	}
	err = connectNativePipe(connectCtx, pipe)
	cancel()
	if err != nil {
		return fmt.Errorf("native shell connection: %w", err)
	}
	exit.reach(nativeExitConnected)
	connection := os.NewFile(uintptr(pipe), name)
	if connection == nil {
		return fmt.Errorf("native pipe handle could not become a connection")
	}
	rawOwned = false
	defer connection.Close()
	handshakeDeadline := time.Now().Add(10 * time.Second)
	if err := connection.SetDeadline(handshakeDeadline); err != nil {
		return fmt.Errorf("native handshake requires bounded pipe IO: %w", err)
	}
	reader := bufio.NewReaderSize(connection, nativeHandshakeLimit)
	hello, err := readNativeHandshake(reader)
	if err != nil {
		return err
	}
	exit.reach(nativeExitHandshake)
	if session == "" {
		if session, err = nativeInstallSessionID(hello, assessmentSession); err != nil {
			return err
		}
	}
	if err := validateNativeHandshake(hello, session, manifest.BuildID, manifest.BrandID); err != nil {
		return err
	}
	if err := verifyNativePipeClient(pipe, source); err != nil {
		return err
	}
	// An install-purpose session binds its one-shot consent to the original
	// user (#606). Capture follows the package, handshake and pipe-client
	// checks, so it binds only this shell. For a standard account the
	// engine runs as the administrator, so the person is captured from the
	// shell's own token through the pipe (captureNativeOriginalUserFromPipe),
	// for the assessment too: the plan's account and profiles are theirs.
	var installUser *nativeOriginalUser
	switch {
	case account == nativeEngineForStandardAccount:
		installUser, err = captureNativeOriginalUserFromPipe(pipe, source, engine)
		if err != nil {
			return err
		}
		defer installUser.close()
		setMigratingPerson(installUser)
		// Deferred after close is registered, so it runs first: no
		// collector holds the token when it closes.
		defer releaseMigratingPerson(installUser)
	case purpose == nativePurposeInstall:
		installUser, err = captureNativeOriginalUser(source, engine)
		if err != nil {
			return err
		}
		defer installUser.close()
	}
	// All preparation runs within the existing handshake deadline. Selection
	// audits only; it never creates roots, changes ACLs, or starts file logging.
	startupCtx, cancelStartup := context.WithDeadline(ctx, handshakeDeadline)
	defer cancelStartup()
	app := NewApp()
	syncWriter := &synchronizedWriter{out: connection}
	var dispatcher *Server
	var selectedRoot string
	var selectedFound bool
	err = prepareNativeAssessment(startupCtx, hello, connection, func(readCtx context.Context) (bool, error) {
		_, root, found, err := selectWindowsStatusState(readCtx, true)
		exit.because(err) // the startup answers with one general sentence
		if err == nil {
			selectedRoot, selectedFound = root, found
		}
		return found, err
	}, func(found bool) error {
		if found {
			setStorageDrive(filepath.VolumeName(selectedRoot)[:1])
		}
		app.ctx = ctx
		app.SetEmitter(newStdioEmitter(syncWriter))
		app.setStatus(InstallStatus{Existing: found})
		return nil
	}, func() error {
		observe := func(readCtx context.Context) (NativeConfigurationSnapshot, error) {
			return observeWindowsNativeConfiguration(readCtx, selectedRoot, selectedFound)
		}
		validateSelection := func(readCtx context.Context) error {
			_, root, currentFound, err := selectWindowsStatusState(readCtx, true)
			if err != nil {
				// The response stays general; the exit record keeps the cause.
				return fmt.Errorf("native installation observation changed: %w", err)
			}
			if currentFound != selectedFound || root != selectedRoot {
				return fmt.Errorf("native installation observation changed")
			}
			return nil
		}
		if purpose == nativePurposeInstall {
			prepare := newWindowsNativeInstallPrepare(ctx, app, installUser, session, manifest.BrandID, observe, validateSelection, exit)
			dispatcher = newNativeInstallServer(app, syncWriter, newNativeInstallSession(prepare, app.StartInstall).withExitRecord(exit).withReboot(app.Reboot).withMaintenance(newWindowsNativeMaintenanceHost(app, installUser, session, manifest.BrandID)).withVM(newWindowsNativeVMHost(app, installUser, session, manifest.BrandID)))
		} else {
			dispatcher = newConfigurationAssessmentServer(app, syncWriter, observe)
		}
		dispatcher.strictStartup = true
		dispatcher.startupValidate = validateSelection
		return nil
	})
	if err != nil {
		return err
	}
	if err := connection.SetDeadline(time.Time{}); err != nil {
		return err
	}
	exit.reach(nativeExitReady)
	runCtx, cancelRun := context.WithCancel(ctx)
	defer cancelRun()
	go func() {
		ticker := time.NewTicker(250 * time.Millisecond)
		defer ticker.Stop()
		for {
			select {
			case <-runCtx.Done():
				connection.Close()
				return
			case <-ticker.C:
				if err := source.checkAlive(); err != nil {
					cancelRun()
					connection.Close()
					return
				}
			}
		}
	}()
	app.ctx = runCtx
	return servePreparedRPC(runCtx, app, reader, syncWriter, dispatcher)
}
