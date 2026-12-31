package engine

import (
	"fmt"
	"math"
	"path/filepath"

	"github.com/tuna-os/media-writer/helper/internal/protocol"
)

// Disk model of one build, from the engine's layout (cmd/purebuild) and
// measured runs. The peak is while the ISO is written: the work dir still
// holds the EROFS live root (S) and the compressed layers (C) that become
// the ISO's offline install source, and the ISO itself is S + C. So
//
//	ISO       ≈ isoSize(compressed)
//	work peak ≈ ISO + slackWork   (efi.img, initrd, trimmed tree leftovers)
//	out       ≈ ISO + slackOut
//
// and both add up when the work dir and the ISO share a disk (the usual
// case): need ≈ 2 × isoSize + 1.25 GiB.
//
// ISO size is not a fixed multiple of the compressed size: small images grow
// more than large ones. So the estimate takes IsoRatio for the first
// isoKnee bytes and isoRatioAbove for the rest.
//
// Measured, linux/amd64, decimal GB; "peak" is work dir + ISO, sampled each
// second, and every peak was during the ISO write:
//
//	image (manifest digest when recorded)     compressed  live root   ISO   peak   asks
//	flounder:xfce (2026-11-29)                      1.12       5.94   7.23  14.52    20
//	flounder:xfce (2026-12-31)                      1.12       5.94   7.23  15.36    20
//	bonito:kde-nvidia (2026-12-31)                  4.02      15.75  20.58  43.21    51
//	kinoite-main-hardened (2026-12-31,              4.52      10.36  15.48  31.17    55
//	  sha256:48e2d1a4a8d5…)
//	blue95 (2026-12-31)                             5.35      13.59  19.53  39.96    62
//
// A UX test saw an XFCE image of 1.12 GB make an 8.8 GB ISO (7.9 ×), which
// IsoRatio covers. Above isoKnee the closest measurement is bonito, where
// the model keeps 17 % to spare.
//
// Downloads kept from a failed try (the regcache directory) already sit on
// the disk and become part of the work dir, so they are subtracted.
const (
	// IsoRatio is ISO size / compressed size, up to isoKnee.
	IsoRatio = 8.0
	// isoRatioAbove is the ISO growth per compressed byte above isoKnee.
	isoRatioAbove = 4.0
	isoKnee       = int64(2) << 30
	// UnknownCompressed is assumed when a request's size is not in the catalog.
	UnknownCompressed = int64(2500) << 20
	slackWork         = int64(1) << 30
	slackOut          = int64(256) << 20
)

// A payload image (the system of a custom image's stick) is not unpacked: its
// compressed layers are kept in the work dir and copied onto the ISO.

// Requirement returns the bytes needed in the work dir and for the ISO.
func Requirement(compressed, payload int64) (work, out int64) {
	if compressed <= 0 {
		compressed = UnknownCompressed
	}
	iso := isoSize(compressed)
	return iso + payload + slackWork, iso + payload + slackOut
}

// isoSize is the estimated size of the ISO, on the high side.
func isoSize(compressed int64) int64 {
	below := min(compressed, isoKnee)
	return int64(float64(below)*IsoRatio + float64(compressed-below)*isoRatioAbove)
}

// SpaceCheck is the free-space preflight Build runs; tests of callers that
// use a fake engine replace it so they do not depend on the host's disk.
var SpaceCheck = CheckSpace

// CheckSpace fails with a `storage` error when the work and output
// locations cannot hold the build. cached is the bytes of downloads kept in
// the work dir from an earlier try.
func CheckSpace(workDir, outDir string, compressed, payload, cached int64) error {
	work, out := Requirement(compressed, payload)
	work = max(work-cached, 0)
	if sameVolume(workDir, outDir) {
		return CheckFree(workDir, work+out)
	}
	if err := CheckFree(workDir, work); err != nil {
		return err
	}
	return CheckFree(outDir, out)
}

// CheckFree fails with a `storage` error when dir has less than need bytes free.
func CheckFree(dir string, need int64) error {
	free, err := freeBytes(dir)
	if err != nil {
		return nil // unknown: let the job try rather than refuse
	}
	if free >= uint64(need) {
		return nil
	}
	if abs, err := filepath.Abs(dir); err == nil {
		dir = abs
	}
	return &protocol.Error{
		Kind: protocol.KindStorage,
		Message: fmt.Sprintf("This needs about %d GB free in %s; there is %d GB. Free up some space and try again.",
			int64(math.Ceil(float64(need)/1e9)), dir, int64(math.Floor(float64(free)/1e9))),
		Extra: map[string]any{"requiredBytes": need, "availableBytes": free, "path": dir},
	}
}
