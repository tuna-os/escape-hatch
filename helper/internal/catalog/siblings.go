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
// To add or move a pin, take every value from the published image: the ref is
// the manifest digest (never a tag, which can move), sha256 and sizeBytes are
// in its config blob, and receiptDigest is its
// org.tunaos.installer.receipt-sha256 annotation. compressedSize is the
// download: the sum of its distinct layers. The repository must have a signer
// in internal/engine/signers.go. Then stage it with `medium`, which checks the
// signature and the receipt.
var siblings = []sibling{
	{
		// ohio-installer:ohio-tuna-20261213, image-installer run 49049779386.
		base: Base{ID: "ohio", Label: "GNOME OS (alpha)"},
		target: Target{
			ID:             "ohio:tuna:linux/amd64",
			Base:           "ohio",
			Desktop:        "tuna",
			Platform:       "linux/amd64",
			Edition:        "standard",
			Hardware:       "generic",
			Image:          "ghcr.io/tuna-os/ohio:stable",
			CompressedSize: 5658914817,
			// The run that published the pinned image installed that image
			// first; `medium` checks its receipt before the app writes it.
			Tested:   "passed",
			TestNote: "This installer passed its installation test on 13 December 2026.",
			Installer: &Installer{
				Ref:            "ghcr.io/tuna-os/ohio-installer@sha256:a886d4719f2a6384989471762e52c4cebaa63d3c1d4ab47085bbebd99ec8a7ed",
				ManifestDigest: "sha256:a886d4719f2a6384989471762e52c4cebaa63d3c1d4ab47085bbebd99ec8a7ed",
				SHA256:         "sha256:327cabd40d2e7fac48affaad686b49639bcfbfb0547bbae4c1a573e070dc9921",
				SizeBytes:      22579003904,
				ReceiptDigest:  "sha256:111da880268b37131ffcff2c08de15b66c895ce835e00670c0b59b428ad964f6",
				CosignIdentity: "https://github.com/tuna-os/tunaOS/.github/workflows/image-installer.yml@c8eb42170503ea21e9f3d93e373df78ec612906f",
			},
		},
	},
}
