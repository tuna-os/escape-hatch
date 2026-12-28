package main

import (
	"fmt"
	"os"
	"path/filepath"
)

// stageFolderName is the folder in \wootc where the installed system writes
// the files of the small startup stage (STAGE_PATH in
// payload/migration/wootc-cfs-boot, docs/adr/0007-small-esp-first-stage.md).
const stageFolderName = "stage"

// cleanupBootFiles removes the files on the ESP and only then the stage folder
// of each wootc directory. The boot menu on the ESP names the files in that
// folder, so when the ESP cleanup fails they all stay (ADR 0007, section 6).
func cleanupBootFiles(cleanupESP func() error, wootcDirs []string) (stageErrs []string, espErr error) {
	if err := cleanupESP(); err != nil {
		return nil, err
	}
	for _, wDir := range wootcDirs {
		if err := os.RemoveAll(filepath.Join(wDir, stageFolderName)); err != nil {
			stageErrs = append(stageErrs, err.Error())
		}
	}
	return stageErrs, nil
}

// leftoverStageFolders reports each stage folder that is still there, or that
// could not be checked.
func leftoverStageFolders(wootcDirs []string) []string {
	var errs []string
	for _, wDir := range wootcDirs {
		path := filepath.Join(wDir, stageFolderName)
		if _, err := os.Stat(path); err == nil {
			errs = append(errs, fmt.Sprintf("%s was not removed", path))
		} else if !os.IsNotExist(err) {
			errs = append(errs, fmt.Sprintf("could not verify %s was removed: %v", path, err))
		}
	}
	return errs
}
