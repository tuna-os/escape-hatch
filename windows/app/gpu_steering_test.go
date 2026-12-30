package main

import (
	"reflect"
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
		got := gpuSteeringFindings(gpuHost(c.vendor, c.device), c.ref, false)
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
	// Aurora is not here: its NVIDIA image is not in the shared catalog yet.
	for _, ref := range []string{"ghcr.io/projectbluefin/dakota-nvidia:stable", "ghcr.io/ublue-os/bluefin-nvidia-open:stable"} {
		if !offered[ref] {
			t.Errorf("GPU steering uses %s, which the embedded catalog does not offer", ref)
		}
	}
	for base, nvidia := range nvidiaVariants {
		if !offered[base] {
			t.Errorf("GPU steering checks %s, which the embedded catalog does not offer", base)
		}
		if base == nvidia {
			t.Errorf("GPU steering sends %s to itself", base)
		}
	}
	for _, ref := range []string{bazziteNvidiaOpen, bazziteNvidia} {
		if !offered[ref] {
			t.Errorf("GPU steering uses %s, which the embedded catalog does not offer", ref)
		}
		if !isBazziteRef(ref) {
			t.Errorf("GPU steering names %s, outside the Bazzite repositories it checks (%s)", ref, bazziteRepoPrefix)
		}
	}
}

func TestOhioGPUSteering(t *testing.T) {
	const ohio, ohioNvidia = "ghcr.io/tuna-os/ohio:stable", "ghcr.io/tuna-os/ohio-nvidia:stable"
	const ohioNvidiaName = "Ohio (NVIDIA)"
	cases := []struct {
		name, vendor, device, ref string
		warn                      bool
	}{
		{"rtx on base image", "10DE", "2684", ohio, true},
		{"turing on base image", "10DE", "1F82", ohio, true},
		{"rtx on another base tag", "10DE", "2684", "ghcr.io/tuna-os/ohio:testing", true},
		{"pascal on base image", "10DE", "1B80", ohio, true},
		{"amd on base image", "1002", "73BF", ohio, false},
		{"rtx on nvidia image", "10DE", "2684", ohioNvidia, true},
		{"pascal on nvidia image", "10DE", "1B80", ohioNvidia, true},
		{"nvidia on another tuna image", "10DE", "2684", "ghcr.io/tuna-os/ohio-installer:stable", false},
	}
	// The picker offers the NVIDIA image, but it starts with the installer's
	// kernel (#717), so no warning may recommend it.
	images := []Image{{Name: ohioNvidiaName, ImageRef: ohioNvidia}}
	for _, c := range cases {
		got := gpuSteeringFindingsFor(gpuHost(c.vendor, c.device), c.ref, images, false)
		if (len(got) > 0) != c.warn {
			t.Errorf("%s: findings = %v, want warn=%v", c.name, got, c.warn)
		}
		for _, f := range got {
			if f.Severity != HardwareWarning {
				t.Errorf("%s: severity %v, want warning", c.name, f.Severity)
			}
			if strings.Contains(f.Detail, ohioNvidiaName) {
				t.Errorf("%s: recommends the NVIDIA image: %s", c.name, f.Detail)
			}
		}
	}
	if len(gpuSteeringFindings(gpuHost("10DE", "2684"), ohio, false)) == 0 {
		t.Error("the preflight check does not reach the Ohio steering")
	}
}

