package main

import (
	"context"
	"reflect"
	"testing"
	"time"
)

// grantHost is a device list that Windows gave completely.
func grantHost(vendor, device string) HostHardware {
	host := gpuHost(vendor, device)
	host.Complete = true
	return host
}

func reads(host HostHardware) func(context.Context) HostHardware {
	return func(context.Context) HostHardware { return host }
}

// The native grant carries the graphics warning of the staged hardware report
// before the install starts (#717).
func TestGrantGraphicsWarnings(t *testing.T) {
	const ref = dakotaNvidiaRepo + ":stable"
	plan := InstallConfig{ImageRef: ref, Bootloader: "auto"}
	nvidia := grantHost("10DE", "2684")
	warnings := func(host HostHardware, secureBootOn bool) []string {
		return graphicsWarnings(context.Background(), plan, reads(host), secureBootOn, true, time.Minute)
	}
	want := func(ownKernel bool) []string {
		return HardwareReport{Findings: gpuSteeringFindings(nvidia, ref, ownKernel)}.warningMessages()
	}

	if got := warnings(nvidia, true); len(got) != 1 || !reflect.DeepEqual(got, want(false)) {
		t.Errorf("Secure Boot on: warnings = %q, want %q", got, want(false))
	}
	if got := warnings(nvidia, false); len(got) != 1 || !reflect.DeepEqual(got, want(true)) {
		t.Errorf("Secure Boot off: warnings = %q, want %q", got, want(true))
	}

	// The grant's field is a list on the wire, never null.
	if got := warnings(grantHost("8086", "46A6"), true); got == nil || len(got) != 0 {
		t.Errorf("no NVIDIA GPU: warnings = %#v, want an empty list", got)
	}
}

// A device list that Windows did not give is not a PC without NVIDIA.
func TestGrantGraphicsWarningsSayWhenTheCardWasNotChecked(t *testing.T) {
	plan := InstallConfig{ImageRef: dakotaNvidiaRepo + ":stable", Bootloader: "auto"}
	failed := hostHardwareFromPnP(nil, false, "Windows could not list Plug and Play devices")
	got := graphicsWarnings(context.Background(), plan, reads(failed), true, true, time.Minute)
	if len(got) != 1 {
		t.Errorf("incomplete device list: warnings = %q, want one", got)
	}
}

// The plan check runs inside the shell's deadline, so a slow device read must
// not hold it. The read's context ends it, and the grant still gets a list.
func TestGrantGraphicsWarningsDoNotWaitForASlowDeviceRead(t *testing.T) {
	plan := InstallConfig{ImageRef: dakotaNvidiaRepo + ":stable", Bootloader: "auto"}
	cancelled, cancel := context.WithCancel(context.Background())
	cancel()
	for name, test := range map[string]struct {
		ctx   context.Context
		limit time.Duration
	}{
		"own time limit":   {context.Background(), 20 * time.Millisecond},
		"session finished": {cancelled, time.Hour},
	} {
		release, ended := make(chan struct{}), make(chan struct{})
		stuck := func(ctx context.Context) HostHardware {
			go func() { <-ctx.Done(); close(ended) }()
			<-release // it ignores its context
			return HostHardware{}
		}
		result := make(chan []string, 1)
		go func() { result <- graphicsWarnings(test.ctx, plan, stuck, true, true, test.limit) }()
		select {
		case got := <-result:
			if len(got) != 1 {
				t.Errorf("%s: warnings = %q, want one", name, got)
			}
		case <-time.After(10 * time.Second):
			t.Fatalf("%s: the grant still waits for the device read", name)
		}
		select {
		case <-ended:
		case <-time.After(10 * time.Second):
			t.Errorf("%s: the device read's context did not end", name)
		}
		close(release)
	}
}

// An image without a GPU rule can get no warning, so it pays for no read.
func TestGrantGraphicsWarningsReadDevicesOnlyForImagesWithARule(t *testing.T) {
	forbidden := func(context.Context) HostHardware {
		t.Error("the devices were read for an image without a GPU rule")
		return HostHardware{}
	}
	for _, ref := range []string{"ghcr.io/tuna-os/yellowfin:gnome", "ghcr.io/ublue-os/bluefin:gts", "ghcr.io/projectbluefin/dakota:latest"} {
		got := graphicsWarnings(context.Background(), InstallConfig{ImageRef: ref, Bootloader: "auto"}, forbidden, true, true, time.Minute)
		if got == nil || len(got) != 0 {
			t.Errorf("%s: warnings = %#v, want an empty list", ref, got)
		}
	}
	// Every image with a warning is one that reads the devices.
	for _, ref := range []string{
		"ghcr.io/ublue-os/bazzite:stable", "ghcr.io/ublue-os/bazzite-gnome-nvidia:stable", "ghcr.io/ublue-os/bazzite-nvidia-open:stable",
		"ghcr.io/ublue-os/bluefin:stable", "ghcr.io/ublue-os/aurora-nvidia-open:stable", "ghcr.io/projectbluefin/dakota:stable",
		dakotaNvidiaRepo + "@sha256:0", ohioRepo + ":latest", ohioNvidia,
	} {
		read := false
		graphicsWarnings(context.Background(), InstallConfig{ImageRef: ref, Bootloader: "auto"}, func(context.Context) HostHardware {
			read = true
			return grantHost("10DE", "1B80")
		}, true, true, time.Minute)
		if !read {
			t.Errorf("%s: the devices were not read", ref)
		}
	}
}
