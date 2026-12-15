package main

import (
	_ "embed"
	"fmt"
	"regexp"
	"strings"
)

// GPU steering. Some systems ship one image per GPU family (Bazzite, Bluefin,
// Aurora and others): an image for AMD and Intel graphics, and NVIDIA builds
// with the open or the proprietary driver. The wrong pick is a broken first
// boot. This check reads the PCI display controllers Windows reports and
// compares them with the chosen image's group in data/gpu-variants.json,
// which app/catalog_sync.py generates from the catalog's `gpu` and
// `variantOf` fields.

const (
	pciVendorNVIDIA = "10DE"
	gpuNvidiaOpen   = "nvidia-open"
	gpuNvidia       = "nvidia"
	// First NVIDIA PCI device id of the Turing family (RTX 20, GTX 16). The
	// open kernel module supports Turing and newer; Pascal, Maxwell and older
	// sit below this id. Volta (0x1D81) is below it too and is not supported.
	nvidiaOpenFirstDeviceID = 0x1E00
)

//go:embed data/gpu-variants.json
var gpuVariantsJSON []byte

// gpuVariant is one image of a group: GPU is "" (AMD and Intel graphics),
// "nvidia" (proprietary driver) or "nvidia-open" (open kernel module).
type gpuVariant struct {
	ImageRef string `json:"imageRef"`
	Name     string `json:"name"`
	GPU      string `json:"gpu"`
}

type gpuGroup struct {
	Group  string       `json:"group"`
	Images []gpuVariant `json:"images"`
}

var gpuGroups, gpuGroupsErr = decodeGPUGroups(gpuVariantsJSON)

func decodeGPUGroups(data []byte) ([]gpuGroup, error) {
	var groups []gpuGroup
	if err := decodeStrictJSON(data, &groups); err != nil {
		return nil, fmt.Errorf("parse GPU variants: %w", err)
	}
	for _, group := range groups {
		for _, image := range group.Images {
			if image.ImageRef == "" || image.Name == "" ||
				(image.GPU != "" && image.GPU != gpuNvidia && image.GPU != gpuNvidiaOpen) {
				return nil, fmt.Errorf("parse GPU variants: bad image in group %q", group.Group)
			}
		}
	}
	return groups, nil
}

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

// nvidiaDriverFor names the driver that fits the NVIDIA GPUs: the open
// kernel module only when every NVIDIA GPU is Turing or newer.
func nvidiaDriverFor(ids []uint16) string {
	for _, id := range ids {
		if id < nvidiaOpenFirstDeviceID {
			return gpuNvidia
		}
	}
	return gpuNvidiaOpen
}

// gpuGroupOf returns the group and the variant of imageRef, if any.
func gpuGroupOf(groups []gpuGroup, imageRef string) (*gpuGroup, *gpuVariant) {
	for g := range groups {
		for i := range groups[g].Images {
			if groups[g].Images[i].ImageRef == imageRef {
				return &groups[g], &groups[g].Images[i]
			}
		}
	}
	return nil, nil
}

func (g *gpuGroup) variant(gpu string) *gpuVariant {
	for i := range g.Images {
		if g.Images[i].GPU == gpu {
			return &g.Images[i]
		}
	}
	return nil
}

func gpuSteeringFindings(host HostHardware, imageRef string) []HardwareFinding {
	return gpuSteeringFindingsIn(gpuGroups, host, imageRef)
}

// gpuSteeringFindingsIn warns when an image does not match this PC's NVIDIA
// GPU and another image of its group does. It says nothing for images
// without NVIDIA variants and for PCs without NVIDIA.
func gpuSteeringFindingsIn(groups []gpuGroup, host HostHardware, imageRef string) []HardwareFinding {
	ids := nvidiaGPUs(host)
	if len(ids) == 0 {
		return nil
	}
	group, chosen := gpuGroupOf(groups, imageRef)
	if group == nil {
		return nil
	}
	want := nvidiaDriverFor(ids)
	if chosen.GPU == want {
		return nil
	}
	better := group.variant(want)
	choose := func(v *gpuVariant) string {
		if v == nil {
			return ""
		}
		return " Choose " + v.Name + ", " + v.ImageRef + "."
	}
	switch chosen.GPU {
	case gpuNvidia:
		// The proprietary driver also runs newer cards; only point at the
		// open build when the group has one.
		if better == nil {
			return nil
		}
		return []HardwareFinding{{Severity: HardwareWarning, Subject: "NVIDIA graphics card",
			Detail: "this PC has an NVIDIA RTX 20, GTX 16 or newer card. " + better.Name + ", " + better.ImageRef +
				", fits it better than the proprietary driver in this image."}}
	case gpuNvidiaOpen:
		// The open driver does not run this card at all. The image for AMD
		// and Intel graphics at least starts the desktop (nouveau).
		if better == nil {
			better = group.variant("")
		}
		return []HardwareFinding{{Severity: HardwareWarning, Subject: "NVIDIA graphics card (older generation)",
			Detail: "this PC has an NVIDIA card older than the RTX 20 and GTX 16 series. The open driver in this image does not support it." + choose(better)}}
	default:
		// The proprietary build also fits a newer card when the group has
		// no open build.
		if better == nil && want == gpuNvidiaOpen {
			better = group.variant(gpuNvidia)
		}
		if better == nil {
			return nil
		}
		return []HardwareFinding{{Severity: HardwareWarning, Subject: "NVIDIA graphics card",
			Detail: "this PC has an NVIDIA graphics card, but this image is for AMD and Intel graphics. It can fail to start the desktop." + choose(better)}}
	}
}
