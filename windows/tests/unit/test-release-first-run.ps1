# Runs shell/packaging/msix/test-release-first-run.ps1 with the network and
# Windows-only cmdlets replaced, for a release with and without
# EscapeHatch.msix among its assets (#308). The script must not request the
# MSIX when it is absent, and must check it when it is present.
#
# Red-green (#308): before the fix the script downloaded EscapeHatch.msix
# unconditionally, so the absent-MSIX case reaches the stub's '404 Not Found'
# throw and this test fails against the main version of the script. With the
# fix it passes. The target runs under Set-StrictMode -Version 3, so the stubs
# return every property it reads. A non-zero exit of the target fails the test.
$ErrorActionPreference = 'Stop'
$target = (Resolve-Path (Join-Path $PSScriptRoot '../../shell/packaging/msix/test-release-first-run.ps1')).Path
$temp = Join-Path ([IO.Path]::GetTempPath()) ([guid]::NewGuid().ToString())
New-Item -ItemType Directory -Path $temp | Out-Null
$prefix = (Get-Content -Raw (Join-Path $PSScriptRoot '../../../brand/brand.json') | ConvertFrom-Json).assetPrefix
$msi = "$prefix-Windows-x64.msi"
# The target runs in its own script scope, so the stubs share state globally.
$global:EhTest = @{ assets = @(); requested = @(); installAttempts = 0 }

function Invoke-RestMethod {
    param($Uri, $Headers)
    [pscustomobject]@{ tag_name = 'v0.0.0'; published_at = '2026-01-01'; assets = @($global:EhTest.assets | ForEach-Object { [pscustomobject]@{ name = $_ } }) }
}
function Invoke-WebRequest {
    param($Uri, $OutFile, [switch]$UseBasicParsing)
    $name = $Uri.Substring($Uri.LastIndexOf('/') + 1)
    $global:EhTest.requested += $name
    if ($name -eq 'EscapeHatch.msix' -and $global:EhTest.assets -notcontains $name) { throw '404 Not Found' }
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
function Add-AppxPackage {
    param($Path)
    $global:EhTest.installAttempts++
    $ex = New-Object System.InvalidOperationException 'untrusted publisher'
    $ex.HResult = [int]0x800B010A
    throw $ex
}
function Get-AppxPackage { param($Name) @() }
function Remove-AppxPackage { param($Package) }

function Invoke-Target {
    param([string[]]$Assets)
    $global:EhTest.assets = $Assets
    $global:EhTest.requested = @()
    $global:EhTest.installAttempts = 0
    $out = Join-Path $temp ([guid]::NewGuid().ToString())
    $global:LASTEXITCODE = -1
    $null = & $target -OutputDirectory $out
    if (-not $?) { throw "target failed for assets: $Assets" }
    if ($LASTEXITCODE -ne 0) { throw "target exited $LASTEXITCODE for assets: $Assets" }
}

try {
    Invoke-Target -Assets @($msi, 'signing.json')
    if ($global:EhTest.requested -contains 'EscapeHatch.msix') { throw 'Requested an MSIX the release does not carry' }
    if ($global:EhTest.installAttempts -ne 0) { throw 'Tried to install an absent MSIX' }
    foreach ($n in $msi, 'signing.json') {
        if ($global:EhTest.requested -notcontains $n) { throw "Did not check $n" }
    }

    Invoke-Target -Assets @($msi, 'signing.json', 'EscapeHatch.msix')
    if ($global:EhTest.requested -notcontains 'EscapeHatch.msix') { throw 'Skipped a present MSIX' }
    if ($global:EhTest.installAttempts -ne 1) { throw 'Did not try to install a present MSIX' }
    Write-Host 'ok test-release-first-run'
} finally {
    Remove-Variable -Name EhTest -Scope Global -ErrorAction SilentlyContinue
    Remove-Item -LiteralPath $temp -Recurse -Force -ErrorAction SilentlyContinue
}
