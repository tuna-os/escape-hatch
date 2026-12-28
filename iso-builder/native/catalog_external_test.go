package main

import (
	"regexp"
	"testing"
)

// The shared catalog (catalog/catalog.json) uses the name "Bluefin" for the
// Dakota image and "Bluefin Classic" for the Fedora-based one. The rows of
// this picker must use the same names for the same systems.
func TestExternalCatalogUsesUpstreamBluefinNames(t *testing.T) {
	want := map[string]string{
		"ghcr.io/projectbluefin/bluefin:stable": "Bluefin Classic (GNOME)",
		// The developer variant keeps its own published name.
		"ghcr.io/ublue-os/bluefin-dx:latest": "Bluefin DX (GNOME, developer-focused)",
	}
	got := map[string]string{}
	for _, img := range buildExternalCatalog() {
		if _, ok := want[img.Image]; ok {
			got[img.Image] = img.Name
		}
	}
	for ref, name := range want {
		if got[ref] != name {
			t.Errorf("name of %s = %q, want %q", ref, got[ref], name)
		}
	}
}

// plainBluefin finds "Bluefin" where it is not part of a longer product name.
// In a Fedora-based row it would send the reader to the Dakota image.
var plainBluefin = regexp.MustCompile(`\bBluefin\b( Classic| DX)?`)

func TestFedoraRowsDoNotReferToPlainBluefin(t *testing.T) {
	for _, img := range buildExternalCatalog() {
		if img.Base != "fedora" || img.Image == "ghcr.io/projectbluefin/bluefin:stable" {
			continue // Bluefin Classic's own row may explain how it relates to Bluefin.
		}
		for _, text := range []string{img.Name, img.Description} {
			for _, m := range plainBluefin.FindAllString(text, -1) {
				if m == "Bluefin" {
					t.Errorf("%s: %q refers to plain Bluefin, which is the Dakota image", img.Image, text)
				}
			}
		}
	}
}
