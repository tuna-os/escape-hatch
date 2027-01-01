//go:build windows

package main

import (
	"context"
	"time"
)

// computerIdentityScript only reads. A query that fails leaves its field empty.
const computerIdentityScript = `$ErrorActionPreference = 'SilentlyContinue'
$ProgressPreference = 'SilentlyContinue'
$WarningPreference = 'SilentlyContinue'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$bios = Get-CimInstance -ClassName Win32_BIOS
$enclosure = Get-CimInstance -ClassName Win32_SystemEnclosure | Select-Object -First 1
$macs = @(Get-CimInstance -ClassName Win32_NetworkAdapter -Filter 'PhysicalAdapter=TRUE' | Where-Object { $_.MACAddress } | ForEach-Object { [string]$_.MACAddress })
[pscustomobject]@{
    serialNumber = [string]$bios.SerialNumber
    assetTag     = [string]$enclosure.SMBIOSAssetTag
    hostname     = [System.Net.Dns]::GetHostName()
    macAddresses = $macs
} | ConvertTo-Json -Compress`

func readComputerIdentity(ctx context.Context) computerIdentity {
	ctx, cancel := context.WithTimeout(ctx, time.Minute)
	defer cancel()
	out, err := runPowerShellContext(ctx, computerIdentityScript)
	if err != nil {
		return computerIdentity{}
	}
	return parseComputerIdentity(out)
}
