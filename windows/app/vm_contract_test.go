package main

import (
	"errors"
	"slices"
	"strings"
	"testing"
)

func TestBuilderRequiresPositiveCompletion(t *testing.T) {
	for _, tc := range []struct {
		name, stream string
		processErr   error
		ok           bool
	}{
		{"no guest", "", nil, false},
		{"progress only", "{\"step\":\"finalizing\",\"pct\":100}\n", nil, false},
		{"failed guest powers off normally", "{\"step\":\"error\",\"msg\":\"disk full\"}\n", nil, false},
		{"error cannot be erased by success", "{\"step\":\"error\"}\nSTATUS=SUCCESS\n", nil, false},
		{"successful guest but failed process", "STATUS=SUCCESS\n", errors.New("killed"), false},
		{"exact success marker", "STATUS=SUCCESS\n", nil, true},
		{"misleading text", "log: STATUS=SUCCESS\n", nil, false},
		{"oversized IPC", strings.Repeat("x", 70000) + "\nSTATUS=SUCCESS\n", nil, false},
	} {
		t.Run(tc.name, func(t *testing.T) {
			r := readBuilderProgress(strings.NewReader(tc.stream), func(VMEvent) {})
			if got := r.verify(tc.processErr); (got == nil) != tc.ok {
				t.Fatalf("completion=%v want success=%v", got, tc.ok)
			}
		})
	}
}
func TestVMDiskUsesRawAndEscapesKeyval(t *testing.T) {
	got := vmDiskDrive(`C:\Users\A,B\root.disk`)
	if got != `file=C:\Users\A,,B\root.disk,format=raw,if=virtio` {
		t.Fatal(got)
	}
}

// QEMU removed `-drive serial=` in 3.0 and exits at startup on it. The serial
// belongs to the device.
func TestVMSerialDiskArgsPutTheSerialOnTheDevice(t *testing.T) {
	for _, readOnly := range []bool{false, true} {
		got := vmSerialDiskArgs("root", `C:\A,B\root.disk`, "wootc-root", readOnly)
		drive := `file=C:\A,,B\root.disk,format=raw,if=none,id=root`
		if readOnly {
			drive += ",readonly=on"
		}
		want := []string{"-drive", drive, "-device", "virtio-blk-pci,drive=root,serial=wootc-root"}
		if !slices.Equal(got, want) {
			t.Fatalf("readOnly=%v: args = %q, want %q", readOnly, got, want)
		}
	}
}

// The app and the CI boot (#953) build their QEMU arguments here, so the
// display is the only difference between them.
func TestVMDesktopArgs(t *testing.T) {
	desktop := vmDesktop{Accelerator: "whpx,kernel-irqchip=off", MemoryMiB: 4096, CPUs: 3,
		Disk: "C:\\a,b\\root.disk", Code: "C:\\a,b\\code.fd", Vars: "C:\\a,b\\vars.fd", Display: "none", Name: "Tuna, OS"}
	want := []string{"-accel", "whpx,kernel-irqchip=off", "-machine", "q35", "-cpu", "max", "-m", "4096", "-smp", "3",
		"-drive", "file=C:\\a,,b\\root.disk,format=raw,if=virtio",
		"-drive", "if=pflash,format=raw,readonly=on,file=C:\\a,,b\\code.fd",
		"-drive", "if=pflash,format=raw,file=C:\\a,,b\\vars.fd",
		"-nic", "user", "-display", "none", "-qmp", "stdio", "-monitor", "none", "-name", "Tuna,, OS"}
	if got := desktop.args(); !slices.Equal(got, want) {
		t.Fatalf("args = %q, want %q", got, want)
	}
}

// HideWindow makes Windows hide the first window that a process shows, so the
// desktop launch must not set it (#953). The helper stays hidden.
func TestVMStartupShowsOnlyTheDesktopWindow(t *testing.T) {
	desktop, helper := vmDesktopStartup(), vmHelperStartup()
	if desktop.HideWindow {
		t.Fatal("the desktop window is hidden")
	}
	if desktop.CreationFlags&vmCreateNoWindow == 0 {
		t.Fatal("the desktop launch can open a console window")
	}
	if !helper.HideWindow {
		t.Fatal("the helper is not hidden")
	}
	for _, s := range []vmStartup{desktop, helper} {
		if s.CreationFlags&vmCreateSuspended == 0 {
			t.Fatal("QEMU can run before its job owns it")
		}
	}
}
