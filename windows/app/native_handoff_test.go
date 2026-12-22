package main

import (
	"context"
	"errors"
	"strings"
	"sync/atomic"
	"testing"
	"time"
)

const handoffFirst = "0123456789abcdef0123456789abcdef"

func TestNativeSessionsServeOneInstallSessionThenReturn(t *testing.T) {
	var assessments, installs atomic.Int32
	installStarted := make(chan struct{})
	releaseInstall := make(chan struct{})
	installReturned := make(chan struct{})
	done := make(chan error, 1)
	go func() {
		done <- runNativeSessions(context.Background(),
			func(context.Context) error { assessments.Add(1); return nil },
			func(_, _ context.Context) error {
				installs.Add(1)
				close(installStarted)
				<-releaseInstall
				close(installReturned)
				return nil
			},
			time.Minute)
	}()
	<-installStarted
	select {
	case err := <-done:
		t.Fatalf("run returned before the install callback: %v", err)
	case <-time.After(20 * time.Millisecond):
	}
	close(releaseInstall)
	err := <-done
	select {
	case <-installReturned:
	default:
		t.Fatal("run returned before the install callback finished")
	}
	if err != nil || assessments.Load() == 0 || installs.Load() != 1 {
		t.Fatalf("assessments %d installs %d err %v", assessments.Load(), installs.Load(), err)
	}
}

func TestNativeSessionsServeNoInstallAfterAFailedAssessment(t *testing.T) {
	boom := errors.New("assessment refused")
	err := runNativeSessions(context.Background(),
		func(context.Context) error { return boom },
		func(ctx, _ context.Context) error { <-ctx.Done(); return ctx.Err() }, // ended, never served
		time.Minute)
	if !errors.Is(err, boom) {
		t.Fatalf("err %v", err)
	}
}

func TestNativeSessionsEndAnIdleEngine(t *testing.T) {
	start := time.Now()
	err := runNativeSessions(context.Background(),
		func(context.Context) error { return nil },
		func(_, connect context.Context) error { <-connect.Done(); return connect.Err() },
		30*time.Millisecond)
	if !errors.Is(err, context.Canceled) || time.Since(start) > 5*time.Second {
		t.Fatalf("idle engine did not end: %v", err)
	}
}

func TestNativeInstallPipeSessionIsNewAndDerived(t *testing.T) {
	id := nativeInstallPipeSession(handoffFirst)
	if !lowerHexLength(id, 32) || id == handoffFirst || id != nativeInstallPipeSession(handoffFirst) {
		t.Fatalf("pipe session %q", id)
	}
	// The shell derives the same name (EngineHandoffTests.cs pins this pair too).
	if id != "8ce2172e5d1509c8259044cbc839795b" {
		t.Fatalf("pipe session %q is not the one the shell opens", id)
	}
	if nativeInstallPipeSession(strings.Repeat("a", 32)) == id {
		t.Fatal("different assessments share an install pipe")
	}
}

func TestNativeInstallSessionIDRefusesTheAssessmentSession(t *testing.T) {
	fresh := strings.Repeat("b", 32)
	if got, err := nativeInstallSessionID(nativeHandshake{Session: fresh}, handoffFirst); err != nil || got != fresh {
		t.Fatalf("fresh id: %q %v", got, err)
	}
	for _, bad := range []string{handoffFirst, "", "ABC", strings.Repeat("B", 32)} {
		if _, err := nativeInstallSessionID(nativeHandshake{Session: bad}, handoffFirst); err == nil {
			t.Fatalf("session %q accepted for the install connection", bad)
		}
	}
}

// The assessment server never prepares an install, and the install server of
// the second connection starts with no grant carried from the first.
func TestNativeHandoffAssessmentCannotPrepareAndInstallStartsWithoutGrant(t *testing.T) {
	assessment := NewAssessmentServer(NewApp(), &synchronizedWriter{out: &strings.Builder{}})
	if _, rpc := assessment.dispatch(context.Background(), jsonrpcRequest{Method: "PrepareNativeInstall", Params: []byte(nativeInstallPlanFixture)}); rpc == nil || rpc.Code != errCodeMethodNotFound {
		t.Fatalf("assessment prepared an install: %v", rpc)
	}
	prepared := 0
	server := nativeInstallTestServer(t, func(InstallConfig) (nativeInstallAuthority, NativeInstallGrant, error) {
		prepared++
		return nil, NativeInstallGrant{}, errors.New("unused")
	}, func(InstallConfig) error { t.Fatal("start reached"); return nil })
	confirm := `{"kind":"confirm-install","protocolVersion":1,"session":"` + handoffFirst + `","brandId":"b","intentId":"` + strings.Repeat("c", 32) + `"}`
	if _, rpc := server.dispatch(context.Background(), jsonrpcRequest{Method: "ConfirmNativeInstall", Params: []byte(confirm)}); rpc == nil || prepared != 0 {
		t.Fatalf("a fresh install session confirmed without a grant: %v", rpc)
	}
}

// The install connection is listened for while the assessment connection is
// still open, so the shell keeps the assessment connection for reads and the
// drive channel. The install session ending ends the open assessment.
func TestNativeSessionsListenForInstallWhileAssessmentIsOpen(t *testing.T) {
	listening := make(chan struct{})
	assessmentEnded := make(chan error, 1)
	err := runNativeSessions(context.Background(),
		func(ctx context.Context) error {
			<-listening // install listening before the assessment closes
			<-ctx.Done()
			assessmentEnded <- ctx.Err()
			return ctx.Err()
		},
		func(_, connect context.Context) error {
			close(listening)
			if connect.Err() != nil {
				t.Error("connect wait ended while the assessment was open")
			}
			return nil // the install session served and closed
		},
		30*time.Millisecond)
	if err != nil {
		t.Fatalf("err %v", err)
	}
	select {
	case <-assessmentEnded:
	case <-time.After(5 * time.Second):
		t.Fatal("assessment stayed open after the install session ended")
	}
}

// An assessment open longer than the idle time does not end the wait for
// the install connection; the idle time starts when the assessment closes.
func TestNativeSessionsIdleStartsAfterTheAssessmentCloses(t *testing.T) {
	err := runNativeSessions(context.Background(),
		func(context.Context) error { time.Sleep(100 * time.Millisecond); return nil },
		func(_, connect context.Context) error {
			select {
			case <-connect.Done():
				return connect.Err()
			case <-time.After(5 * time.Second):
				return errors.New("never ended")
			}
		},
		40*time.Millisecond)
	if !errors.Is(err, context.Canceled) {
		t.Fatalf("err %v", err)
	}
}
