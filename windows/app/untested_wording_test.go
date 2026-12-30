package main

import (
	"errors"
	"strings"
	"testing"
)

// An untested system reads "Not tested" (#941). "Experimental" is not a word a
// person sees for it; the JSON keys and the status value keep it.
func TestUntestedImageTextNeverSaysExperimental(t *testing.T) {
	const ref = "registry.example/untested:gnome"
	gate := installPolicy{
		systemInfo:  func() SystemInfo { return SystemInfo{} },
		support:     SupportPolicy{BitLockerSupported: true},
		images:      func() ([]Image, error) { return nil, nil },
		optInImages: func() ([]Image, error) { return nil, errors.New("fixture") },
	}
	err := gate.gateScenario(InstallConfig{ImageRef: ref, AllowExperimental: true})
	if err == nil {
		t.Fatal("an unreadable catalogue was accepted")
	}
	for name, text := range map[string]string{
		"catalogue error": err.Error(),
		"blocked reason":  experimentalImageReason,
		"GPU advice":      chooseInstead(ref, []Image{{Name: "Fixture", ImageRef: ref, Status: "experimental"}}),
	} {
		if text == "" || strings.Contains(strings.ToLower(text), "experimental") {
			t.Errorf("%s: %q", name, text)
		}
	}
}
