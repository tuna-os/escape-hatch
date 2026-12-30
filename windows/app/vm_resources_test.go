package main

import "testing"

// A PC below the memory floor must not be offered a runtime setup that cannot
// help it: the shell offers the restart trial only when none is needed.
func TestLowMemoryNeedsNoRuntimeSetup(t *testing.T) {
	absent := VMCapability{RuntimeNeeded: true, Reason: "runtime absent"}
	limited, low := limitFreshVMCapability(absent, 5.9)
	if !low || limited.Available || limited.RuntimeNeeded || limited.Reason == absent.Reason {
		t.Fatalf("below the floor: low=%v capability=%+v", low, limited)
	}
	observed := nativeVMObservation{State: VMState{Phase: "absent"}, Prepare: limited}
	if _, err := admitNativeVMAction(NativeVMPlan{Action: nativeVMInstallRuntime}, observed); err == nil {
		t.Fatal("runtime setup was admitted on a PC below the memory floor")
	}
	if kept, low := limitFreshVMCapability(absent, 6); low || kept != absent {
		t.Fatalf("at the floor: low=%v capability=%+v", low, kept)
	}
}
