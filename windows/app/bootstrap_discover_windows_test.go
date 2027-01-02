//go:build windows

package main

import (
	"fmt"
	"io/fs"
	"os"
	"os/exec"
	"path/filepath"
	"testing"

	"golang.org/x/sys/windows"
)

func TestNoMediaError(t *testing.T) {
	for _, code := range []windows.Errno{windows.ERROR_NOT_READY, windows.ERROR_NO_MEDIA_IN_DRIVE, windows.ERROR_DEVICE_NOT_CONNECTED, windows.ERROR_UNRECOGNIZED_MEDIA, windows.ERROR_UNRECOGNIZED_VOLUME} {
		err := &fs.PathError{Op: "lstat", Path: `E:\tunaos`, Err: code}
		if !noMediaError(err) || !noMediaError(fmt.Errorf("wrapped: %w", err)) {
			t.Errorf("%v is not treated as no media", code)
		}
	}
	if noMediaError(&fs.PathError{Op: "lstat", Path: `E:\tunaos`, Err: windows.ERROR_ACCESS_DENIED}) {
		t.Error("access denied must stay an error")
	}
}

func TestDiscoverBootstrapConfigRefusesJunction(t *testing.T) {
	root := t.TempDir()
	target := t.TempDir()
	if err := os.WriteFile(filepath.Join(target, "bootstrap.json"), []byte(bootstrapTry), 0o600); err != nil {
		t.Fatal(err)
	}
	link := filepath.Join(root, "tunaos")
	if out, err := exec.Command("cmd", "/c", "mklink", "/J", link, target).CombinedOutput(); err != nil {
		t.Skipf("mklink /J failed: %v: %s", err, out)
	}
	path, reason, err := discoverBootstrapConfig(func() ([]string, error) { return []string{root}, nil })
	if reason != reasonConfigUnreadable || err == nil || path != "" {
		t.Errorf("junction: path %q reason %q err %v", path, reason, err)
	}
}
