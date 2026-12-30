package main

import (
	"fmt"
	"runtime"
	"strings"
)

func qemuEscape(path string) string { return strings.ReplaceAll(path, ",", ",,") }
func vmResourceBudget(hostGiB float64) (memoryMiB, cpus int, err error) {
	// Keep at least half of host memory for Windows, with a 2 GiB guest floor.
	// This is an allocation bound, not a claim about desktop responsiveness.
	memoryMiB = int(hostGiB * 1024 / 2)
	if memoryMiB < 2048 {
		return 0, 0, fmt.Errorf("this VM requires at least 4 GB of host RAM; Windows must retain memory too")
	}
	if memoryMiB > 4096 {
		memoryMiB = 4096
	}
	cpus = runtime.NumCPU() - 1
	if cpus < 1 {
		cpus = 1
	}
	if cpus > 4 {
		cpus = 4
	}
	return memoryMiB, cpus, nil
}

// limitFreshVMCapability applies the memory floor of a fresh preparation. It
// returns true when this PC is below it.
func limitFreshVMCapability(capability VMCapability, hostGiB float64) (VMCapability, bool) {
	if hostGiB >= 6 {
		return capability, false
	}
	capability.Available = false
	// Setting up the runtime cannot help this PC, so do not offer it.
	capability.RuntimeNeeded = false
	capability.Reason = "This preparation profile needs at least 6 GB RAM so Windows retains memory. A lighter profile is not verified yet."
	return capability, true
}