// Each warning names the image by its catalog name, and only when the active
// brand lets the user pick it, "Show untested systems" included. The TunaOS catalog
// lists the same NVIDIA images as the shared one.
func TestGPUSteeringActiveBrandCatalog(t *testing.T) {
	const (
		dakota       = "ghcr.io/projectbluefin/dakota:stable"
		dakotaNvidia = "ghcr.io/projectbluefin/dakota-nvidia:stable"
		bluefin      = "ghcr.io/ublue-os/bluefin:stable"
		bluefinOpen  = "ghcr.io/ublue-os/bluefin-nvidia-open:stable"
		aurora       = "ghcr.io/ublue-os/aurora:stable"
		auroraOpen   = "ghcr.io/ublue-os/aurora-nvidia-open:stable"
		bazzite      = "ghcr.io/ublue-os/bazzite:stable"
		bazziteOpen  = "ghcr.io/ublue-os/bazzite-nvidia-open:stable"
		bazziteOld   = "ghcr.io/ublue-os/bazzite-nvidia:stable"
		rtx, pascal  = "2684", "1B80"

		dakotaNvidiaDigest = "ghcr.io/projectbluefin/dakota-nvidia@sha256:f5cf38f679247efefc06eb2b76494148a365e88afad0f33f8fbb2b72ed62647e"
	)
	names := []string{"Bluefin (NVIDIA)", "Bluefin Classic (NVIDIA)", "Bazzite (NVIDIA Open)", "Bazzite (NVIDIA Legacy)"}
	cases := []struct {
		name, brand, vendor, device, ref string
		warn                             bool
		names                            string
	}{
		{"rtx on bluefin", "wootc", "10DE", rtx, dakota, true, ""},
		{"rtx on bluefin classic", "wootc", "10DE", rtx, bluefin, true, "Bluefin Classic (NVIDIA)"},
		{"rtx on aurora, nvidia image not in catalog", "wootc", "10DE", rtx, aurora, true, ""},
		{"rtx on bazzite", "wootc", "10DE", rtx, bazzite, true, "Bazzite (NVIDIA Open)"},
		{"pascal on bazzite", "wootc", "10DE", pascal, bazzite, true, "Bazzite (NVIDIA Legacy)"},
		{"pascal on bazzite open", "wootc", "10DE", pascal, bazziteOpen, true, "Bazzite (NVIDIA Legacy)"},
		{"rtx on bazzite legacy", "wootc", "10DE", rtx, bazziteOld, true, "Bazzite (NVIDIA Open)"},
		// The NVIDIA images need Turing or newer, so an older card gets the
		// warning but no image that would not support it.
		{"pascal on bluefin", "wootc", "10DE", pascal, dakota, true, ""},
		{"pascal on bluefin classic", "wootc", "10DE", pascal, bluefin, true, ""},
		{"pascal on bluefin nvidia", "wootc", "10DE", pascal, dakotaNvidia, true, ""},
		{"pascal on bluefin classic nvidia", "wootc", "10DE", pascal, bluefinOpen, true, ""},
		{"pascal on aurora nvidia", "wootc", "10DE", pascal, auroraOpen, true, ""},
		// The composefs NVIDIA images start with the installer's kernel (#717):
		// they get a warning of their own, and no warning recommends them.
		{"rtx on bluefin nvidia", "wootc", "10DE", rtx, dakotaNvidia, true, ""},
		{"turing on bluefin nvidia", "wootc", "10DE", "1F82", dakotaNvidia, true, ""},
		{"rtx on bluefin nvidia by digest", "wootc", "10DE", rtx, dakotaNvidiaDigest, true, ""},
		{"pascal on bluefin nvidia by digest", "wootc", "10DE", pascal, dakotaNvidiaDigest, true, ""},
		{"amd on bluefin nvidia", "wootc", "1002", "73BF", dakotaNvidia, false, ""},
		{"rtx on bluefin classic nvidia", "wootc", "10DE", rtx, bluefinOpen, false, ""},
		{"amd on bluefin", "wootc", "1002", "73BF", dakota, false, ""},
		{"amd on aurora", "wootc", "1002", "73BF", aurora, false, ""},

		{"tunaos: rtx on bluefin", "tunaos", "10DE", rtx, dakota, true, ""},
		{"tunaos: rtx on bluefin nvidia", "tunaos", "10DE", rtx, dakotaNvidia, true, ""},
		{"tunaos: rtx on bluefin classic", "tunaos", "10DE", rtx, bluefin, true, "Bluefin Classic (NVIDIA)"},
		{"tunaos: rtx on aurora", "tunaos", "10DE", rtx, aurora, true, ""},
		{"tunaos: rtx on bazzite", "tunaos", "10DE", rtx, bazzite, true, "Bazzite (NVIDIA Open)"},
		{"tunaos: pascal on bazzite open", "tunaos", "10DE", pascal, bazziteOpen, true, "Bazzite (NVIDIA Legacy)"},
		{"tunaos: rtx on bazzite legacy", "tunaos", "10DE", rtx, bazziteOld, true, "Bazzite (NVIDIA Open)"},
	}
	previous := brandID
	t.Cleanup(func() { brandID = previous })
	for _, c := range cases {
		brandID = c.brand
		got := gpuSteeringFindings(gpuHost(c.vendor, c.device), c.ref, false)
		if (len(got) > 0) != c.warn {
			t.Errorf("%s: findings = %v, want warn=%v", c.name, got, c.warn)
		}
		for _, f := range got {
			if f.Severity != HardwareWarning {
				t.Errorf("%s: severity %v, want warning", c.name, f.Severity)
			}
			if strings.Contains(f.Detail, "ghcr.io/") {
				t.Errorf("%s: shows a raw image ref: %s", c.name, f.Detail)
			}
			for _, name := range names {
				if strings.Contains(f.Detail, name) != (name == c.names) {
					t.Errorf("%s: want the image named %q: %s", c.name, c.names, f.Detail)
				}
			}
		}
	}
}

