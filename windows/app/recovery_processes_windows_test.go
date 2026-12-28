//go:build windows

package main

import (
	"os"
	"os/exec"
	"path/filepath"
	"testing"
	"time"
)

const engineStandInEnv = "WOOTC_TEST_ENGINE_STAND_IN"

// A copy of this test binary stands in for the staged engine. It must get the
// exact arguments of a recovery task, so it cannot take a -test.run flag.
func TestMain(m *testing.M) {
	if os.Getenv(engineStandInEnv) != "" {
		time.Sleep(2 * time.Minute)
		os.Exit(0)
	}
	os.Exit(m.Run())
}

// startEngineStandIn starts exe and returns a channel that closes at its end.
func startEngineStandIn(t *testing.T, exe string, args ...string) <-chan struct{} {
	t.Helper()
	cmd := exec.Command(exe, args...)
	cmd.Env = append(os.Environ(), engineStandInEnv+"=1")
	if err := cmd.Start(); err != nil {
		t.Fatal(err)
	}
	ended := make(chan struct{})
	go func() {
		_ = cmd.Wait()
		close(ended)
	}()
	t.Cleanup(func() {
		_ = cmd.Process.Kill()
		<-ended
	})
	return ended
}

func stagedEngineFixture(t *testing.T) string {
	t.Helper()
	// The long form of the path, as Windows reports it for a process.
	dir, err := filepath.EvalSymlinks(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	self, err := os.Executable()
	if err != nil {
		t.Fatal(err)
	}
	exe := filepath.Join(dir, stagedEngineName)
	if err := copyFile(self, exe); err != nil {
		t.Fatal(err)
	}
	return exe
}

func TestALeftoverRecoveryProcessIsEndedSoTheEngineCanBeDeleted(t *testing.T) {
	exe := stagedEngineFixture(t)
	ended := startEngineStandIn(t, exe, "recover", "--prompt")
	if err := os.Remove(exe); err == nil {
		t.Fatal("Windows deleted a running engine; this test proves nothing")
	}

	found, err := endLeftoverRecoveryProcesses([]string{exe}, time.Second)
	if err != nil || !found {
		t.Fatalf("found %t, %v", found, err)
	}
	select {
	case <-ended:
	case <-time.After(10 * time.Second):
		t.Fatal("the recovery process still runs")
	}
	if err := os.Remove(exe); err != nil {
		t.Fatalf("the engine cannot be deleted: %v", err)
	}
}

func TestAnEngineWithOtherArgumentsKeepsRunning(t *testing.T) {
	exe := stagedEngineFixture(t)
	recovery := startEngineStandIn(t, exe, "recover", "--prompt")
	other := startEngineStandIn(t, exe, "serve")

	if found, err := endLeftoverRecoveryProcesses([]string{exe}, 0); err != nil || !found {
		t.Fatalf("found %t, %v", found, err)
	}
	select {
	case <-recovery:
	case <-time.After(10 * time.Second):
		t.Fatal("the recovery process still runs")
	}
	select {
	case <-other:
		t.Fatal("an engine with other arguments was ended")
	default:
	}
	// Nothing of ours is left: the other engine alone is not a leftover.
	if found, err := endLeftoverRecoveryProcesses([]string{exe}, 0); err != nil || found {
		t.Fatalf("second call: found %t, %v", found, err)
	}
}
