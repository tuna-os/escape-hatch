//go:build windows

package main

import (
	"fmt"
	"io/fs"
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
