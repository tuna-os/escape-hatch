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
//	ISO       ≈ compressed × IsoRatio + isoBase
//	work peak ≈ ISO + slackWork   (efi.img, initrd, trimmed tree leftovers)
//	out       ≈ ISO + slackOut
//
// and both add up when the work dir and the ISO share a disk (the usual
// case): need ≈ 8 × compressed + 10 GB + 1.25 GiB.
//
// ISO / compressed falls as images grow, so one ratio cannot fit both ends:
//
//	image (linux/amd64)    compressed  live root  ISO      peak     need
//	flounder:xfce          1.12 GB     5.94 GB    7.23 GB  14.52 GB  21 GB
//	secureblue kinoite (1) 4.52 GB     10.36 GB   15.48 GB 30.96 GB  48 GB
//	winblues/blue95 (2)    5.35 GB     13.59 GB   19.53 GB 40.34 GB  55 GB
//
// flounder:xfce was measured on 2026-11-29, the others on 2026-12-31:
// (1) kinoite-main-hardened@sha256:48e2d1a4a8d5ccf9411f01661409b1a1d6014c3d7a269378659e58d142667205
// (2) blue95@sha256:c7edc5970b561ed18e6c924f7bc55ec0d55348e054ce173b17021dd0c5756ecd
// The need is at least 1.34 × each measured peak. A UX test also saw an XFCE
// image of 1.12 GB make an 8.8 GB ISO; the model allows 9.5 GB for it.
//
// Downloads kept from a failed try (the regcache directory) already sit on
// the disk and become part of the work dir, so they are subtracted.
const (
	// IsoRatio and isoBase give the ISO size from the compressed image size.
	IsoRatio = 4.0
	isoBase  = int64(5_000_000_000)
	// UnknownCompressed is assumed when a request's size is not in the catalog.
	UnknownCompressed = int64(2500) << 20
	slackWork         = int64(1) << 30
	slackOut          = int64(256) << 20
)

// Requirement returns the bytes needed in the work dir and for the ISO.
func Requirement(compressed int64) (work, out int64) {
	if compressed <= 0 {
		compressed = UnknownCompressed
	}
	iso := int64(float64(compressed)*IsoRatio) + isoBase
	return iso + slackWork, iso + slackOut
}

// SpaceCheck is the free-space preflight Build runs; tests of callers that
// use a fake engine replace it so they do not depend on the host's disk.
var SpaceCheck = CheckSpace

// CheckSpace fails with a `storage` error when the work and output
// locations cannot hold the build. cached is the bytes of downloads kept in
// the work dir from an earlier try.
func CheckSpace(workDir, outDir string, compressed, cached int64) error {
	work, out := Requirement(compressed)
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
