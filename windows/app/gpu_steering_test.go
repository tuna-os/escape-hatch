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

func TestGPUSteering(t *testing.T) {
	cases := []struct {
		name, vendor, device, ref string
		warn                      bool
	}{
		{"nvidia on amd/intel image", "10DE", "2684", "ghcr.io/ublue-os/bazzite:stable", true},
		{"rtx on open image", "10DE", "2684", "ghcr.io/ublue-os/bazzite-nvidia-open:stable", false},
		{"pascal on open image", "10DE", "1B80", "ghcr.io/ublue-os/bazzite-nvidia-open:stable", true},
		{"pascal on legacy image", "10DE", "1B80", "ghcr.io/ublue-os/bazzite-nvidia:stable", false},
		{"turing on legacy image", "10DE", "1F82", "ghcr.io/ublue-os/bazzite-nvidia:stable", true},
		{"amd on amd image", "1002", "73BF", "ghcr.io/ublue-os/bazzite:stable", false},
		{"nvidia on other distro", "10DE", "2684", "ghcr.io/tuna-os/yellowfin:gnome", false},
		{"rtx on gnome open image", "10DE", "2684", "ghcr.io/ublue-os/bazzite-gnome-nvidia-open:stable", false},
		{"pascal on gnome legacy image", "10DE", "1B80", "ghcr.io/ublue-os/bazzite-gnome-nvidia:stable", false},
		{"nvidia on gnome amd/intel image", "10DE", "2684", "ghcr.io/ublue-os/bazzite-gnome:stable", true},
		// bazzite-dx-nvidia ships the open driver under a name without "-open".
		{"rtx on dx nvidia image", "10DE", "2684", "ghcr.io/ublue-os/bazzite-dx-nvidia:stable", false},
		{"rtx on dx nvidia gnome image", "10DE", "2684", "ghcr.io/ublue-os/bazzite-dx-nvidia-gnome:stable", false},
		{"pascal on dx nvidia image", "10DE", "1B80", "ghcr.io/ublue-os/bazzite-dx-nvidia:stable", true},
	}
	for _, c := range cases {
		got := gpuSteeringFindings(gpuHost(c.vendor, c.device), c.ref)
		if (len(got) > 0) != c.warn {
			t.Errorf("%s: findings = %v, want warn=%v", c.name, got, c.warn)
		}
		for _, f := range got {
			if f.Severity != HardwareWarning {
				t.Errorf("%s: severity %v, want warning", c.name, f.Severity)
			}
		}
	}
}

func TestBazziteNvidiaImage(t *testing.T) {
	if bazziteNvidiaImage([]uint16{0x2684}) != bazziteNvidiaOpen {
		t.Error("RTX 4090 should pick the open image")
	}
	if bazziteNvidiaImage([]uint16{0x2684, 0x1B80}) != bazziteNvidia {
		t.Error("a Pascal card in the mix needs the legacy image")
	}
}

// The steering warning tells the user which image to choose, so each image it
// can name must be one the embedded catalog offers. Without this, a catalog
// edit that renames a Bazzite NVIDIA image passes every test above while the
// warning names an image the picker no longer lists.
func TestGPUSteeringNamesCatalogImages(t *testing.T) {
	if embeddedCatalogErr != nil {
		t.Fatal(embeddedCatalogErr)
	}
	offered := map[string]bool{}
	for _, image := range embeddedCatalog {
		offered[image.ImageRef] = true
	}
	for _, ref := range []string{bazziteNvidiaOpen, bazziteNvidia} {
		if !offered[ref] {
			t.Errorf("GPU steering names %s, which the embedded catalog does not offer", ref)
		}
		if !isBazziteRef(ref) {
			t.Errorf("GPU steering names %s, outside the Bazzite repositories it checks (%s)", ref, bazziteRepoPrefix)
		}
	}
}

func TestOhioGPUSteering(t *testing.T) {
	const ohio, ohioNvidia = "ghcr.io/tuna-os/ohio:stable", "ghcr.io/tuna-os/ohio-nvidia:stable"
	cases := []struct {
		name, vendor, device, ref string
		offered                   bool
		warn, names               bool
	}{
		{"rtx on base image", "10DE", "2684", ohio, true, true, true},
		{"turing on base image", "10DE", "1F82", ohio, true, true, true},
		{"rtx on another base tag", "10DE", "2684", "ghcr.io/tuna-os/ohio:testing", true, true, true},
		// While the catalog holds the NVIDIA image, the warning stays but
		// must not send anyone to an image the picker does not list.
		{"rtx on base image, nvidia image held", "10DE", "2684", ohio, false, true, false},
		{"pascal on base image", "10DE", "1B80", ohio, true, true, false},
		{"amd on base image", "1002", "73BF", ohio, true, false, false},
		{"rtx on nvidia image", "10DE", "2684", ohioNvidia, true, false, false},
		{"pascal on nvidia image", "10DE", "1B80", ohioNvidia, true, true, false},
		{"nvidia on another tuna image", "10DE", "2684", "ghcr.io/tuna-os/ohio-installer:stable", true, false, false},
	}
	for _, c := range cases {
		got := ohioSteeringFindings(nvidiaGPUs(gpuHost(c.vendor, c.device)), c.ref, c.offered)
		if (len(got) > 0) != c.warn {
			t.Errorf("%s: findings = %v, want warn=%v", c.name, got, c.warn)
		}
		for _, f := range got {
			if f.Severity != HardwareWarning {
				t.Errorf("%s: severity %v, want warning", c.name, f.Severity)
			}
			if strings.Contains(f.Detail, ohioNvidia) != c.names {
				t.Errorf("%s: names the NVIDIA image = %v, want %v: %s", c.name, !c.names, c.names, f.Detail)
			}
		}
	}
	if len(gpuSteeringFindings(gpuHost("10DE", "2684"), ohio)) == 0 {
		t.Error("the preflight check does not reach the Ohio steering")
	}
}
