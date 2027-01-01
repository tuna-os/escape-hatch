package main

import (
	"reflect"
	"testing"
)

// The native grant carries the graphics warning of the staged hardware report
// before the install starts (#717).
func TestGrantGraphicsWarnings(t *testing.T) {
	const ref = dakotaNvidiaRepo + ":stable"
	plan := InstallConfig{ImageRef: ref, Bootloader: "auto"}
	nvidia := func() HostHardware { return gpuHost("10DE", "2684") }
	secureBoot := func(on bool) func() (bool, bool) { return func() (bool, bool) { return on, true } }
	want := func(ownKernel bool) []string {
		return HardwareReport{Findings: gpuSteeringFindings(nvidia(), ref, ownKernel)}.warningMessages()
	}

	deployer := graphicsWarnings(plan, nvidia, secureBoot(true))
	own := graphicsWarnings(plan, nvidia, secureBoot(false))
	if len(deployer) != 1 || !reflect.DeepEqual(deployer, want(false)) {
		t.Errorf("Secure Boot on: warnings = %q, want %q", deployer, want(false))
	}
	if len(own) != 1 || !reflect.DeepEqual(own, want(true)) {
		t.Errorf("Secure Boot off: warnings = %q, want %q", own, want(true))
	}

	// The grant's field is a list on the wire, never null.
	other := graphicsWarnings(plan, func() HostHardware { return gpuHost("8086", "46A6") }, secureBoot(true))
	if other == nil || len(other) != 0 {
		t.Errorf("no NVIDIA GPU: warnings = %#v, want an empty list", other)
	}
}
