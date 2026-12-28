package main

import "fmt"

// GetInstallSteps exposes only the Windows preparation steps to the installer UI.
// The generated function returns an independent copy on every call.
func (a *App) GetInstallSteps() []StepDefinition { return InstallerSteps() }

// observedStepID accepts actual catalogue steps. Lifecycle states and recovery
// verdicts remain separate domains, including legacy values in the phase field.
func observedStepID(id string) string {
	if _, ok := StepOwner(id); ok {
		return id
	}
	return ""
}

func displayStepLabel(id string) string {
	if label, ok := StepLabel(id); ok {
		return label
	}
	return id
}

func installStepProgress(id string, percent float64) ProgressEvent {
	return ProgressEvent{Step: id, PhaseID: observedStepID(id), Message: displayStepLabel(id) + "…", Percent: percent}
}

// installHostChange reports a change outside the installation folder. shown is
// the event that the view shows now, so its step, message and bar stay.
func installHostChange(shown ProgressEvent, change string) ProgressEvent {
	shown.HostChanges = []string{change}
	return shown
}

// newVolumeProgress shows that the new drive for Linux is made from drive C:.
func newVolumeProgress(sizeGiB int) ProgressEvent {
	return ProgressEvent{Step: StepInstallerCheckingYourPC, PhaseID: observedStepID(StepInstallerCheckingYourPC),
		Message: fmt.Sprintf("Making a new drive of %d GB for Linux from free space on drive C:…", sizeGiB), Percent: 1}
}

// newProgressLine returns a filter for a console, which prints one line for
// each event: a change report repeats the line before it.
func newProgressLine() func(ProgressEvent) bool {
	last := ""
	return func(e ProgressEvent) bool {
		repeated := len(e.HostChanges) != 0 && e.Message == last
		last = e.Message
		return !repeated
	}
}
