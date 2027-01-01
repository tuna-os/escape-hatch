//go:build !windows

package main

import "context"

func readHostHardwareContext(context.Context) HostHardware { return readHostHardware() }

func readHostHardware() HostHardware {
	return HostHardware{
		Modules:       make(map[string]HostModule),
		Complete:      false,
		IncompleteWhy: "the Windows Plug and Play inventory is available only on Windows",
	}
}