// An organization that allows only some images must not see a suggestion for
// one that the installer then refuses.
func TestGPUSteeringRespectsAllowedImages(t *testing.T) {
	const bluefin = "ghcr.io/ublue-os/bluefin:stable"
	previous := managedPolicyReader
	t.Cleanup(func() { managedPolicyReader = previous })
	managedPolicyReader = func() (ManagedPolicy, error) {
		return ManagedPolicy{AllowedImages: []string{bluefin}}, nil
	}
	got := gpuSteeringFindings(gpuHost("10DE", "2684"), bluefin, false)
	if len(got) != 1 {
		t.Fatalf("findings = %v, want one warning", got)
	}
	if strings.Contains(got[0].Detail, "Bluefin Classic (NVIDIA)") {
		t.Errorf("names an image the policy does not allow: %s", got[0].Detail)
	}
}

// With Secure Boot off, the GRUB chain sets the composefs system to start the
// image's own kernel (#839), so the warning differs from the one with Secure
// Boot on or unknown. The other chains write no own-kernel entry.
func TestGPUSteeringBySecureBootState(t *testing.T) {
	detail := func(ref, bootloader string, on, known bool) string {
		t.Helper()
		got := gpuSteeringFindings(gpuHost("10DE", "2684"), ref, startsOwnKernel(bootloader, on, known))
		if len(got) != 1 || got[0].Severity != HardwareWarning {
			t.Fatalf("%s %s on=%v known=%v: want one warning, got %+v", ref, bootloader, on, known, got)
		}
		return got[0].Detail
	}
	for _, ref := range []string{dakotaNvidiaRepo + ":stable", ohioNvidia} {
		on := detail(ref, "auto", true, true)
		if unknown := detail(ref, "auto", false, false); unknown != on {
			t.Errorf("%s: unknown Secure Boot must warn as Secure Boot on does", ref)
		}
		if off := detail(ref, "auto", false, true); off == on {
			t.Errorf("%s: Secure Boot off must warn differently from on", ref)
		}
		for _, bootloader := range []string{"grub2", "systemd-boot"} {
			if off := detail(ref, bootloader, false, true); off != on {
				t.Errorf("%s: %s writes no own-kernel entry; its warning must not change", ref, bootloader)
			}
		}
	}
	// An older GPU keeps its own warning.
	older := gpuHost("10DE", "1B80")
	ref := dakotaNvidiaRepo + ":stable"
	if !reflect.DeepEqual(gpuSteeringFindings(older, ref, true), gpuSteeringFindings(older, ref, false)) {
		t.Error("the older-GPU warning must not depend on the kernel")
	}
}
