package main

import (
	"fmt"
	"os"
	"path/filepath"
	"time"
)

// ── Resume the first Linux boot (#270) ──────────────────────────────────────
// After a verified deploy the deployer arms one more one-shot boot into the
// installed system. Two ordinary events consume that one-shot without a
// Linux boot: MokManager enrolling the distribution's key (its reset follows
// the firmware default, which is Windows), and a firmware that does not keep
// BootNext. Windows then starts with state.json still "deployed" and no
// first-boot record. Nothing in that state is broken: the boot entry, the ESP
// files and root.disk are all in place. What is missing is one more one-shot.
//
// The app offers it as "Continue" (and the Manage screen's "Restart into"),
// through the same one-shot as BootIntoLinux: bootsequence only, so Windows
// stays the firmware default. Each such resume is counted here, and after
// maxFirstBootResumes the engine refuses another one and says so; the
// Recovery choices (Uninstall, Reinstall) stay available.

// maxFirstBootResumes bounds how often the app restarts into an installed
// system that has never recorded a first boot. One resume is the MokManager
// case; the rest allow for a power loss or a hand on the wrong key.
const maxFirstBootResumes = 3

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

// mokTimedOutVerdict adjusts the deployed verdict when the startup task saw
// a missed MokManager countdown (#286). A first-boot limit already reached
// stays as it is.
func mokTimedOutVerdict(v RecoveryVerdict, o MokObservation) RecoveryVerdict {
	if !v.CanContinue {
		return v
	}
	name := installedSystemName()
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
