package main

import (
	"slices"
	"testing"
)

// Without SystemDrive, Windows leaves "%SystemDrive%" unexpanded in its own
// paths and creates them under QEMU's working directory, which is the signed
// runtime tree. The next verification then refuses that tree.
func TestVMEnvironmentNamesTheSystemDrive(t *testing.T) {
	env := vmEnvironment("C:", `C:\Windows`, `C:\Windows\system32`, `D:\wootc\qemu`, `D:\wootc\vm`)
	if !slices.Contains(env, "SystemDrive=C:") {
		t.Fatalf("QEMU environment has no system drive: %q", env)
	}
}
