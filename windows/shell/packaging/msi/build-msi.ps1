#Requires -Version 7.2
# Builds the Windows Installer package (Package.wxs) for one brand from a
# published bundle whose native-package.json is already written: the same
# bundle that setup.iss packages. Writes OutputDirectory/FileName and prints
# its full path. docs/msi.md describes the package.
param(
    [Parameter(Mandatory=$true)][ValidateSet('wootc','tunaos','aurora','bazzite','bluefin')][string]$BrandId,
    [Parameter(Mandatory=$true)][string]$PackageDirectory,
    [Parameter(Mandatory=$true)][string]$OutputDirectory,
    # Windows Installer reads only major.minor.build (255.255.65535).
    [Parameter(Mandatory=$true)][ValidatePattern('^\d{1,3}\.\d{1,3}\.\d{1,5}$')][string]$Version,
    [Parameter(Mandatory=$true)][ValidatePattern('^[A-Za-z0-9][A-Za-z0-9._-]*\.msi$')][string]$FileName
)
$ErrorActionPreference='Stop'
$parts=$Version.Split('.') | ForEach-Object { [int]$_ }
if ($parts[0] -gt 255 -or $parts[1] -gt 255 -or $parts[2] -gt 65535) { throw "Version $Version is outside the Windows Installer range" }
$package=[IO.Path]::GetFullPath($PackageDirectory)
$output=[IO.Path]::GetFullPath($OutputDirectory)
foreach ($required in @('native-package.json','Wootc.Shell.exe','wootc-engine.exe','tunaos-media-helper.exe','tunaos-media-engine.exe','tunaos-media-write-medium.exe')) {
    if (-not (Test-Path -LiteralPath (Join-Path $package $required) -PathType Leaf)) { throw "The package lacks $required" }
}
$windows=[IO.Path]::GetFullPath((Join-Path $PSScriptRoot '../../..'))
$brand=Get-Content -LiteralPath (Join-Path $windows "app/branding/$BrandId/brand.json") -Raw | ConvertFrom-Json
$identityJson=& python (Join-Path $windows 'packaging/brand.py') identity --brand $BrandId
if ($LASTEXITCODE -ne 0) { throw 'Brand publisher policy refused this package' }
$identity=$identityJson | ConvertFrom-Json
if ([string]::IsNullOrWhiteSpace($identity.publisher)) { throw 'Brand publisher policy returned no publisher' }
$ids=(Get-Content -LiteralPath (Join-Path $PSScriptRoot 'msi-ids.json') -Raw | ConvertFrom-Json).brands.$BrandId
if (-not $ids -or -not $ids.upgradeCode -or -not $ids.linkSchemeComponent -or -not $ids.startMenuComponent) { throw "msi-ids.json has no ids for $BrandId" }

$policy=Join-Path ([IO.Path]::GetTempPath()) "wootc-msi-policy-$([guid]::NewGuid().ToString('N'))"
try {
    # Tool output goes to the host: the only output of this script is the MSI path.
    & python (Join-Path $windows 'packaging/admx.py') --brand $BrandId --out $policy | Out-Host
    if ($LASTEXITCODE -ne 0) { throw 'The Group Policy template generator refused this brand' }
    if (@(Get-ChildItem -LiteralPath $policy -Filter '*.admx' -File).Count -ne 1) { throw 'The generator wrote no single ADMX file' }
    if (@(Get-ChildItem -LiteralPath (Join-Path $policy 'en-US') -Filter '*.adml' -File).Count -ne 1) { throw 'The generator wrote no single en-US ADML file' }
    [IO.Directory]::CreateDirectory($output) | Out-Null
    & dotnet build (Join-Path $PSScriptRoot 'Wootc.Msi.wixproj') --configuration Release --output $output `
        "-p:OutputName=$([IO.Path]::GetFileNameWithoutExtension($FileName))" `
        "-p:BundleDir=$package" "-p:PolicyDir=$policy" "-p:BrandId=$BrandId" `
        "-p:ProductName=$($brand.productName)" "-p:Publisher=$($identity.publisher)" "-p:ProductVersion=$Version" `
        "-p:UpgradeCode=$($ids.upgradeCode)" "-p:LinkSchemeComponent=$($ids.linkSchemeComponent)" "-p:StartMenuComponent=$($ids.startMenuComponent)" | Out-Host
    if ($LASTEXITCODE -ne 0) { throw 'The MSI build refused' }
} finally {
    if ([IO.Directory]::Exists($policy)) { [IO.Directory]::Delete($policy,$true) }
}
$msi=Join-Path $output $FileName
if (-not (Test-Path -LiteralPath $msi -PathType Leaf)) { throw "The MSI build wrote no $FileName" }
$msi
