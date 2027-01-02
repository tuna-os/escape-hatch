package main

import (
	"errors"
	"fmt"
	"io/fs"
	"os"
	"path/filepath"
)

// ── --discover ───────────────────────────────────────────────────────────────
// ADR 0005 delivery item 5: the bootstrap config of a USB stick is
// \tunaos\bootstrap.json on a removable drive. Nothing is read here: the path
// goes to the same pipeline as --config.

const (
	reasonConfigNotFound      = "config-not-found"
	reasonConfigMultipleFound = "config-multiple-found"
)

// discoverBootstrapConfig finds the one bootstrap file on the removable
// drives. It returns a reason code and an error when there is not exactly one.
func discoverBootstrapConfig(roots func() ([]string, error)) (string, string, error) {
	if roots == nil {
		return "", reasonConfigNotFound, errors.New("this computer cannot list removable drives")
	}
	list, err := roots()
	if err != nil {
		return "", reasonConfigUnreadable, fmt.Errorf("the removable drives could not be listed: %w", err)
	}
	var found []string
	for _, drive := range list {
		dir := filepath.Join(drive, "tunaos")
		info, err := os.Lstat(dir)
		if errors.Is(err, fs.ErrNotExist) {
			continue
		}
		if err != nil {
			return "", reasonConfigUnreadable, err
		}
		if !info.IsDir() {
			return "", reasonConfigUnreadable, fmt.Errorf("%s is not a folder", dir)
		}
		path := filepath.Join(dir, "bootstrap.json")
		info, err = os.Lstat(path)
		if errors.Is(err, fs.ErrNotExist) {
			continue
		}
		if err != nil {
			return "", reasonConfigUnreadable, err
		}
		if !info.Mode().IsRegular() {
			return "", reasonConfigUnreadable, fmt.Errorf("%s is not a regular file", path)
		}
		found = append(found, path)
	}
	switch len(found) {
	case 0:
		return "", reasonConfigNotFound, errors.New(`no removable drive has \tunaos\bootstrap.json`)
	case 1:
		return found[0], "", nil
	}
	return "", reasonConfigMultipleFound, errors.New(`more than one removable drive has \tunaos\bootstrap.json; remove all but one`)
}
