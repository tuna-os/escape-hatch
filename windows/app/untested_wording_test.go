package main

import (
	"strings"
	"testing"
)

// An untested system reads "Not tested" (#941). "Experimental" is not a word a
// person sees for it; the JSON keys and the status value keep it.
func TestUntestedImageTextNeverSaysExperimental(t *testing.T) {
	const ref = "registry.example/untested:gnome"
	for name, text := range map[string]string{
		"blocked reason": experimentalImageReason,
		"GPU advice":     chooseInstead(ref, []Image{{Name: "Fixture", ImageRef: ref, Status: "experimental"}}),
	} {
		if text == "" || strings.Contains(strings.ToLower(text), "experimental") {
			t.Errorf("%s: %q", name, text)
		}
	}
}
