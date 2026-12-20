# Downloads the Windows files that README.md links to, from the latest
# GitHub Release, and records what a person meets on the first run:
# the Authenticode state of the MSI and the MSIX, and whether Windows
# installs the published MSIX with no certificate trusted first.
#
# The signature state is a record, not a pass condition: it changes when
# the owner signs the packages. The checks fail only on a contradiction:
# signing.json says a state that the MSI does not have, or Windows
# installs a package that has no trusted signature.
#
# Windows PowerShell 5.1 on purpose: the Appx module is native there.
# Run it on a disposable machine. If the MSIX installs, it removes it.
param(
    [string]$Repository='tuna-os/escape-hatch',
    [string]$OutputDirectory=(Join-Path $env:TEMP 'escape-hatch-release')
)
$ErrorActionPreference='Stop'
$ProgressPreference='SilentlyContinue'
Set-StrictMode -Version 3
[Net.ServicePointManager]::SecurityProtocol=[Net.SecurityProtocolType]::Tls12

$msiName='TunaOS-Media-Writer-Windows-x64.msi'
$msixName='EscapeHatch.msix'
$expectedName='EscapeHatch.EscapeHatch'
$base="https://github.com/$Repository/releases/latest/download"

$script:failed=$false
function Write-Check {
    param([bool]$Ok,[string]$Name,[string]$Detail)
    if ($Ok) { Write-Host "PASS: $Name ($Detail)" } else { Write-Host "FAIL: $Name ($Detail)"; $script:failed=$true }
}

New-Item -ItemType Directory -Force -Path $OutputDirectory | Out-Null

# The release tag, so that the record names the files it checked.
$headers=@{ 'User-Agent'='escape-hatch-ci'; 'Accept'='application/vnd.github+json' }
if ($env:GH_TOKEN) { $headers['Authorization']="Bearer $env:GH_TOKEN" }
$release=Invoke-RestMethod -Uri "https://api.github.com/repos/$Repository/releases/latest" -Headers $headers
Write-Host "Latest release: $($release.tag_name), published $($release.published_at)"

# The same links as the README Download table. A browser adds the mark
# of the web (zone 3, Internet) to a download; this adds the same mark.
$files=@{}
# The MSIX is a Store-submission artifact and is not attached to releases
# (#308). It is checked only when a release still carries it.
$hasMsix=@($release.assets | Where-Object { $_.name -eq $msixName }).Count -ge 1
$names=@($msiName,'signing.json')
if ($hasMsix) { $names+=$msixName } else { Write-Host "RECORD: $msixName is not a release asset (it is the workflow artifact TunaOS-Media-Writer-Windows-x64-msix)" }
foreach ($name in $names) {
    $path=Join-Path $OutputDirectory $name
    Invoke-WebRequest -UseBasicParsing -Uri "$base/$name" -OutFile $path
    Set-Content -LiteralPath $path -Stream 'Zone.Identifier' -Value "[ZoneTransfer]`r`nZoneId=3`r`nHostUrl=$base/$name"
    $hash=(Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash.ToLowerInvariant()
    Write-Host "Downloaded $name, $((Get-Item -LiteralPath $path).Length) bytes, sha256 $hash"
    $files[$name]=$path
}

function Get-SignatureText {
    param([string]$Path)
    $sig=Get-AuthenticodeSignature -LiteralPath $Path
    $signer=if ($sig.SignerCertificate) { $sig.SignerCertificate.Subject } else { 'no signer' }
    [pscustomobject]@{ Status="$($sig.Status)"; Text="$($sig.Status), $signer, $($sig.StatusMessage)" }
}

$msiSig=Get-SignatureText $files[$msiName]
Write-Host "RECORD: Authenticode of ${msiName}: $($msiSig.Text)"
if ($hasMsix) {
$msixSig=Get-SignatureText $files[$msixName]
Write-Host "RECORD: Authenticode of ${msixName}: $($msixSig.Text)"

Add-Type -AssemblyName System.IO.Compression.FileSystem
$zip=[IO.Compression.ZipFile]::OpenRead($files[$msixName])
try { $p7x=@($zip.Entries | Where-Object { $_.FullName -eq 'AppxSignature.p7x' }).Count -eq 1 } finally { $zip.Dispose() }
Write-Host "RECORD: $msixName holds AppxSignature.p7x: $p7x"
}

# release.yml writes signing.json from the state the build job read
# from the MSI. A wrong claim misleads every person who reads it.
$claim=(Get-Content -LiteralPath $files['signing.json'] -Raw | ConvertFrom-Json).'windows-x64'
$actual=if ($msiSig.Status -eq 'Valid') { 'authenticode' } else { 'unsigned' }
Write-Check ($claim -eq $actual) 'signing.json gives the real signature state of the MSI' "signing.json says '$claim', the MSI is '$actual'"

if ($hasMsix) {
    # A person opens the MSIX with App Installer. Add-AppxPackage applies the
    # same signature rule. Nothing is trusted first: a person has no
    # certificate to trust.
    $installed=$false
    $refusal=$null
    try {
        Add-AppxPackage -Path $files[$msixName]
        $installed=@(Get-AppxPackage -Name $expectedName).Count -ge 1
    } catch {
        $refusal="HRESULT 0x{0:X8}: {1}" -f $_.Exception.HResult, $_.Exception.Message.Trim()
    }
    if ($refusal) { Write-Host "RECORD: Windows refused to install ${msixName}: $refusal" }
    if ($installed) { Write-Host "RECORD: Windows installed $msixName" }
    if ($msixSig.Status -eq 'Valid') {
        Write-Check $installed 'Windows installs the signed MSIX' $(if ($installed) { 'installed' } else { $refusal })
    } else {
        Write-Check (-not $installed) 'Windows refuses an MSIX with no trusted signature' $(if ($installed) { 'it installed' } else { 'refused' })
    }
    foreach ($pkg in @(Get-AppxPackage -Name $expectedName)) { Remove-AppxPackage -Package $pkg.PackageFullName }
}

Write-Host "NOT RUN: the SmartScreen screen 'Windows protected your PC' for the MSI (it shows on the desktop of a person, not on a runner)"
Write-Host 'NOT RUN: Smart App Control on a new Windows 11 PC (a hosted runner has it off)'

if ($script:failed) { Write-Host 'Result: FAIL'; exit 1 }
Write-Host 'Result: PASS; the RECORD lines give the first-run state of the latest release.'
exit 0
