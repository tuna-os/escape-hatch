package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"regexp"
	"sort"
	"strings"
	"sync"
	"time"
)

// nativeExitRecordName is where a --then-install engine records, in E2E drive
// mode, how far its install connection got and why it ended. The drive channel
// runs over the assessment connection, which ends with the install session, so
// the shell cannot report a refusal itself (run 51102368044).
const nativeExitRecordName = "e2e-engine-exit.json"

// Long enough for the longest refusal a harness cell reads in full
// (checkSecureBootChain).
const nativeExitTextLimit = 1000

// How far the install connection got. run-e2e.sh (lib/gui-native.sh)
// accepts exactly these.
const (
	nativeExitWaiting     = "waiting"      // listening, no client yet
	nativeExitConnected   = "connected"    // a client opened the pipe
	nativeExitHandshake   = "handshake"    // its hello was read and is checked
	nativeExitReady       = "ready"        // the session serves requests
	nativeExitPlanRefused = "plan-refused" // the plan check refused
	nativeExitPlanGranted = "plan-granted" // the plan waits for its confirmation
	nativeExitConfirmed   = "confirmed"    // the install started
	nativeExitEnded       = "ended"        // the shell closed the session
)

type nativeExitRecord struct {
	SchemaVersion int    `json:"schemaVersion"`
	Session       string `json:"session"` // the assessment session
	Stage         string `json:"stage"`
	Error         string `json:"error"`
	At            string `json:"at"`
}

// nativeExitRecorder writes that record. It is evidence, never a gate: a nil
// recorder does nothing and a failed write changes nothing.
type nativeExitRecorder struct {
	mu            sync.Mutex
	path, session string
	stage         string
	final         bool
	secrets       []string
	cause         error        // see because
	shell         func() error // an error once the shell process is gone
}

// newNativeExitRecorder returns nil outside E2E drive mode.
func newNativeExitRecorder(path, session string, shell func() error) *nativeExitRecorder {
	if os.Getenv("WOOTC_E2E_DRIVE") != "1" {
		return nil
	}
	return &nativeExitRecorder{path: path, session: session, stage: nativeExitWaiting, shell: shell}
}

// hide keeps these values out of every later text.
func (recorder *nativeExitRecorder) hide(secrets ...string) {
	if recorder == nil {
		return
	}
	recorder.mu.Lock()
	defer recorder.mu.Unlock()
	for _, secret := range secrets {
		if secret != "" {
			recorder.secrets = append(recorder.secrets, secret)
		}
	}
	// Longest first: one secret can contain another, and removing the short
	// one first would leave the rest of the long one.
	sort.Slice(recorder.secrets, func(i, j int) bool { return len(recorder.secrets[i]) > len(recorder.secrets[j]) })
}

// reach records progress. Nothing follows the first refusal, failure or end.
func (recorder *nativeExitRecorder) reach(stage string) {
	if recorder == nil {
		return
	}
	recorder.mu.Lock()
	defer recorder.mu.Unlock()
	if !recorder.final {
		recorder.write(stage, "")
	}
}

// because keeps the cause that a later general sentence hides, for example
// "native install observations changed". A nil error clears it.
func (recorder *nativeExitRecorder) because(err error) {
	if recorder == nil {
		return
	}
	recorder.mu.Lock()
	defer recorder.mu.Unlock()
	recorder.cause = err
}

// refuse records why the plan check refused, or why a granted plan did not
// start: that one keeps its stage. A check that was cancelled refused nothing,
// so it keeps its stage too.
func (recorder *nativeExitRecorder) refuse(err error) {
	if recorder == nil || err == nil {
		return
	}
	recorder.mu.Lock()
	defer recorder.mu.Unlock()
	err = recorder.withCause(err)
	switch {
	case nativeExitCancelled(err):
		recorder.finish(recorder.stage, recorder.withShell(err))
	case recorder.stage == nativeExitPlanGranted || recorder.stage == nativeExitConfirmed:
		recorder.finish(recorder.stage, err)
	default:
		recorder.finish(nativeExitPlanRefused, err)
	}
}

