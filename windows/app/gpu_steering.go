package main

import (
	"fmt"
	"regexp"
	"strings"
)

// GPU steering for the Bazzite, Bluefin, Aurora and Ohio images. They ship
// separate images for NVIDIA GPUs; the wrong pick is a broken first boot. This
// check reads the PCI display controllers Windows reports and compares them
// with the chosen image.

const (
	bazziteRepoPrefix = "ghcr.io/ublue-os/bazzite"
	bazziteNvidiaOpen = "ghcr.io/ublue-os/bazzite-nvidia-open:stable"
	bazziteNvidia     = "ghcr.io/ublue-os/bazzite-nvidia:stable"
	ohioRepo          = "ghcr.io/tuna-os/ohio"
	ohioNvidiaRepo    = "ghcr.io/tuna-os/ohio-nvidia"
	dakotaNvidiaRepo  = "ghcr.io/projectbluefin/dakota-nvidia"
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

// nvidiaVariants maps an image without an NVIDIA driver to the image of the
// same system that has one. Each NVIDIA image here needs Turing or newer.
var nvidiaVariants = map[string]string{
	"ghcr.io/projectbluefin/dakota:stable": dakotaNvidiaRepo + ":stable",
	"ghcr.io/ublue-os/bluefin:stable":      "ghcr.io/ublue-os/bluefin-nvidia-open:stable",
	"ghcr.io/ublue-os/aurora:stable":       "ghcr.io/ublue-os/aurora-nvidia-open:stable",
}

// imageRepo is the image ref without its tag or digest.
func imageRepo(ref string) string {
	if i := strings.IndexAny(ref, ":@"); i >= 0 {
		return ref[:i]
	}
	return ref
}

// isComposefsNvidiaImage reports whether the image is a composefs NVIDIA image.
// The NVIDIA driver in it is built for the image's own kernel, and an installed
// composefs system does not always start that kernel: see startsOwnKernel
// (#717). No warning may recommend such an image. Remove this when the
// installed system always starts its own kernel.
func isComposefsNvidiaImage(ref string) bool {
	repo := imageRepo(ref)
	return repo == dakotaNvidiaRepo || repo == ohioNvidiaRepo
}

// startsOwnKernel reports whether an installed composefs system is set to start
// the image's own kernel. wootc-cfs-boot adds that entry, and makes it the
// default, only when Secure Boot is off and Linux starts through GRUB. The
// "systemd-boot" plan uses another chain, and "grub2" installs no composefs
// system. The entry also needs room on the EFI partition, and the deployer
// kernel stays the fallback.
func startsOwnKernel(bootloader string, secureBootOn, secureBootKnown bool) bool {
	return bootloader == "auto" && secureBootKnown && !secureBootOn
}

// selectableImages lists the images this installer lets the user pick: the
// active brand's catalog after the channel, bundle and AllowedImages rules,
// plus the ones "Show untested systems" adds. An unreadable list offers nothing.
func selectableImages() []Image {
	root := wootcDir()
	images, err := imagesAt(root)
	if err != nil {
		return nil
	}
	untested, err := experimentalImagesAt(root)
	if err != nil {
		return images
	}
	return append(images, untested...)
}

// chooseInstead is the sentence that sends the user to another image, by its
// catalog name. It is empty when the user cannot pick that image.
func chooseInstead(ref string, selectable []Image) string {
	for _, image := range selectable {
		if image.ImageRef != ref {
			continue
		}
		if image.Status == "experimental" {
			return " Choose " + image.Name + " instead. It is not tested yet."
		}
		return " Choose " + image.Name + " instead."
	}
	return ""
}

func nvidiaWarning(subject, detail string) []HardwareFinding {
	return []HardwareFinding{{Severity: HardwareWarning, Subject: subject, Detail: detail}}
}

// hasGPURule reports whether the image can get a GPU warning. Only such an
// image is worth a device read.
func hasGPURule(ref string) bool {
	if isBazziteRef(ref) || imageRepo(ref) == ohioRepo || isComposefsNvidiaImage(ref) {
		return true
	}
	for base, nvidia := range nvidiaVariants {
		if ref == base || ref == nvidia {
			return true
		}
	}
	return false
}

// variantSteeringFindings warns when a Bluefin, Aurora or Ohio image does not
// match the NVIDIA GPUs. The base images have no NVIDIA driver; their NVIDIA
// images need Turing or newer, so an older GPU gets no suggestion. The
// composefs NVIDIA images warn on every NVIDIA GPU and are never suggested.
func variantSteeringFindings(ids []uint16, imageRef string, selectable []Image, ownKernel bool) []HardwareFinding {
	nvidia, isBase := nvidiaVariants[imageRef]
	if imageRepo(imageRef) == ohioRepo {
		nvidia, isBase = ohioNvidia, true
	}
	if isBase {
		detail := "this PC has an NVIDIA graphics card, but this image has no NVIDIA driver. The desktop can be slow or fail to start."
		if openDriverSupports(ids) && !isComposefsNvidiaImage(nvidia) {
			detail += chooseInstead(nvidia, selectable)
		}
		return nvidiaWarning("NVIDIA graphics card", detail)
	}
	composefsNvidia := isComposefsNvidiaImage(imageRef)
	isNvidia := composefsNvidia
	for _, ref := range nvidiaVariants {
		isNvidia = isNvidia || imageRef == ref
	}
	if isNvidia && !openDriverSupports(ids) {
		return nvidiaWarning("NVIDIA graphics card (older generation)",
			"this PC has an NVIDIA card older than the RTX 20 and GTX 16 series. The driver in this image does not support it.")
	}
	if composefsNvidia && ownKernel {
		return nvidiaWarning("NVIDIA graphics card",
			"the installed system is set to start the kernel of this image when the EFI partition has room for it. This is experimental and not tested on an NVIDIA PC. It uses the installer's kernel after a failed try, without that room, or after \"Replace Windows\". The NVIDIA driver in this image may not load with the installer's kernel.")
	}
	if composefsNvidia {
		return nvidiaWarning("NVIDIA graphics card",
			"the installed system starts with the installer's kernel, not the kernel of this image. The NVIDIA driver in this image may not load. The desktop can be slow or fail to start.")
	}
	return nil
}

// gpuSteeringFindings warns when a Bazzite, Bluefin, Aurora or Ohio image does
// not match this PC's NVIDIA GPU. It says nothing for other images and for PCs
// without NVIDIA.
func gpuSteeringFindings(host HostHardware, imageRef string, ownKernel bool) []HardwareFinding {
	return gpuSteeringFindingsFor(host, imageRef, selectableImages(), ownKernel)
}

// gpuSteeringFindingsFor names another image only when selectable lists it.
func gpuSteeringFindingsFor(host HostHardware, imageRef string, selectable []Image, ownKernel bool) []HardwareFinding {
	ids := nvidiaGPUs(host)
	if len(ids) == 0 || !hasGPURule(imageRef) {
		return nil
	}
	if !isBazziteRef(imageRef) {
		return variantSteeringFindings(ids, imageRef, selectable, ownKernel)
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
			return nvidiaWarning("NVIDIA graphics card (older generation)",
				"this PC has an NVIDIA card older than the RTX 20 and GTX 16 series. The open driver in this image does not support it."+chooseInstead(want, selectable))
		}
		return nvidiaWarning("NVIDIA graphics card",
			"this PC has an NVIDIA RTX 20, GTX 16 or newer card. The open driver fits it better than the legacy driver in this image."+chooseInstead(want, selectable))
	}
	return nvidiaWarning("NVIDIA graphics card",
		"this PC has an NVIDIA graphics card, but this Bazzite image is for AMD and Intel graphics. It can fail to start the desktop."+chooseInstead(want, selectable))
}
