package main

import (
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"time"
)

// #276: after MokManager, Windows can start before the installed system
// has started once. The startup task then writes a "deployed" verdict that
// offers Continue. A person who does not know to open the app again is
// stuck in Windows, so the logon task opens the installed app for them.
//
// The app opens only when all of these are true:
//   - the verdict is "deployed" and offers Continue;
//   - the startup task wrote that verdict during this Windows start, so a
//     verdict left over from an earlier start never opens the app;
//   - armed.json names the app that did the install, and that file still
//     has the hash recorded at install time;
//   - the app is not open already.
// For every other result the logon task does nothing that a person sees.

// logonShellName is the file name of the installed app beside the engine.
const logonShellName = "Wootc.Shell.exe"

// logonVerdictWait is how long the logon task waits for the startup task
// to write this start's verdict. Logon and startup tasks can run in either
// order.
const logonVerdictWait = 3 * time.Minute

func logonOpenRecordPath() string {
	return filepath.Join(wootcDir(), "install", "logon-open.json")
}

// LogonOpenRecord is what the logon task writes after it opens the app.
// The E2E harness compares its process ID with the app it observes.
type LogonOpenRecord struct {
	Path      string `json:"path"`
	ProcessID uint32 `json:"processId"`
	OpenedAt  string `json:"openedAt"`
}

// logonEnv holds the operating-system effects of the logon decision, so the
// decision can be tested on any OS.
type logonEnv struct {
	readArmed func() (ArmedState, error)
	// readArmedNow reads the record once, without a wait. The wait for the
	// verdict uses it to see that the record is gone. Nil means readArmed.
	readArmedNow func() (ArmedState, error)
	readVerdict  func() (RecoveryVerdict, time.Time, error)
	bootTime     time.Time
	now          func() time.Time
	sleep        func(time.Duration)
	hash         func(string) (string, error)
	running      func(path string) bool
	open         func(path string) (uint32, error)
	record       func(LogonOpenRecord) error
}

// verdictOffersContinue is true when the verdict from this Windows start
// offers Continue.
func verdictOffersContinue(v RecoveryVerdict, written, bootTime time.Time) bool {
	return v.Verdict == VerdictDeployed && v.CanContinue && !written.Before(bootTime)
}

// installedShell returns the app path recorded at install time when that
// file is still the recorded app. An empty path and nil error mean that the
// install did not record an app (for example, a headless install).
func installedShell(armed ArmedState, hash func(string) (string, error)) (string, error) {
	path := armed.ShellPath
	if path == "" {
		return "", nil
	}
	if !filepath.IsAbs(path) || !strings.EqualFold(filepath.Base(path), logonShellName) {
		return "", fmt.Errorf("armed.json names %q, which is not an installed app", path)
	}
	if armed.ShellHash == "" {
		return "", fmt.Errorf("armed.json names the app but not its hash")
	}
	h, err := hash(path)
	if err != nil {
		return "", fmt.Errorf("the installed app is not readable: %w", err)
	}
	if !strings.EqualFold(h, armed.ShellHash) {
		return "", fmt.Errorf("the installed app changed after the install")
	}
	return path, nil
}

// openAppForFirstBoot opens the installed app when this Windows start
// offers Continue. It returns the opened path, or "" when it did nothing.
func openAppForFirstBoot(env logonEnv) (string, error) {
	armed, err := env.readArmed()
	if err != nil {
		if os.IsNotExist(err) {
			return "", nil // nothing armed
		}
		return "", fmt.Errorf("reading armed.json: %w", err)
	}
	readArmedNow := env.readArmedNow
	if readArmedNow == nil {
		readArmedNow = env.readArmed
	}
	deadline := env.now().Add(logonVerdictWait)
	for {
		v, written, err := env.readVerdict()
		if err == nil && written.Before(env.bootTime) {
			err = os.ErrNotExist // an earlier start's verdict
		}
		if err == nil {
			if !verdictOffersContinue(v, written, env.bootTime) {
				return "", nil
			}
			break
		}
		if !os.IsNotExist(err) {
			return "", err
		}
		if !env.now().Before(deadline) {
			return "", nil // the startup task wrote nothing for this start
		}
		// A healthy first boot or an uninstall removes the record and writes
		// no verdict. Waiting on would keep the staged engine in use.
		if _, err := readArmedNow(); os.IsNotExist(err) {
			return "", nil
		}
		env.sleep(5 * time.Second)
	}
	// Read the record again: the app named by this start's record is the
	// one to open. (A standard account reads it from the logon status,
	// which the startup task rewrites at each start.)
	if current, err := env.readArmed(); err == nil {
		armed = current
	} else {
		return "", fmt.Errorf("reading the install record again: %w", err)
	}
	path, err := installedShell(armed, env.hash)
	if err != nil || path == "" {
		return "", err
	}
	if env.running(path) {
		return "", nil
	}
	pid, err := env.open(path)
	if err != nil {
		return "", fmt.Errorf("opening the app: %w", err)
	}
	_ = env.record(LogonOpenRecord{Path: path, ProcessID: pid, OpenedAt: env.now().UTC().Format(time.RFC3339)})
	return path, nil
}
