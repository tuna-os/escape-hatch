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

// discoverLstat and discoverNoMedia are variables so that tests can stand in
// for a removable drive with no disk in it.
var (
	discoverLstat   = os.Lstat
	discoverNoMedia = noMediaError
)

// lstatOnStick reports whether path is absent. A missing path and a drive with
// no media (or media that went away during the call) both count as absent: an
// empty card reader must not stop the search of the drives after it.
func lstatOnStick(path string) (fs.FileInfo, bool, error) {
	info, err := discoverLstat(path)
	if err == nil {
		return info, false, nil
	}
	if errors.Is(err, fs.ErrNotExist) || discoverNoMedia(err) {
		return nil, true, nil
	}
	return nil, false, err
}

// discoverBootstrapConfig finds the one bootstrap file on the removable
// drives. It returns a reason code and an error when there is not exactly one.
// The stick folder and the file must both be plain entries on the drive, so a
// link, junction or reparse point cannot lead to a config off the stick.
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
		info, absent, err := lstatOnStick(dir)
		if absent {
			continue
		}
		if err != nil {
			return "", reasonConfigUnreadable, err
		}
		if !plainDirectory(info) {
			return "", reasonConfigUnreadable, fmt.Errorf("%s is not a plain folder (a link, junction or reparse point)", dir)
		}
		path := filepath.Join(dir, "bootstrap.json")
		info, absent, err = lstatOnStick(path)
		if absent {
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
