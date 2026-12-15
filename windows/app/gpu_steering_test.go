package main

import (
	"strings"
	"testing"
)

func gpuHost(vendor, device string) HostHardware {
	class := uint32(0x030000)
	return HostHardware{Devices: []HostDevice{{Bus: "pci", PCIClass: &class,
		Modalias: "pci:v0000" + vendor + "d0000" + device + "sv00000000sd00000000bc03sc00i00"}}}
}

// steeringGroups is a fixed catalog for the rules; the embedded groups are
// checked against the embedded catalog below.
var steeringGroups = []gpuGroup{
	{Group: "bazzite", Images: []gpuVariant{
		{ImageRef: "ghcr.io/ublue-os/bazzite:stable", Name: "Bazzite"},
		{ImageRef: "ghcr.io/ublue-os/bazzite-nvidia-open:stable", Name: "Bazzite (NVIDIA Open)", GPU: gpuNvidiaOpen},
		{ImageRef: "ghcr.io/ublue-os/bazzite-nvidia:stable", Name: "Bazzite (NVIDIA Legacy)", GPU: gpuNvidia},
	}},
	{Group: "bluefin", Images: []gpuVariant{
		{ImageRef: "ghcr.io/ublue-os/bluefin:stable", Name: "Bluefin"},
		{ImageRef: "ghcr.io/ublue-os/bluefin-nvidia-open:stable", Name: "Bluefin (NVIDIA)", GPU: gpuNvidiaOpen},
	}},
	{Group: "bazzite-deck", Images: []gpuVariant{
		{ImageRef: "ghcr.io/ublue-os/bazzite-deck:stable", Name: "Bazzite Deck"},
		{ImageRef: "ghcr.io/ublue-os/bazzite-deck-nvidia:stable", Name: "Bazzite Deck (NVIDIA)", GPU: gpuNvidia},
	}},
}

func TestGPUSteering(t *testing.T) {
	cases := []struct {
		name, vendor, device, ref string
		suggest                   string // "" = no finding
	}{
		{"nvidia on amd/intel image", "10DE", "2684", "ghcr.io/ublue-os/bazzite:stable", "ghcr.io/ublue-os/bazzite-nvidia-open:stable"},
		{"pascal on amd/intel image", "10DE", "1B80", "ghcr.io/ublue-os/bazzite:stable", "ghcr.io/ublue-os/bazzite-nvidia:stable"},
		{"rtx on open image", "10DE", "2684", "ghcr.io/ublue-os/bazzite-nvidia-open:stable", ""},
		{"pascal on open image", "10DE", "1B80", "ghcr.io/ublue-os/bazzite-nvidia-open:stable", "ghcr.io/ublue-os/bazzite-nvidia:stable"},
		{"pascal on legacy image", "10DE", "1B80", "ghcr.io/ublue-os/bazzite-nvidia:stable", ""},
		{"turing on legacy image", "10DE", "1F82", "ghcr.io/ublue-os/bazzite-nvidia:stable", "ghcr.io/ublue-os/bazzite-nvidia-open:stable"},
		{"amd on amd image", "1002", "73BF", "ghcr.io/ublue-os/bazzite:stable", ""},
		{"amd on nvidia image", "1002", "73BF", "ghcr.io/ublue-os/bazzite-nvidia-open:stable", ""},
		{"nvidia on image without variants", "10DE", "2684", "ghcr.io/tuna-os/yellowfin:gnome", ""},
		// Bluefin has an open build only: a Pascal card keeps nouveau on the plain image.
		{"rtx on bluefin", "10DE", "2684", "ghcr.io/ublue-os/bluefin:stable", "ghcr.io/ublue-os/bluefin-nvidia-open:stable"},
		{"pascal on bluefin", "10DE", "1B80", "ghcr.io/ublue-os/bluefin:stable", ""},
		{"pascal on bluefin open", "10DE", "1B80", "ghcr.io/ublue-os/bluefin-nvidia-open:stable", "ghcr.io/ublue-os/bluefin:stable"},
		// Deck has a proprietary build only: it also runs a newer card.
		{"rtx on deck", "10DE", "2684", "ghcr.io/ublue-os/bazzite-deck:stable", "ghcr.io/ublue-os/bazzite-deck-nvidia:stable"},
		{"rtx on deck nvidia", "10DE", "2684", "ghcr.io/ublue-os/bazzite-deck-nvidia:stable", ""},
	}
	for _, c := range cases {
		got := gpuSteeringFindingsIn(steeringGroups, gpuHost(c.vendor, c.device), c.ref)
		if (len(got) > 0) != (c.suggest != "") {
			t.Errorf("%s: findings = %v, want a suggestion of %q", c.name, got, c.suggest)
			continue
		}
		for _, f := range got {
			if f.Severity != HardwareWarning {
				t.Errorf("%s: severity %v, want warning", c.name, f.Severity)
			}
			if !containsRef(f.Detail, c.suggest) {
				t.Errorf("%s: finding does not name %s: %s", c.name, c.suggest, f.Detail)
			}
		}
	}
}

func containsRef(detail, ref string) bool { return strings.Contains(detail, ref) }

func TestNvidiaDriverFor(t *testing.T) {
	if nvidiaDriverFor([]uint16{0x2684}) != gpuNvidiaOpen {
		t.Error("RTX 4090 should pick the open driver")
	}
	if nvidiaDriverFor([]uint16{0x2684, 0x1B80}) != gpuNvidia {
		t.Error("a Pascal card in the mix needs the proprietary driver")
	}
}

// The steering warning tells the user which image to choose, so each image it
// can name must be one the embedded catalog offers, and the shipped groups
// must steer Bazzite as before.
func TestGPUSteeringNamesCatalogImages(t *testing.T) {
	if embeddedCatalogErr != nil {
		t.Fatal(embeddedCatalogErr)
	}
	if gpuGroupsErr != nil {
		t.Fatal(gpuGroupsErr)
	}
	offered := map[string]string{}
	for _, image := range embeddedCatalog {
		offered[image.ImageRef] = image.Name
	}
	for _, group := range gpuGroups {
		if len(group.Images) < 2 || group.Images[0].GPU != "" {
			t.Errorf("group %s: want the plain image first and at least one variant", group.Group)
		}
		for _, image := range group.Images {
			if name, ok := offered[image.ImageRef]; !ok || name != image.Name {
				t.Errorf("group %s names %s (%s), which the embedded catalog does not offer under that name",
					group.Group, image.ImageRef, image.Name)
			}
		}
	}
	got := gpuSteeringFindings(gpuHost("10DE", "2684"), "ghcr.io/ublue-os/bazzite:stable")
	if len(got) != 1 || !containsRef(got[0].Detail, "ghcr.io/ublue-os/bazzite-nvidia-open:stable") {
		t.Errorf("shipped groups no longer steer Bazzite to its open build: %v", got)
	}
}

func TestDecodeGPUGroupsRefusesUnknownDrivers(t *testing.T) {
	if _, err := decodeGPUGroups([]byte(`[{"group":"x","images":[{"imageRef":"a","name":"A","gpu":"amd"}]}]`)); err == nil {
		t.Error("an unknown gpu value must be refused")
	}
	if _, err := decodeGPUGroups([]byte(`[{"group":"x","images":[],"extra":1}]`)); err == nil {
		t.Error("an unknown field must be refused")
	}
}
