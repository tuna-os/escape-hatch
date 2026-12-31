package main

import (
	"fmt"
	"strings"
	"testing"
)

// vmHostWindow is a top-level window of the QEMU process on the Windows host.
type vmHostWindow struct {
	Class         string `json:"class"`
	Visible       bool   `json:"visible"`
	Width, Height int
}

// vmWindowReport says whether QEMU opened a window, and why not if it did not.
// A console window and a hidden window are not the desktop window. "opened"
// does not say what the window shows: a person has to open the screen pictures.
func vmWindowReport(seen []vmHostWindow, bootDetail, stderr string) (outcome, detail string) {
	hidden := 0
	for _, w := range seen {
		switch {
		case w.Class == "ConsoleWindowClass" || w.Width <= 0 || w.Height <= 0:
		case !w.Visible:
			hidden++
		default:
			return "opened", fmt.Sprintf("%s, %dx%d", w.Class, w.Width, w.Height)
		}
	}
	reasons := []string{"no visible window of the QEMU process"}
	if hidden > 0 {
		reasons = append(reasons, fmt.Sprintf("%d hidden windows", hidden))
	}
	for _, reason := range []string{bootDetail, strings.TrimSpace(stderr)} {
		if reason != "" {
			reasons = append(reasons, reason[max(0, len(reason)-1024):])
		}
	}
	return "not opened", strings.Join(reasons, "; ")
}

func TestVMWindowReport(t *testing.T) {
	console := vmHostWindow{Class: "ConsoleWindowClass", Visible: true, Width: 900, Height: 500}
	shown := vmHostWindow{Class: "gdkWindowToplevel", Visible: true, Width: 1282, Height: 832}
	hidden := shown
	hidden.Visible = false
	empty := shown
	empty.Width = 0
	for _, c := range []struct {
		name           string
		seen           []vmHostWindow
		detail, stderr string
		want           string
		why            []string
	}{
		{"a visible window", []vmHostWindow{console, hidden, shown}, "", "a warning", "opened", []string{"gdkWindowToplevel", "1282x832"}},
		{"no window", nil, "", "", "not opened", nil},
		{"only a console and an empty window", []vmHostWindow{console, empty}, "", "", "not opened", nil},
		{"only a hidden window", []vmHostWindow{hidden}, "", "", "not opened", []string{"1 hidden"}},
		{"QEMU had no display", nil, "QEMU exited", "gtk initialization failed\r\n", "not opened", []string{"QEMU exited", "gtk initialization failed"}},
	} {
		t.Run(c.name, func(t *testing.T) {
			got, why := vmWindowReport(c.seen, c.detail, c.stderr)
			if got != c.want {
				t.Fatalf("outcome = %q (%s), want %q", got, why, c.want)
			}
			for _, part := range c.why {
				if !strings.Contains(why, part) {
					t.Fatalf("no %q in %q", part, why)
				}
			}
		})
	}
}
