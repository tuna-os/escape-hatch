# Runs shell/packaging/msix/build-msix.ps1 with makeappx.exe and signtool.exe
# replaced by stand-ins, and reads the layout it would pack. The app
# refuses a package that holds a file native-package.json does not record
# (ProtectedPackage.cs, native_package_windows.go), so the staged manifest must
# record every tile asset, and the build must stop on any other foreign file.
#
# Red-green (#92): before the fix the staged manifest held no tile asset, so
# the first case fails against the main version of build-msix.ps1.
$ErrorActionPreference = 'Stop'
if ($IsWindows -or $PSVersionTable.PSVersion.Major -lt 7) {
    # The makeappx stand-in is a shell script.
    Write-Host 'skip test-msix-stage-manifest: runs in the fast tier on Linux'
    exit 0
}
$windows = (Resolve-Path (Join-Path $PSScriptRoot '../..')).Path
$target = Join-Path $windows 'shell/packaging/msix/build-msix.ps1'
$assets = Join-Path $windows 'shell/Wootc.Shell/Assets'
$temp = Join-Path ([IO.Path]::GetTempPath()) "msix-stage-$([guid]::NewGuid().ToString('N'))"
$oldKits = ${env:ProgramFiles(x86)}
$oldTarget = $env:EH_LAYOUT_COPY

function Get-Digest { param([string]$Path) (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant() }
function New-Bundle {
    param([string]$Name)
    $bundle = Join-Path $temp $Name
    $files = @{
        'Wootc.Shell.exe' = 'shell'; 'wootc-engine.exe' = 'engine'; 'tunaos-media-helper.exe' = 'helper'
        'tunaos-media-engine.exe' = 'media'; 'tunaos-media-write-medium.exe' = 'fetcher'
        'Branding/brand.json' = '{}'; 'Assets/MokGuide/extra.png' = 'published picture'
        # The tile copy overwrites this one.
        'Assets/StoreLogo.png' = 'old tile'
    }
    $records = [ordered]@{}
    foreach ($relative in $files.Keys) {
        $path = Join-Path $bundle $relative
        [IO.Directory]::CreateDirectory((Split-Path -Parent $path)) | Out-Null
        [IO.File]::WriteAllText($path, $files[$relative])
        $records[$relative] = Get-Digest $path
    }
    @{ schemaVersion = 1; protocolVersion = 1; buildId = ('1' * 40); brandId = 'tunaos'; files = $records } |
        ConvertTo-Json -Depth 4 -Compress | Set-Content -LiteralPath (Join-Path $bundle 'native-package.json') -NoNewline
    $bundle
}
function Invoke-Build {
    param([string]$Bundle)
    $env:EH_LAYOUT_COPY = "$Bundle-layout"
    & $target -BrandId tunaos -PackageDirectory $Bundle -OutputDirectory "$Bundle-out" -Version 1.2.3 -FileName EscapeHatch.msix -Unsigned | Out-Null
    $env:EH_LAYOUT_COPY
}
function Assert-Refused {
    param([string]$Bundle, [string]$Case)
    $refused = $false
    try { Invoke-Build $Bundle | Out-Null } catch { $refused = $true }
    if (-not $refused) { throw "$Case was packed" }
    if (Test-Path -LiteralPath "$Bundle-layout") { throw "$Case reached makeappx" }
}

try {
    $tools = Join-Path $temp 'kits/Windows Kits/10/bin/10.0.1.0/x64'
    [IO.Directory]::CreateDirectory($tools) | Out-Null
    # makeappx pack /d LAYOUT /p PACKAGE /o
    [IO.File]::WriteAllText((Join-Path $tools 'makeappx.exe'), "#!/bin/sh`ncp -r `"`$3`" `"`$EH_LAYOUT_COPY`" && : > `"`$5`"`n")
    [IO.File]::WriteAllText((Join-Path $tools 'signtool.exe'), "#!/bin/sh`nexit 1`n")
    chmod +x (Join-Path $tools 'makeappx.exe') (Join-Path $tools 'signtool.exe')
    ${env:ProgramFiles(x86)} = Join-Path $temp 'kits'

    $bundle = New-Bundle 'good'
    $source = Join-Path $bundle 'native-package.json'
    $before = Get-Digest $source
    $layout = Invoke-Build $bundle
    if ((Get-Digest $source) -cne $before) { throw 'the source manifest changed' }
    if ([IO.File]::ReadAllText((Join-Path $bundle 'Assets/StoreLogo.png')) -cne 'old tile') { throw 'the source bundle changed' }
    $manifest = Get-Content -LiteralPath (Join-Path $layout 'native-package.json') -Raw | ConvertFrom-Json -AsHashtable
    if ($manifest.buildId -cne ('1' * 40) -or $manifest.brandId -cne 'tunaos' -or $manifest.schemaVersion -ne 1 -or $manifest.protocolVersion -ne 1 -or $manifest.Count -ne 5) { throw 'the package identity changed' }
    $present = @(Get-ChildItem -LiteralPath $layout -Recurse -File -Force | ForEach-Object { [IO.Path]::GetRelativePath($layout, $_.FullName) })
    foreach ($relative in $present) {
        if ($relative -cin 'native-package.json', 'AppxManifest.xml') { continue }
        if (-not $manifest.files.ContainsKey($relative)) { throw "$relative is not recorded" }
        if ($manifest.files[$relative] -cne (Get-Digest (Join-Path $layout $relative))) { throw "$relative has another digest" }
    }
    if ($manifest.files.ContainsKey('AppxManifest.xml')) { throw 'AppxManifest.xml is recorded' }
    if ($manifest.files.Count -ne $present.Count - 2) { throw 'a recorded file is not staged' }
    foreach ($tile in Get-ChildItem -LiteralPath $assets -Recurse -File) {
        $relative = 'Assets/' + [IO.Path]::GetRelativePath($assets, $tile.FullName)
        if ($manifest.files[$relative] -cne (Get-Digest $tile.FullName)) { throw "$relative is not recorded from the source tree" }
    }

    $foreign = New-Bundle 'foreign'
    [IO.File]::WriteAllText((Join-Path $foreign 'foreign.dll'), 'x')
    Assert-Refused $foreign 'an unrecorded file'
    $picture = New-Bundle 'picture'
    [IO.File]::WriteAllText((Join-Path $picture 'Assets/foreign.png'), 'x')
    Assert-Refused $picture 'an unrecorded asset that no tile supplies'
    $changed = New-Bundle 'changed'
    [IO.File]::WriteAllText((Join-Path $changed 'wootc-engine.exe'), 'other engine')
    Assert-Refused $changed 'a file with another digest'
    $missing = New-Bundle 'missing'
    Remove-Item -LiteralPath (Join-Path $missing 'Branding/brand.json')
    Assert-Refused $missing 'a package without a recorded file'
    Write-Host 'ok test-msix-stage-manifest'
} finally {
    ${env:ProgramFiles(x86)} = $oldKits
    $env:EH_LAYOUT_COPY = $oldTarget
    if (Test-Path -LiteralPath $temp) { Remove-Item -LiteralPath $temp -Recurse -Force }
}
