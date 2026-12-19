package drives

import (
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
)

func TestFileSizeOfARegularFile(t *testing.T) {
	path := filepath.Join(t.TempDir(), "image.iso")
	if err := os.WriteFile(path, make([]byte, 4096), 0o600); err != nil {
		t.Fatal(err)
	}
	f, err := os.Open(path)
	if err != nil {
		t.Fatal(err)
	}
	defer f.Close()

	got, err := FileSize(f)
	if err != nil || got != 4096 {
		t.Fatalf("FileSize = %d, %v; want 4096", got, err)
	}
	got, err = deviceSize(path)
	if err != nil || got != 4096 {
		t.Fatalf("deviceSize = %d, %v; want 4096", got, err)
	}
}

func TestDeviceSizeMissingPathFails(t *testing.T) {
	if _, err := deviceSize(filepath.Join(t.TempDir(), "absent")); err == nil {
		t.Fatal("a missing path has no size")
	}
}

func TestFileSizeOfAnUnseekableFileNamesIt(t *testing.T) {
	if runtime.GOOS == "windows" {
		t.Skip("pipe seek semantics differ on Windows")
	}
	r, w, err := os.Pipe()
	if err != nil {
		t.Fatal(err)
	}
	defer r.Close()
	defer w.Close()

	_, err = FileSize(r)
	if err == nil || !strings.Contains(err.Error(), r.Name()) {
		t.Fatalf("want an error naming %q, got %v", r.Name(), err)
	}
}
