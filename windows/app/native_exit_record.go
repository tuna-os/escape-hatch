package main

import (
	"bytes"
	"encoding/json"
	"os"
	"regexp"
	"strings"
	"sync"
	"time"
)

// nativeExitRecordName is where a --then-install engine records, in E2E drive
// mode, how far its install connection got and why it ended. The drive channel
// runs over the assessment connection, which ends with the install session, so
// the shell cannot report a refusal itself (run 51102368044).
const nativeExitRecordName = "e2e-engine-exit.json"

const nativeExitTextLimit = 300

// How far the install connection got. run-e2e.sh (lib/standard-user.sh)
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
}

// newNativeExitRecorder returns nil outside E2E drive mode.
func newNativeExitRecorder(path, session string) *nativeExitRecorder {
	if os.Getenv("WOOTC_E2E_DRIVE") != "1" {
		return nil
	}
	return &nativeExitRecorder{path: path, session: session, stage: nativeExitWaiting}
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

// refuse records why the plan check refused, or why a granted plan did not
// start: that one keeps its stage.
func (recorder *nativeExitRecorder) refuse(err error) {
	if recorder == nil || err == nil {
		return
	}
	recorder.mu.Lock()
	defer recorder.mu.Unlock()
	if recorder.final {
		return
	}
	stage := nativeExitPlanRefused
	if recorder.stage == nativeExitPlanGranted || recorder.stage == nativeExitConfirmed {
		stage = recorder.stage
	}
	recorder.final = true
	recorder.write(stage, err.Error())
}

// end records what the install connection returned. A close without an error
// is normal only after the confirmation; before it, the text says where the
// shell gave up.
func (recorder *nativeExitRecorder) end(err error) {
	if recorder == nil {
		return
	}
	recorder.mu.Lock()
	defer recorder.mu.Unlock()
	if recorder.final {
		return
	}
	recorder.final = true
	switch {
	case err != nil:
		recorder.write(recorder.stage, err.Error())
	case recorder.stage == nativeExitConfirmed:
		recorder.write(nativeExitEnded, "")
	default:
		recorder.write(nativeExitEnded, "the shell closed the install session before a confirmation; last stage: "+recorder.stage)
	}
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
