package main

import (
	"context"
	"errors"
	"fmt"
	"path/filepath"
	"reflect"
	"testing"
)

type recordingInstallPlatform struct {
	newVolume    string
	newVolumeErr error
	volumeCalls  int
	preparedOn   string
	prepared     bool
	released     bool
	pipeline     []installPipelineStep
	run          []string
	failure      error
	states       []string
	disarmCnt    int
	journalPath  string
	duringStep   func()
}

func (p *recordingInstallPlatform) makeNewVolume(context.Context, InstallConfig, func(ProgressEvent)) (string, error) {
	p.volumeCalls++
	return p.newVolume, p.newVolumeErr
}

func (p *recordingInstallPlatform) prepare(drive string) (func(), error) {
	p.prepared, p.preparedOn = true, drive
	return func() { p.released = true }, nil
}

func (p *recordingInstallPlatform) steps(context.Context, InstallConfig, func(ProgressEvent)) []installPipelineStep {
	steps := make([]installPipelineStep, len(p.pipeline))
	copy(steps, p.pipeline)
	for i := range steps {
		step := steps[i]
		steps[i].fn = func() error {
			p.run = append(p.run, step.name)
			if p.duringStep != nil {
				p.duringStep()
			}
			return p.failure
		}
	}
	return steps
}

func (p *recordingInstallPlatform) newJournal(cfg InstallConfig) *installJournalRecorder {
	if p.journalPath == "" {
		return nil
	}
	return newInstallJournalRecorder(p.journalPath, cfg, nil)
}

func (p *recordingInstallPlatform) writeState(state, phase, errMsg string) {
	p.states = append(p.states, state+":"+phase+":"+errMsg)
}

func (p *recordingInstallPlatform) disarmOneShot() { p.disarmCnt++ }

func TestInstallEngineDelegatesOrderedWorkAndReleasesPlatform(t *testing.T) {
	platform := &recordingInstallPlatform{pipeline: []installPipelineStep{
		{name: "prepare"},
		{name: "commit"},
	}}
	engine := &installEngine{platform: platform}

	if err := engine.Run(context.Background(), InstallConfig{}, func(ProgressEvent) {}); err != nil {
		t.Fatalf("Run() error = %v", err)
	}
	if !platform.prepared || !platform.released {
		t.Fatalf("platform lifecycle = prepared %v, released %v", platform.prepared, platform.released)
	}
	if want := []string{"prepare", "commit"}; !reflect.DeepEqual(platform.run, want) {
		t.Fatalf("step order = %v, want %v", platform.run, want)
	}
	if want := []string{"armed::"}; !reflect.DeepEqual(platform.states, want) {
		t.Fatalf("terminal state = %v, want %v", platform.states, want)
	}
	if platform.disarmCnt != 0 {
		t.Fatalf("disarm count = %d, want 0", platform.disarmCnt)
	}
}

func TestInstallEngineCancelsBeforeFirstStep(t *testing.T) {
	platform := &recordingInstallPlatform{pipeline: []installPipelineStep{{name: "never"}}}
	engine := &installEngine{platform: platform}
	ctx, cancel := context.WithCancel(context.Background())
	cancel()

	err := engine.Run(ctx, InstallConfig{}, func(ProgressEvent) {})
	if !errors.Is(err, context.Canceled) {
		t.Fatalf("Run() error = %v, want context.Canceled", err)
	}
	if !platform.prepared || !platform.released {
		t.Fatalf("platform lifecycle = prepared %v, released %v", platform.prepared, platform.released)
	}
	if len(platform.run) != 0 {
		t.Fatalf("ran cancelled steps = %v", platform.run)
	}
	if want := []string{"staged:cancelled:"}; !reflect.DeepEqual(platform.states, want) {
		t.Fatalf("cancel state = %v, want %v", platform.states, want)
	}
}

