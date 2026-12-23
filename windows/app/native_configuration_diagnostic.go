package main

import (
	"errors"
	"fmt"
	"time"
)

// The server selects this projection only for the failing current configuration
// request. It cannot establish configuration success or install authority.
func nativeConfigurationFailureData(err error) any {
	var failure interface{ nativeConfigurationDiagnostic() any }
	if errors.As(err, &failure) {
		return failure.nativeConfigurationDiagnostic()
	}
	return nil
}

var nativeConfigurationPhases = []string{"root-enumeration", "initial-selection", "storage-first-query", "storage-capacity", "metadata-read", "metadata-root-audit", "catalogue-policy", "metadata-revalidation", "storage-second-query", "storage-identity-reread", "final-selection"}

type nativeConfigurationTiming struct {
	started, last time.Time
	phase         string
	durations     map[string]int64
}

func newNativeConfigurationTiming() *nativeConfigurationTiming {
	now := time.Now()
	durations := map[string]int64{}
	for _, phase := range nativeConfigurationPhases {
		durations[phase] = 0
	}
	return &nativeConfigurationTiming{started: now, last: now, phase: nativeConfigurationPhases[0], durations: durations}
}
func (t *nativeConfigurationTiming) mark(phase string) {
	now := time.Now()
	t.durations[t.phase] += now.Sub(t.last).Milliseconds()
	t.last = now
	t.phase = phase
}
func (t *nativeConfigurationTiming) finish() (string, int64, map[string]int64) {
	now := time.Now()
	t.durations[t.phase] += now.Sub(t.last).Milliseconds()
	result := map[string]int64{}
	for phase, duration := range t.durations {
		result[phase] = duration
	}
	return t.phase, now.Sub(t.started).Milliseconds(), result
}

// nativeStorageObservationFailure is untagged so that the exit record
// (native_exit_record.go) can name its facts and be tested on any system.
type nativeStorageObservationFailure struct {
	PreparedParentExited, PreparedJobDrained, PreparedStreamsDrained, PreparedForcedCleanup bool
	ExitCode                                                                                int
	Stdout, Stderr                                                                          []byte
	Phase, AuditStage, ContextState                                                         string
	CommandAttempted, CommandStarted, WaitCompleted                                         bool
	CommandPID                                                                              int
	DeadlineExceeded                                                                        bool
	AuditMilliseconds, CommandMilliseconds                                                  int64
	CallPhase                                                                               string
	CallMilliseconds                                                                        int64
	PhaseTimings                                                                            map[string]int64
	// cause is the engine's own error when no storage command failed. It is for
	// the exit record only: Error and the diagnostic leave it out.
	cause string
}

func (e *nativeStorageObservationFailure) Error() string {
	return "storage observation command refused"
}

// exitFacts are the bounded facts behind the constant Error text, for the exit
// record. The captured streams stay out.
func (e *nativeStorageObservationFailure) exitFacts() string {
	facts := fmt.Sprintf("[call=%s ms=%d child=%s audit=%s context=%s deadline=%t exit=%d]",
		e.CallPhase, e.CallMilliseconds, e.Phase, e.AuditStage, e.ContextState, e.DeadlineExceeded, e.ExitCode)
	if e.cause != "" {
		facts += " " + e.cause
	}
	return facts
}
