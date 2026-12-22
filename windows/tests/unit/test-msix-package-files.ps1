# Runs the two queries that compare an installed MSIX with native-package.json:
# Get-RefusedFile of shell/packaging/msix/test-msix-install.ps1 and
# msix_readiness_ps of tests/e2e/lib/msix.sh, on a synthetic package folder
# (#92). A foreign file, a changed file and a missing file must show, and the
# files that Windows adds must not.
$ErrorActionPreference = 'Stop'
if ($IsWindows -or $PSVersionTable.PSVersion.Major -lt 7) {
    Write-Host 'skip test-msix-package-files: needs bash, runs in the fast tier on Linux'
    exit 0
}
$windows = (Resolve-Path (Join-Path $PSScriptRoot '../..')).Path
$install = Join-Path $windows 'shell/packaging/msix/test-msix-install.ps1'
$ast = [Management.Automation.Language.Parser]::ParseFile($install, [ref]$null, [ref]$null)
$function = $ast.Find({ param($node) $node -is [Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq 'Get-RefusedFile' }, $true)
if (-not $function) { throw 'test-msix-install.ps1 has no Get-RefusedFile' }
. ([scriptblock]::Create($function.Extent.Text))
$query = & bash -c "source '$windows/tests/e2e/lib/msix.sh'; msix_readiness_ps" | Out-String
if ($LASTEXITCODE -ne 0) { throw 'msix_readiness_ps failed' }

$package = Join-Path ([IO.Path]::GetTempPath()) "msix-files-$([guid]::NewGuid().ToString('N'))"
function Get-AppxPackage { param([switch]$AllUsers, $Name) [pscustomobject]@{ InstallLocation = $package } }
function Set-PackageFile {
    param([string]$Relative, [string]$Text)
    $path = Join-Path $package $Relative
    [IO.Directory]::CreateDirectory((Split-Path -Parent $path)) | Out-Null
    [IO.File]::WriteAllText($path, $Text)
}
function Assert-Equal { param($Actual, $Expected, [string]$Case) if ("$Actual" -cne "$Expected") { throw "${Case}: '$Actual', not '$Expected'" } }
function Get-UnrecordedLine { @(& ([scriptblock]::Create($query))) -like 'unrecorded: *' }

try {
    $records = [ordered]@{}
    foreach ($relative in 'Wootc.Shell.exe', 'Assets/StoreLogo.png') {
        Set-PackageFile $relative $relative
        $records[$relative] = (Get-FileHash -LiteralPath (Join-Path $package $relative) -Algorithm SHA256).Hash.ToLowerInvariant()
    }
    Set-PackageFile 'native-package.json' (@{ files = $records } | ConvertTo-Json)
    foreach ($relative in 'AppxManifest.xml', 'AppxBlockMap.xml', 'AppxSignature.p7x', '[Content_Types].xml', 'AppxMetadata/CodeIntegrity.cat') { Set-PackageFile $relative 'windows' }
    Assert-Equal (@(Get-RefusedFile "$package/") -join '|') '' 'a clean package'
    $lines = @(Get-UnrecordedLine)
    Assert-Equal $lines[0] 'unrecorded: refused=0 (none)' 'a clean package in the VM query'
    if ($lines[1] -notmatch 'windows-owned=.*AppxManifest\.xml' -or $lines[1] -notmatch 'CodeIntegrity\.cat') { throw "the Windows files do not show: $($lines[1])" }

    Set-PackageFile 'Assets/foreign.dll' 'x'
    Assert-Equal (@(Get-RefusedFile "$package/") -join '|') 'Assets/foreign.dll (not recorded)' 'a foreign file'
    Assert-Equal @(Get-UnrecordedLine)[0] 'unrecorded: refused=1 (Assets/foreign.dll)' 'a foreign file in the VM query'
    Remove-Item -LiteralPath (Join-Path $package 'Assets/foreign.dll')

    Set-PackageFile 'Wootc.Shell.exe' 'changed'
    Assert-Equal (@(Get-RefusedFile "$package/") -join '|') 'Wootc.Shell.exe (other digest)' 'a changed file'
    Remove-Item -LiteralPath (Join-Path $package 'Wootc.Shell.exe')
    Assert-Equal (@(Get-RefusedFile "$package/") -join '|') '1 recorded file(s) missing' 'a missing file'

    Remove-Item -LiteralPath (Join-Path $package 'native-package.json')
    if (@(Get-UnrecordedLine)[0] -notlike 'unrecorded: unavailable (*') { throw 'an unreadable manifest is not reported' }
    Write-Host 'ok test-msix-package-files'
} finally {
    if (Test-Path -LiteralPath $package) { Remove-Item -LiteralPath $package -Recurse -Force }
}
