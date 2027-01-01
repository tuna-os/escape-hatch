package catalog

// sibling is a TunaOS image built in its own repository, offered from its
// pinned installer image.
type sibling struct {
	base   Base
	target Target
}

// siblings are the targets the website's documents cannot carry: tunaOS
// generates those from its own build matrix, and each refresh replaces them.
// This list is part of the helper, so a refresh keeps it and the app offers
// it with the live and with the embedded documents. Once the website lists a
// target, its entry wins (Model).
//
// The sibling-pins.yml workflow moves the pin to each newer image, so do not
// edit one by hand. To add a pin, take every value from the published image,
// and add the sibling to .github/scripts/sibling_pins.py. The ref is
// the manifest digest (never a tag, which can move), sha256 and sizeBytes are
// in its config blob, and receiptDigest is its
// org.tunaos.installer.receipt-sha256 annotation. compressedSize is the
// download: the sum of its distinct layers. The repository must have a signer
// in internal/engine/signers.go. Then stage it with `medium`, which checks the
// signature and the receipt.
var siblings = []sibling{
	{
		// ohio-installer:ohio-tuna-20270101, image-installer run 53121221907.
		base: Base{ID: "ohio", Label: "GNOME OS (alpha)"},
		target: Target{
			ID:             "ohio:tuna:linux/amd64",
			Base:           "ohio",
			Desktop:        "tuna",
			Platform:       "linux/amd64",
			Edition:        "standard",
			Hardware:       "generic",
			Image:          "ghcr.io/tuna-os/ohio:stable",
			CompressedSize: 6191566214,
			// The run that published the pinned image installed that image
			// first; `medium` checks its receipt before the app writes it.
			Tested:   passed,
			TestNote: "This installer passed its installation test on 1 January 2027.",
			Installer: &Installer{
				Ref:            "ghcr.io/tuna-os/ohio-installer@sha256:6bf13ca6d8fa67c28746edac3820e482916d57221e7090a80e3ada1036cc205c",
				ManifestDigest: "sha256:6bf13ca6d8fa67c28746edac3820e482916d57221e7090a80e3ada1036cc205c",
				SHA256:         "sha256:3d0475f7251e9f42b5ba3d2c0afc84e7401a5b315d22260e7546dc0cd618cd1c",
				SizeBytes:      26754435072,
				ReceiptDigest:  "sha256:a0441fd18e7a178435b782eebfb7fc9f03538a1acde07975a1cea08ca96c84bc",
				CosignIdentity: "https://github.com/tuna-os/tunaOS/.github/workflows/image-installer.yml@7427d75c9ecf5edb0fb10bfe11d237a070b166a8",
			},
		},
	},
}
