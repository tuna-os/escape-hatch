# Runs as SYSTEM in the guest while the app writes the virtual USB disk
# (item 6 of the MSIX checklist, lib/msix.sh). It logs each media helper that
# writes: integrity level, elevation, target drive and program path. It also
# hashes the image that the helper was given. The app deletes that image after
# a good write, so this opens the file when the helper starts and reads it at
# the end. lib/msix.sh puts the WootcIntegrity type (gui-native.sh) before
# this text, writes usb-watch.stop, and judges the log.
$ErrorActionPreference = 'Stop'
$log = Join-Path $PSScriptRoot 'usb-watch.log'
$stop = Join-Path $PSScriptRoot 'usb-watch.stop'
# The guest agent reads the log while this runs, and its open file refuses a
# writer for that moment.
function Write-Evidence([string]$Line) {
    foreach ($try in 1..40) {
        try { [IO.File]::AppendAllText($log, "$Line`r`n"); return }
        catch [IO.IOException] { Start-Sleep -Milliseconds 250 }
    }
    throw 'the evidence log could not be written'
}
function Get-Argument([string]$CommandLine, [string]$Name) {
    $found = [regex]::Match($CommandLine, "\s--$Name\s+(?:""([^""]*)""|(\S+))")
    if ($found.Groups[1].Success) { return $found.Groups[1].Value }
    return $found.Groups[2].Value
}
# Windows can redirect the app data of a packaged app to its package folder,
# which another account sees only at the real place.
function Open-Image([string]$Path) {
    $real = $Path -replace '\\AppData\\Local\\', '\AppData\Local\Packages\EscapeHatch.EscapeHatch_fjygz19jrdjsa\LocalCache\Local\'
    foreach ($candidate in $real, $Path) {
        if (Test-Path -LiteralPath $candidate -PathType Leaf) {
            $share = [IO.FileShare]::ReadWrite -bor [IO.FileShare]::Delete
            return New-Object IO.FileStream($candidate, [IO.FileMode]::Open, [IO.FileAccess]::Read, $share)
        }
    }
    return $null
}
$seen = @{}
$image = $null
try {
    Write-Evidence 'usb-watching'
    $deadline = (Get-Date).AddHours(2)
    while (-not (Test-Path -LiteralPath $stop)) {
        if ((Get-Date) -gt $deadline) { throw 'no stop file within two hours' }
        foreach ($p in @(Get-CimInstance Win32_Process -Filter "Name='tunaos-media-helper.exe'")) {
            if ($seen.ContainsKey($p.ProcessId) -or $p.CommandLine -notmatch '\swrite\s') { continue }
            $seen[$p.ProcessId] = $true
            $device = Get-Argument $p.CommandLine 'device'
            if ($null -eq $image) { $image = Open-Image (Get-Argument $p.CommandLine 'iso') }
            Write-Evidence ('usb-helper: pid=' + $p.ProcessId + ' ' + [WootcIntegrity]::Probe([int]$p.ProcessId) + ' device=' + $device + ' path=' + $p.ExecutablePath)
        }
        Start-Sleep -Milliseconds 300
    }
    if ($null -ne $image) {
        $sha = [Security.Cryptography.SHA256]::Create()
        $digest = [BitConverter]::ToString($sha.ComputeHash($image)).Replace('-', '').ToLowerInvariant()
        Write-Evidence ('usb-image: bytes=' + $image.Length + ' sha256=' + $digest)
    }
    Write-Evidence 'usb-watch-done'
} catch {
    Write-Evidence ('usb-watch-failed: ' + $_.Exception.Message)
} finally {
    if ($null -ne $image) { $image.Dispose() }
}
