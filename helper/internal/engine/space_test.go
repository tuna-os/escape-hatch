package engine

import (
	"errors"
	"path/filepath"
	"strings"
	"testing"

	"github.com/tuna-os/media-writer/helper/internal/protocol"
)

// hugeImage is a compressed size no test machine has the disk for, so the
// preflight must refuse it whatever the host's free space is.
const hugeImage = int64(1) << 50

func storageError(t *testing.T, err error) *protocol.Error {
	t.Helper()
	var pe *protocol.Error
	if !errors.As(err, &pe) {
		t.Fatalf("want a *protocol.Error, got %T: %v", err, err)
	}
	if pe.Kind != protocol.KindStorage {
		t.Fatalf("kind %q, want %q", pe.Kind, protocol.KindStorage)
	}
	return pe
}

func TestCheckSpaceRefusesWhenTheDiskIsTooSmall(t *testing.T) {
	dir := t.TempDir()
	work, out := Requirement(hugeImage, 0)

	pe := storageError(t, CheckSpace(dir, dir, hugeImage, 0, 0))

	// The work dir and the ISO share a disk here, so both add up.
	if got := pe.Extra["requiredBytes"]; got != work+out {
		t.Errorf("requiredBytes %v, want %d", got, work+out)
	}
	if _, ok := pe.Extra["availableBytes"].(uint64); !ok {
		t.Errorf("availableBytes %T, want uint64", pe.Extra["availableBytes"])
	}
	if got := pe.Extra["path"]; got != dir {
		t.Errorf("path %v, want %s", got, dir)
	}
	if !strings.Contains(pe.Message, dir) || !strings.Contains(pe.Message, "Free up some space") {
		t.Errorf("message does not name the directory and the remedy: %q", pe.Message)
	}
}

func TestCheckSpaceSubtractsDownloadsKeptFromAFailedTry(t *testing.T) {
	dir := t.TempDir()
	work, out := Requirement(hugeImage, 0)

	// Kept downloads already sit in the work dir, so only the ISO is left.
	pe := storageError(t, CheckSpace(dir, dir, hugeImage, 0, work))
	if got := pe.Extra["requiredBytes"]; got != out {
		t.Errorf("requiredBytes %v, want the ISO share %d", got, out)
	}

	// More cached bytes than the work dir needs must not drive the need negative.
	pe = storageError(t, CheckSpace(dir, dir, hugeImage, 0, work*2))
	if got := pe.Extra["requiredBytes"]; got != out {
		t.Errorf("requiredBytes with oversized cache %v, want %d", got, out)
	}
}

func TestCheckSpaceDoesNotRefuseWhenFreeSpaceIsUnknown(t *testing.T) {
	missing := filepath.Join(t.TempDir(), "missing")
	if err := CheckSpace(missing, missing, hugeImage, 0, 0); err != nil {
		t.Fatalf("an unreadable location must let the build try, got %v", err)
	}
}
