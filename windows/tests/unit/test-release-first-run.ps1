# Runs shell/packaging/msix/test-release-first-run.ps1 with the network and
# Windows-only cmdlets replaced, for a release with and without
# EscapeHatch.msix among its assets (#308). The script must not request the
# MSIX when it is absent, and must check it when it is present.
$ErrorActionPreference = 'Stop'
$target = (Resolve-Path (Join-Path $PSScriptRoot '../../shell/packaging/msix/test-release-first-run.ps1')).Path
$temp = Join-Path ([IO.Path]::GetTempPath()) ([guid]::NewGuid().ToString())
New-Item -ItemType Directory -Path $temp | Out-Null
$script:assets = @()
$script:requested = @()
$script:installAttempts = 0

function Invoke-RestMethod {
    param($Uri, $Headers)
    [pscustomobject]@{ tag_name = 'v0.0.0'; published_at = '2026-01-01'; assets = @($script:assets | ForEach-Object { [pscustomobject]@{ name = $_ } }) }
}
function Invoke-WebRequest {
    param($Uri, $OutFile, [switch]$UseBasicParsing)
    $name = $Uri.Substring($Uri.LastIndexOf('/') + 1)
    $script:requested += $name
    if ($name -eq 'EscapeHatch.msix' -and $script:assets -notcontains $name) { throw '404 Not Found' }
    if ($name -eq 'signing.json') { [IO.File]::WriteAllText($OutFile, '{"windows-x64":"unsigned"}') }
    elseif ($name -eq 'EscapeHatch.msix') {
        Add-Type -AssemblyName System.IO.Compression.FileSystem
        $zip = [IO.Compression.ZipFile]::Open($OutFile, 'Create')
        $zip.Dispose()
    } else { [IO.File]::WriteAllText($OutFile, 'fixture') }
}
function Set-Content { param($LiteralPath, $Stream, $Value) }
function Get-AuthenticodeSignature {
    param($LiteralPath)
    [pscustomobject]@{ Status = 'NotSigned'; SignerCertificate = $null; StatusMessage = 'not signed' }
}
function Add-AppxPackage { param($Path) $script:installAttempts++; throw 'untrusted publisher' }
function Get-AppxPackage { param($Name) @() }
function Remove-AppxPackage { param($Package) }

function Invoke-Target {
    param([string[]]$Assets)
    $script:assets = $Assets
    $script:requested = @()
    $script:installAttempts = 0
    $out = Join-Path $temp ([guid]::NewGuid().ToString())
    $null = & $target -OutputDirectory $out
    if ($LASTEXITCODE -ne 0) { throw "target exited $LASTEXITCODE for assets: $Assets" }
}

try {
    Invoke-Target -Assets @('TunaOS-Media-Writer-Windows-x64.msi', 'signing.json')
    if ($script:requested -contains 'EscapeHatch.msix') { throw 'Requested an MSIX the release does not carry' }
    if ($script:installAttempts -ne 0) { throw 'Tried to install an absent MSIX' }
    foreach ($n in 'TunaOS-Media-Writer-Windows-x64.msi', 'signing.json') {
        if ($script:requested -notcontains $n) { throw "Did not check $n" }
    }

    Invoke-Target -Assets @('TunaOS-Media-Writer-Windows-x64.msi', 'signing.json', 'EscapeHatch.msix')
    if ($script:requested -notcontains 'EscapeHatch.msix') { throw 'Skipped a present MSIX' }
    if ($script:installAttempts -ne 1) { throw 'Did not try to install a present MSIX' }
    Write-Host 'ok test-release-first-run'
} finally {
    Remove-Item -LiteralPath $temp -Recurse -Force -ErrorAction SilentlyContinue
}
