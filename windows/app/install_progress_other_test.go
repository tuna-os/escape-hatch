//go:build !windows

package main

import (
	"context"
	"os"
	"slices"
	"strings"
	"testing"
)

// productionStepsPlatform runs the production steps, which are harmless
// stubs outside Windows, with the test's lifecycle effects.
type productionStepsPlatform struct{ recordingInstallPlatform }

func (*productionStepsPlatform) steps(ctx context.Context, cfg InstallConfig, emit func(ProgressEvent)) []installPipelineStep {
	return productionInstallSteps(ctx, cfg, emit)
}

// The step table alone does not show what the person sees: the image download,
// its checks and the boot file download report their own percentages inside
// their steps. Every event of a run counts (#620).
func TestInstallProgressNeverGoesBackwards(t *testing.T) {
	t.Setenv("WOOTC_PRELOAD", "1")
	if err := os.RemoveAll(bundleDir()); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { os.RemoveAll(bundleDir()) })
	registry, checked, _ := newPinRegistry(t)
	savedCheck := runCustomImageCheck
	t.Cleanup(func() { runCustomImageCheck = savedCheck })
	runCustomImageCheck = func(context.Context, string, customImageSigner) (checkedImage, error) {
		return checkedImage{PlatformDigest: checked}, nil
	}
	cfg := InstallConfig{
		ImageRef: registry.srv.Listener.Addr().String() + "/owner/name:latest",
		SignedBy: "owner/name",
	}

	var events []ProgressEvent
	engine := &installEngine{platform: &productionStepsPlatform{}}
	if err := engine.Run(context.Background(), cfg, func(e ProgressEvent) { events = append(events, e) }); err != nil {
		t.Fatal(err)
	}

	start := map[string]float64{}
	next := map[string]float64{}
	steps := productionInstallSteps(context.Background(), cfg, func(ProgressEvent) {})
	for i, step := range steps {
		start[step.name], next[step.name] = step.percent, 100
		if i > 0 {
			next[steps[i-1].name] = step.percent
		}
	}
	count := map[string]int{}
	for i, event := range events {
		count[event.Step]++
		if i > 0 && event.Percent < events[i-1].Percent {
			t.Errorf("%q goes back from %v%% to %v%%", event.Message, events[i-1].Percent, event.Percent)
		}
		if event.Percent < start[event.Step] || event.Percent >= next[event.Step] {
			t.Errorf("%q is at %v%%, outside its step's range of %v%% to %v%%",
				event.Message, event.Percent, start[event.Step], next[event.Step])
		}
	}
	// Two signer messages, the download and the hardware check; the boot files.
	if got := count[StepInstallerDownloadingYourLinuxSystem]; got < 5 {
		t.Errorf("%d events from the image download step, want its own progress too", got)
	}
	if got := count[StepInstallerDownloadingLinux]; got < 3 {
		t.Errorf("%d events from the boot file download step, want its own progress too", got)
	}
}

// A failed install says what it changed outside the installation folder
// (#614), so each step reports its changes before a later step can fail.
func TestInstallStepsReportTheirHostChanges(t *testing.T) {
	var events []ProgressEvent
	steps := productionInstallSteps(context.Background(), InstallConfig{}, func(e ProgressEvent) { events = append(events, e) })
	want := map[string][]string{
		StepInstallerPreparingWindows:                 {HostChangeAppsEntry, HostChangePower},
		StepInstallerGettingLinuxPrepared:             {HostChangeStartupFiles},
		StepInstallerMakingLinuxBootableOnYourMachine: {HostChangeStartupEntry},
		StepInstallerFinishingUp:                      {HostChangeAppsEntry},
	}
	for _, step := range steps {
		changes, ok := want[step.name]
		if !ok {
			continue
		}
		events = nil
		if err := step.fn(); err != nil {
			t.Fatal(err)
		}
		var got []string
		for _, event := range events {
			got = append(got, event.HostChanges...)
			// The report leaves the progress view as the step's start set it.
			shown := installStepProgress(step.name, step.percent)
			if event.Step != shown.Step || event.PhaseID != shown.PhaseID || event.Percent != shown.Percent || event.Message != shown.Message {
				t.Errorf("%s moved the progress view to %+v, want %+v", step.name, event, shown)
			}
		}
		if !slices.Equal(got, changes) {
			t.Errorf("%s reported %v, want %v", step.name, got, changes)
		}
		delete(want, step.name)
	}
	if len(want) != 0 {
		t.Errorf("steps not found: %v", want)
	}
}

// The new drive is made while "Checking your PC" runs, and its shrink takes
// minutes: the change report must not put that step's own message back.
func TestTheNewDriveReportKeepsItsMessage(t *testing.T) {
	shown := newVolumeProgress(40)
	reported := installHostChange(shown, HostChangeDisk)
	if !slices.Equal(reported.HostChanges, []string{HostChangeDisk}) {
		t.Errorf("reported %v", reported.HostChanges)
	}
	if reported.Message != shown.Message || reported.Percent != shown.Percent || reported.Step != shown.Step || reported.PhaseID != shown.PhaseID {
		t.Errorf("the report replaced %+v with %+v", shown, reported)
	}
	if reported.Message == installStepProgress(reported.Step, 1).Message || !strings.Contains(reported.Message, "40") {
		t.Errorf("the message does not name the new drive: %q", reported.Message)
	}
}

// The room for "Replace Windows" that is refused before any change is not
// reported as one.
func TestARefusedLinuxRoomReportsNoHostChange(t *testing.T) {
	var events []ProgressEvent
	for _, step := range productionInstallSteps(context.Background(), InstallConfig{DiskSizeGB: 40, ReplaceWindows: true}, func(e ProgressEvent) { events = append(events, e) }) {
		if step.name == StepInstallerMakingRoomForLinux && step.fn() == nil {
			t.Fatal("the room was made outside Windows")
		}
	}
	if len(events) != 0 {
		t.Fatalf("a refused room reported %+v", events)
	}
}
