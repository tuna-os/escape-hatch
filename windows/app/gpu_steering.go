package main

import (
	"fmt"
	"regexp"
	"strings"
)

// GPU steering for the Bazzite and Ohio images. Bazzite ships one image per GPU
// family; the wrong pick is a broken first boot. This check reads the PCI
// display controllers Windows reports and compares them with the chosen image.

const (
	bazziteRepoPrefix = "ghcr.io/ublue-os/bazzite"
	bazziteNvidiaOpen = "ghcr.io/ublue-os/bazzite-nvidia-open:stable"
	bazziteNvidia     = "ghcr.io/ublue-os/bazzite-nvidia:stable"
	ohioRepo          = "ghcr.io/tuna-os/ohio"
	ohioNvidiaRepo    = "ghcr.io/tuna-os/ohio-nvidia"
	ohioNvidia        = ohioNvidiaRepo + ":stable"
	pciVendorNVIDIA   = "10DE"
	// First NVIDIA PCI device id of the Turing family (RTX 20, GTX 16). The
	// open kernel module supports Turing and newer; Pascal, Maxwell and older
	// sit below this id. Volta (0x1D81) is below it too and is not supported.
	nvidiaOpenFirstDeviceID = 0x1E00
)

var gpuModaliasPattern = regexp.MustCompile(`(?i)^pci:v0000([0-9A-F]{4})d0000([0-9A-F]{4})`)

// nvidiaGPUs returns the PCI device ids of the NVIDIA display controllers.
func nvidiaGPUs(host HostHardware) []uint16 {
	var ids []uint16
	for _, device := range host.Devices {
		if device.Bus != "pci" || device.PCIClass == nil || *device.PCIClass>>16 != 0x03 {
			continue
		}
		match := gpuModaliasPattern.FindStringSubmatch(device.Modalias)
		if match == nil || !strings.EqualFold(match[1], pciVendorNVIDIA) {
			continue
		}
		var id uint16
		if _, err := fmt.Sscanf(match[2], "%04X", &id); err == nil {
			ids = append(ids, id)
		}
	}
	return ids
}

// openDriverSupports reports whether every NVIDIA GPU is Turing or newer, the
// ones the open kernel module supports.
func openDriverSupports(ids []uint16) bool {
	for _, id := range ids {
		if id < nvidiaOpenFirstDeviceID {
			return false
		}
	}
	return true
}

// bazziteNvidiaImage names the Bazzite image that matches the NVIDIA GPUs:
// the open driver image only when every NVIDIA GPU is Turing or newer.
func bazziteNvidiaImage(ids []uint16) string {
	if openDriverSupports(ids) {
		return bazziteNvidiaOpen
	}
	return bazziteNvidia
}

func isBazziteRef(ref string) bool { return strings.HasPrefix(ref, bazziteRepoPrefix) }

func bazziteRefHasNvidia(ref string) bool {
	return strings.Contains(ref, "-nvidia")
}

// bazziteDXNvidiaPrefix: Bazzite DX builds its NVIDIA images from
// bazzite-deck-nvidia, which ships the open kernel module driver (the same
// 620-series driver as bazzite-nvidia-open; bazzite-nvidia has the 580-series
// legacy one), though the name has no "-open".
const bazziteDXNvidiaPrefix = "ghcr.io/ublue-os/bazzite-dx-nvidia"

// bazziteRefHasOpenDriver reports whether a Bazzite NVIDIA image ships the
// open kernel module driver.
func bazziteRefHasOpenDriver(ref string) bool {
	return strings.Contains(ref, "-nvidia-open") || strings.HasPrefix(ref, bazziteDXNvidiaPrefix)
}

// catalogOffers reports whether the embedded catalog lists the image. An entry
// that the shared catalog holds back is not in it.
func catalogOffers(ref string) bool {
	for _, image := range embeddedCatalog {
		if image.ImageRef == ref {
			return true
		}
	}
	return false
}

// ohioSteeringFindings warns when an Ohio image does not match the NVIDIA GPUs.
// Ohio has no NVIDIA driver; Ohio (NVIDIA) needs Turing or newer. The warning
// names Ohio (NVIDIA) only when nvidiaOffered says that the user can pick it.
func ohioSteeringFindings(ids []uint16, imageRef string, nvidiaOffered bool) []HardwareFinding {
	if len(ids) == 0 {
		return nil
	}
	repo, _, _ := strings.Cut(imageRef, ":")
	switch {
	case repo == ohioNvidiaRepo && !openDriverSupports(ids):
		return []HardwareFinding{{Severity: HardwareWarning, Subject: "NVIDIA graphics card (older generation)",
			Detail: "this PC has an NVIDIA card older than the RTX 20 and GTX 16 series. The driver in this image does not support it."}}
	case repo == ohioRepo:
		detail := "this PC has an NVIDIA graphics card, but this image has no NVIDIA driver. The desktop can be slow or fail to start."
		if nvidiaOffered && openDriverSupports(ids) {
			detail += " Choose Ohio (NVIDIA), " + ohioNvidia + ", instead."
		}
		return []HardwareFinding{{Severity: HardwareWarning, Subject: "NVIDIA graphics card", Detail: detail}}
	}
	return nil
}

// gpuSteeringFindings warns when a Bazzite or Ohio image does not match this
// PC's NVIDIA GPU. It says nothing for other images and for PCs without NVIDIA.
func gpuSteeringFindings(host HostHardware, imageRef string) []HardwareFinding {
	ids := nvidiaGPUs(host)
	if len(ids) == 0 {
		return nil
	}
	if !isBazziteRef(imageRef) {
		return ohioSteeringFindings(ids, imageRef, catalogOffers(ohioNvidia))
	}
	want := bazziteNvidiaImage(ids)
	base := imageRef
	if i := strings.IndexByte(base, ':'); i >= 0 {
		base = base[:i]
	}
	wantBase := want[:strings.IndexByte(want, ':')]
	if base == wantBase {
		return nil
	}
	// A deck, GNOME or other variant of the right driver family is the
	// user's own choice; only warn when the driver family is wrong.
	if bazziteRefHasNvidia(imageRef) {
		open := bazziteRefHasOpenDriver(imageRef)
		if open == (want == bazziteNvidiaOpen) {
			return nil
		}
		if open {
			return []HardwareFinding{{Severity: HardwareWarning, Subject: "NVIDIA graphics card (older generation)",
				Detail: "this PC has an NVIDIA card older than the RTX 20 and GTX 16 series. The open driver in this image does not support it. Choose Bazzite (NVIDIA Legacy), " + bazziteNvidia + "."}}
		}
		return []HardwareFinding{{Severity: HardwareWarning, Subject: "NVIDIA graphics card",
			Detail: "this PC has an NVIDIA RTX 20, GTX 16 or newer card. Bazzite (NVIDIA Open), " + bazziteNvidiaOpen + ", fits it better than the legacy driver in this image."}}
	}
	return []HardwareFinding{{Severity: HardwareWarning, Subject: "NVIDIA graphics card",
		Detail: "this PC has an NVIDIA graphics card, but this Bazzite image is for AMD and Intel graphics. It can fail to start the desktop. Choose " + want + " instead."}}
}