// watchAssessment records a failed assessment before runNativeSessions sees
// it and cancels the install. An assessment that was itself cancelled did not
// fail: the install session ended first.
func (recorder *nativeExitRecorder) watchAssessment(assessment func(context.Context) error) func(context.Context) error {
	return func(ctx context.Context) error {
		err := assessment(ctx)
		if recorder != nil && err != nil && ctx.Err() == nil {
			recorder.mu.Lock()
			defer recorder.mu.Unlock()
			recorder.finish(recorder.stage, recorder.withShell(fmt.Errorf("the assessment session failed: %w", err)))
		}
		return err
	}
}

// end records what the install connection returned. A close without an error
// is normal only after the confirmation; before it, the text says where the
// shell gave up. A shell process that is gone is named in every case.
func (recorder *nativeExitRecorder) end(err error) {
	if recorder == nil {
		return
	}
	recorder.mu.Lock()
	defer recorder.mu.Unlock()
	if err != nil {
		err = recorder.withCause(err)
	}
	err = recorder.withShell(err)
	switch {
	case err != nil:
		recorder.finish(recorder.stage, err)
	case recorder.stage == nativeExitConfirmed:
		recorder.finish(nativeExitEnded, nil)
	default:
		recorder.finish(nativeExitEnded, errors.New("the shell closed the install session before a confirmation; last stage: "+recorder.stage))
	}
}

func (recorder *nativeExitRecorder) withCause(err error) error {
	if recorder.cause == nil || errors.Is(err, recorder.cause) {
		return err
	}
	return fmt.Errorf("%w: %w", err, recorder.cause)
}

// withShell puts the end of the shell process, if it has ended, before what
// that looked like to the engine: a cancelled read, a broken pipe or a close.
func (recorder *nativeExitRecorder) withShell(err error) error {
	if recorder.shell == nil {
		return err
	}
	gone := recorder.shell()
	switch {
	case gone == nil:
		return err
	case err == nil:
		return fmt.Errorf("the shell process: %w", gone)
	}
	return fmt.Errorf("the shell process: %w; %w", gone, err)
}

// finish writes the one refusal, failure or end that is kept.
func (recorder *nativeExitRecorder) finish(stage string, err error) {
	if recorder.final {
		return
	}
	recorder.final = true
	text := ""
	if err != nil {
		text = err.Error()
		var failure *nativeStorageObservationFailure
		if errors.As(err, &failure) {
			text += " " + failure.exitFacts()
		}
	}
	recorder.write(stage, text)
}

func nativeExitCancelled(err error) bool {
	var failure *nativeStorageObservationFailure
	return errors.Is(err, context.Canceled) || (errors.As(err, &failure) && failure.ContextState == "canceled")
}

var nativeExitSID = regexp.MustCompile(`S-1-[0-9-]+`)

func (recorder *nativeExitRecorder) write(stage, text string) {
	recorder.stage = stage
	for _, secret := range recorder.secrets {
		text = strings.ReplaceAll(text, secret, "(removed)")
	}
	text = nativeExitSID.ReplaceAllString(text, "(removed)")
	if runes := []rune(text); len(runes) > nativeExitTextLimit {
		text = string(runes[:nativeExitTextLimit])
	}
	data, err := json.Marshal(nativeExitRecord{
		SchemaVersion: 1, Session: recorder.session, Stage: stage, Error: text,
		At: time.Now().UTC().Format(time.RFC3339Nano),
	})
	if err != nil {
		return
	}
	// Windows refuses the rename while the harness has the old file open, and
	// a refusal is written only once: try again for a moment.
	for range 5 {
		staged, ok := stageE2EFile(recorder.path, string(data))
		if !ok {
			return
		}
		commitE2EFile(staged, recorder.path)
		if written, err := os.ReadFile(recorder.path); err == nil && bytes.Equal(written, data) {
			return
		}
		time.Sleep(50 * time.Millisecond)
	}
}
