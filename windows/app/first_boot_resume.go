package main

import (
	"fmt"
	"os"
	"path/filepath"
	"time"
)

// ── Resume the first Linux boot (#270) ──────────────────────────────────────
// After a verified deploy on a real PC, the deployer arms one more one-shot
// boot into the installed system, except when it queued a MOK enrollment
// (deploy.sh rearm_bootnext): then Windows starts first. Windows can also
// start because MokManager's reset follows the firmware default, or because
// the firmware did not keep BootNext. In each case state.json is still
// "deployed" with no first-boot record. Nothing in that state is broken: the
// boot entry, the ESP files and root.disk are all in place. What is missing
// is one more one-shot.
//
// The app offers it as "Continue" (and the Manage screen's "Restart into"),
// through the same one-shot as BootIntoLinux: bootsequence only, so Windows
// stays the firmware default. Each such resume is counted here, and after
// maxFirstBootResumes the engine refuses another one and says so; the
// Recovery choices (Uninstall, Reinstall) stay available.

// maxFirstBootResumes bounds how often the app restarts into an installed
// system that has never recorded a first boot. A normal install with a MOK
// enrollment uses two: one to reach the blue screen and one after it. That
// leaves one spare for a power loss or a dropped BootNext. A missed countdown
// that Continue repairs counts toward maxMokRetries instead. The Continue
// made while the request is pending still counts: a firmware that drops
// BootNext leaves it pending, and must not be restarted without a limit.
const maxFirstBootResumes = 3

// mokGuideShortURL is where the blue screen steps and the password are, for
// the phone. It is MokGuide.ShortUrl in the app.
const mokGuideShortURL = "tuna-os.github.io/escape-hatch/mok"

// FirstBootResumes is persisted at C:\wootc\install\first-boot-resume.json.
type FirstBootResumes struct {
	Attempts int    `json:"attempts"`
	Last     string `json:"last,omitempty"`
}

func firstBootResumePathIn(root string) string {
	return filepath.Join(root, "install", "first-boot-resume.json")
}

func firstBootResumePath() string {
	return firstBootResumePathIn(wootcDir())
}

// readFirstBootResumesIn returns the recorded resume count under root. A
// missing record is zero. An unreadable record counts as the limit: a count
// that cannot be read cannot prove that one more restart is allowed.
func readFirstBootResumesIn(root string) int {
	data, err := os.ReadFile(firstBootResumePathIn(root))
	if os.IsNotExist(err) {
		return 0
	}
	if err != nil {
		return maxFirstBootResumes
	}
	var r FirstBootResumes
	if unmarshalJSON(data, &r) != nil || r.Attempts < 0 {
		return maxFirstBootResumes
	}
	return r.Attempts
}

func readFirstBootResumes() int {
	return readFirstBootResumesIn(wootcDir())
}

// recordFirstBootResume counts one resume before the one-shot is armed, so a
// restart that never comes back to write anything is still counted.
func recordFirstBootResume() error {
	return recordFirstBootResumeIn(wootcDir())
}

func recordFirstBootResumeIn(root string) error {
	path := firstBootResumePathIn(root)
	if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
		return fmt.Errorf("creating install dir: %w", err)
	}
	return marshalJSONToFile(path, FirstBootResumes{
		Attempts: readFirstBootResumesIn(root) + 1,
		Last:     time.Now().UTC().Format(time.RFC3339),
	})
}

// clearFirstBootResumes forgets the count when the install is armed again
// from the start (Try again, Repair boot) or has finished.
func clearFirstBootResumes() {
	clearFirstBootResumesIn(wootcDir())
}

func clearFirstBootResumesIn(root string) {
	_ = os.Remove(firstBootResumePathIn(root))
	clearMokRetriesIn(root)
}

// firstBootResumeAllowed is the one rule for every resume path.
func firstBootResumeAllowed(attempts int) error {
	if attempts >= maxFirstBootResumes {
		return fmt.Errorf("%s did not start after %d tries, so the app does not start it again. Windows starts normally. Uninstall %s, or reinstall it",
			installedSystemName(), attempts, installedSystemName())
	}
	return nil
}

// firstBootPending reports the lifecycle state in which Windows started
// before the installed system recorded its first boot.
func firstBootPending(ls LifecycleState) bool {
	return ls.State == StateDeployed
}

// firstBootPendingVerdict is the deployed verdict, in words for the person
// in front of the PC. mok is true when this image asked for the one-time
// key enrolment (the catalog's mokEnroll), which is the usual reason.
func firstBootPendingVerdict(mok bool, attempts int, phaseID, now string) RecoveryVerdict {
	name := installedSystemName()
	v := RecoveryVerdict{
		Verdict:     VerdictDeployed,
		Phase:       StateDeployed,
		PhaseID:     phaseID,
		Title:       "Finish installing " + name,
		Details:     "Windows stays the default system. Continue starts " + name + " one time only.",
		Untouched:   true,
		CanTryAgain: true,
		CanRemove:   true,
		CanRepair:   false,
		CanContinue: true,
		Timestamp:   now,
	}
	switch {
	case attempts >= maxFirstBootResumes:
		v.Title = name + " did not start"
		v.Message = fmt.Sprintf("%s did not start after %d tries. Windows starts normally. Uninstall %s, or reinstall it.", name, attempts, name)
		v.CanContinue = false
	case mok:
		v.Message = "Your PC restarted into Windows after it set up security. Click Continue to finish installing " + name + "."
	default:
		v.Message = "Your PC started Windows before " + name + " started for the first time. Click Continue to finish installing " + name + "."
	}
	return v
}

// continueFirstBoot is `recover --continue`: the same admission as the
// Manage and Continue buttons, then the same one-shot.
func continueFirstBoot(noReboot bool) error {
	plan := NativeMaintenancePlan{Action: nativeMaintenanceBootLinux}
	info := getUninstallInfo()
	if _, err := admitNativeMaintenance(plan, nativeMaintenanceObservation{Info: info}); err != nil {
		return err
	}
	if info.StorageDrive != "" {
		setStorageDrive(info.StorageDrive)
	}
	return bootIntoLinux(!noReboot)
}

// mokTimedOutVerdict adjusts the deployed verdict to what the startup task
// saw of the key request: still waiting for the blue screen, so Continue
// leads there next, or lost to a missed MokManager countdown (#286). A
// first-boot limit already reached stays as it is.
func mokTimedOutVerdict(v RecoveryVerdict, o MokObservation) RecoveryVerdict {
	if !v.CanContinue {
		return v
	}
	name := installedSystemName()
	if o.RequestPending {
		v.Message = "Click Continue to finish installing " + name + ". Your PC then restarts and shows a blue screen. Stay at your PC and press any key within about 10 seconds. The steps and the password are at " + mokGuideShortURL + "."
		v.Details = "Windows stays the default system. If Windows starts again after the blue screen, click Continue once more to start " + name + "."
		v.keyRequestPending = true
		return v
	}
	switch o.Action {
	case mokActionRecreate:
		v.Message = "The blue screen timed out, which is fine. Press Continue to try again."
	case mokActionLimit:
		v.Title = name + " did not start"
		v.Message = fmt.Sprintf("The blue screen timed out %d times. Windows starts normally. Uninstall %s, or reinstall it.", o.Retries, name)
		v.CanContinue = false
	case mokActionCannot:
		v.Title = name + " did not start"
		v.Message = fmt.Sprintf("The blue screen timed out, and the app cannot show it again. Windows starts normally. Uninstall %s, or reinstall it.", name)
		v.CanContinue = false
	}
	return v
}
