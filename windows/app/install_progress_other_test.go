//go:build !windows

package main

import (
	"context"
	"os"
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
// (#614), so each step reports its change before a later step can fail.
func TestInstallStepsReportTheirHostChanges(t *testing.T) {
	var events []ProgressEvent
	steps := productionInstallSteps(context.Background(), InstallConfig{}, func(e ProgressEvent) { events = append(events, e) })
	want := map[string]string{
		StepInstallerPreparingWindows:     HostChangePower,
		StepInstallerGettingLinuxPrepared: HostChangeStartupFiles,
	}
	for _, step := range steps {
		change, ok := want[step.name]
		if !ok {
			continue
		}
		events = nil
		if err := step.fn(); err != nil {
			t.Fatal(err)
		}
		if len(events) != 1 || len(events[0].HostChanges) != 1 || events[0].HostChanges[0] != change {
			t.Errorf("%s reported %+v, want the change %q", step.name, events, change)
		}
		if len(events) == 1 && (events[0].Step != step.name || events[0].Percent != step.percent) {
			t.Errorf("%s moved the progress view to %q at %v%%", step.name, events[0].Step, events[0].Percent)
		}
		delete(want, step.name)
	}
	if len(want) != 0 {
		t.Errorf("steps not found: %v", want)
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
