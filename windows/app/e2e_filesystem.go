package main

import (
	"fmt"
	"os"
)

func e2eFilesystemCmdline() (string, error) {
	filesystem := os.Getenv("WOOTC_E2E_FILESYSTEM")
	if filesystem == "" {
		return "", nil
	}
	if os.Getenv("WOOTC_E2E_DRIVE") != "1" {
		return "", fmt.Errorf("WOOTC_E2E_FILESYSTEM requires E2E drive mode")
	}
	switch filesystem {
	case "xfs", "ext4", "btrfs":
		return " wootc.filesystem=" + filesystem, nil
	default:
		return "", fmt.Errorf("unsupported E2E filesystem %q", filesystem)
	}
}