// A download that a cancel interrupts returns the cancel inside its own error.
// That is a cancel, not a failed install. An error of its own stays a failure,
// also when a cancel came at the same time (#614).
func TestInstallEngineTellsACancelledStepFromAFailedOne(t *testing.T) {
	wrapped := fmt.Errorf("downloading: %w", context.Canceled)
	for name, tc := range map[string]struct {
		failure           error
		cancel, cancelled bool
	}{
		"cancel inside the step's error": {wrapped, true, true},
		"failure during a cancel":        {errors.New("disk full"), true, false},
		"cancel that nobody asked for":   {wrapped, false, false},
	} {
		t.Run(name, func(t *testing.T) {
			ctx, cancel := context.WithCancel(context.Background())
			defer cancel()
			path := filepath.Join(t.TempDir(), "install", "journal.json")
			platform := &recordingInstallPlatform{
				journalPath: path,
				pipeline:    []installPipelineStep{{name: StepInstallerMakingLinuxBootableOnYourMachine}},
				failure:     tc.failure,
			}
			if tc.cancel {
				platform.duringStep = cancel
			}
			err := (&installEngine{platform: platform}).Run(ctx, InstallConfig{ImageRef: "img"}, func(ProgressEvent) {})
			if (err == context.Canceled) != tc.cancelled || !errors.Is(err, tc.failure) && !tc.cancelled {
				t.Errorf("Run() error = %v", err)
			}
			state, outcome := "failed:"+StepInstallerMakingLinuxBootableOnYourMachine+":"+tc.failure.Error(), JournalFailed
			if tc.cancelled {
				state, outcome = "staged:cancelled:", JournalCancelled
			}
			if want := []string{state}; !reflect.DeepEqual(platform.states, want) {
				t.Errorf("state = %v, want %v", platform.states, want)
			}
			if j, ok, err := readJournalAt(path); err != nil || !ok || j.Outcome != outcome {
				t.Errorf("journal = %+v, %v, %v, want outcome %v", j, ok, err, outcome)
			}
			if platform.disarmCnt != 1 {
				t.Errorf("disarm count = %d, want 1", platform.disarmCnt)
			}
		})
	}
}

func TestInstallEngineRecordsStepFailure(t *testing.T) {
	expected := errors.New("platform failed")
	platform := &recordingInstallPlatform{
		pipeline: []installPipelineStep{{name: "failure"}},
		failure:  expected,
	}
	engine := &installEngine{platform: platform}

	err := engine.Run(context.Background(), InstallConfig{}, func(ProgressEvent) {})
	if !errors.Is(err, expected) {
		t.Fatalf("Run() error = %v, want %v", err, expected)
	}
	if !platform.prepared || !platform.released {
		t.Fatalf("platform lifecycle = prepared %v, released %v", platform.prepared, platform.released)
	}
	if want := []string{"failed:failure:platform failed"}; !reflect.DeepEqual(platform.states, want) {
		t.Fatalf("failure state = %v, want %v", platform.states, want)
	}
}

func TestInstallPipelineInspectsImageBeforeDestructiveOperations(t *testing.T) {
	steps := productionInstallSteps(context.Background(), InstallConfig{}, func(ProgressEvent) {})
	positions := map[string]int{}
	for i, step := range steps {
		if _, exists := positions[step.name]; exists {
			t.Fatalf("duplicate pipeline phase %q", step.name)
		}
		positions[step.name] = i
	}
	image, ok := positions[StepInstallerDownloadingYourLinuxSystem]
	if !ok {
		t.Fatal("image inspection phase missing")
	}
	for _, phase := range []string{StepInstallerPreparingWindows, StepInstallerMakingRoomForLinux, StepInstallerGettingLinuxPrepared, StepInstallerMakingLinuxBootableOnYourMachine} {
		position, ok := positions[phase]
		if !ok || image >= position {
			t.Fatalf("image phase %d must precede %q at %d", image, phase, position)
		}
	}
}

// The person watches this number: a step that starts below the one before it
// makes the progress bar go backwards (#620).
func TestInstallPipelinePercentagesStrictlyIncrease(t *testing.T) {
	steps := productionInstallSteps(context.Background(), InstallConfig{}, func(ProgressEvent) {})
	for i := 1; i < len(steps); i++ {
		if steps[i].percent <= steps[i-1].percent {
			t.Errorf("%q is at %v%%, after %q at %v%%", steps[i].name, steps[i].percent, steps[i-1].name, steps[i-1].percent)
		}
	}
	if last := steps[len(steps)-1].percent; last >= 100 {
		t.Errorf("the last step starts at %v%%, want below 100", last)
	}
}
