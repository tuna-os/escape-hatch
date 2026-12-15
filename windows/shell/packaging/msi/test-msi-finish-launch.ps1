# Installs a package from build-msi.ps1 through its screens, as a person
# does: Next, Install, then Finish with "Launch <product>" left ticked. It
# checks that the app opens from the finish page and not before, then
# closes the app and removes the package silently. test-msi.ps1 checks the
# silent install, which must start nothing.
#
# Windows PowerShell 5.1 on purpose: UI Automation is native there. Run it
# as an administrator on a disposable host with no UAC prompt (a hosted
# runner): a UAC prompt on the secure desktop stops it until the timeout.
param(
    [Parameter(Mandatory=$true)][ValidateSet('wootc','tunaos','aurora','bazzite','bluefin')][string]$BrandId,
    [Parameter(Mandatory=$true)][string]$Msi,
    [Parameter(Mandatory=$true)][string]$LogDirectory,
    [int]$StaySeconds=5
)
$ErrorActionPreference='Stop'
Set-StrictMode -Version 3
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
$msiPath=[IO.Path]::GetFullPath($Msi)
$logs=[IO.Path]::GetFullPath($LogDirectory)
[IO.Directory]::CreateDirectory($logs) | Out-Null
$windows=[IO.Path]::GetFullPath((Join-Path $PSScriptRoot '../../..'))
$brand=Get-Content -LiteralPath (Join-Path $windows "app/branding/$BrandId/brand.json") -Raw | ConvertFrom-Json
$launchText="Launch $($brand.productName)"
$programFiles=if ($env:ProgramW6432) { $env:ProgramW6432 } else { $env:ProgramFiles }
$installRoot=Join-Path $programFiles "wootc Native\$BrandId"
if (Test-Path -LiteralPath (Join-Path $installRoot 'bundle')) { throw "$installRoot\bundle exists before the test; remove it first" }

$UIA=[Windows.Automation.AutomationElement]
$Tree=[Windows.Automation.TreeScope]
function Get-ShellProcesses {
    @(Get-Process -Name 'Wootc.Shell' -ErrorAction SilentlyContinue | Where-Object {
        try { $_.Path -and $_.Path.StartsWith($installRoot,[StringComparison]::OrdinalIgnoreCase) } catch { $false }
    })
}
# The control of the setup process whose name (without its & key) is $Name.
function Find-Control {
    param([int]$ProcessId,[Windows.Automation.ControlType]$Type,[string]$Name)
    $byProcess=New-Object Windows.Automation.PropertyCondition($UIA::ProcessIdProperty,$ProcessId)
    $byType=New-Object Windows.Automation.PropertyCondition($UIA::ControlTypeProperty,$Type)
    foreach ($window in $UIA::RootElement.FindAll($Tree::Children,$byProcess)) {
        foreach ($control in $window.FindAll($Tree::Descendants,$byType)) {
            if (($control.Current.Name -replace '&','').Trim() -ceq $Name -and $control.Current.IsEnabled -and -not $control.Current.IsOffscreen) { return $control }
        }
    }
    $null
}
function Wait-Control {
    param([int]$ProcessId,[Windows.Automation.ControlType]$Type,[string]$Name,[int]$Seconds)
    $deadline=(Get-Date).AddSeconds($Seconds)
    while ((Get-Date) -lt $deadline) {
        $control=Find-Control $ProcessId $Type $Name
        if ($control) { return $control }
        if ((Get-Process -Id $ProcessId -ErrorAction SilentlyContinue) -eq $null) { throw "the setup exited before it showed '$Name'" }
        Start-Sleep -Milliseconds 500
    }
    throw "the setup showed no enabled '$Name' in $Seconds seconds"
}
function Invoke-Button {
    param([int]$ProcessId,[string]$Name,[int]$Seconds)
    $button=Wait-Control $ProcessId ([Windows.Automation.ControlType]::Button) $Name $Seconds
    $button.GetCurrentPattern([Windows.Automation.InvokePattern]::Pattern).Invoke()
    Write-Host "Clicked '$Name'"
}

$log=Join-Path $logs 'msi-finish-launch.log'
$setup=Start-Process -FilePath 'msiexec.exe' -ArgumentList @('/i',"`"$msiPath`"",'/norestart','/l*v',"`"$log`"") -PassThru
$launched=$null
try {
    Invoke-Button $setup.Id 'Next' 120
    Invoke-Button $setup.Id 'Install' 60
    $box=Wait-Control $setup.Id ([Windows.Automation.ControlType]::CheckBox) $launchText 900
    $state=$box.GetCurrentPattern([Windows.Automation.TogglePattern]::Pattern).Current.ToggleState
    if ($state -ne [Windows.Automation.ToggleState]::On) { throw "the finish page shows '$launchText', but it is $state, not ticked" }
    Write-Host "The finish page shows '$launchText', ticked"
    $early=Get-ShellProcesses
    if ($early.Count -ne 0) { throw "the app runs before Finish: process $($early[0].Id)" }
    Invoke-Button $setup.Id 'Finish' 30

    $deadline=(Get-Date).AddSeconds(60)
    while (-not $launched -and (Get-Date) -lt $deadline) {
        $launched=Get-ShellProcesses | Select-Object -First 1
        if (-not $launched) { Start-Sleep -Milliseconds 500 }
    }
    if (-not $launched) { throw 'the app did not start in 60 seconds after Finish' }
    $deadline=(Get-Date).AddSeconds(60)
    while ($launched.MainWindowHandle -eq [IntPtr]::Zero -and (Get-Date) -lt $deadline) {
        if ($launched.HasExited) { throw "the app exited with code $($launched.ExitCode) before it opened a window" }
        Start-Sleep -Milliseconds 500
        $launched.Refresh()
    }
    if ($launched.MainWindowHandle -eq [IntPtr]::Zero) { throw 'the app opened no window in 60 seconds' }
    Start-Sleep -Seconds $StaySeconds
    if ($launched.HasExited) { throw "the app exited with code $($launched.ExitCode) within $StaySeconds seconds" }
    $engines=@(Get-Process -Name 'wootc-engine' -ErrorAction SilentlyContinue)
    if ($engines.Count -ne 0) { throw 'the finish page started the engine, not only the app' }
    if (-not $setup.WaitForExit(60000)) { throw 'the setup did not close after Finish' }
    if ($setup.ExitCode -ne 0) { throw "the setup exited with $($setup.ExitCode); read $log" }
    Write-Host "The app started from the finish page: process $($launched.Id), $($launched.Path), window open, up after $StaySeconds seconds"
} finally {
    foreach ($p in (Get-ShellProcesses)) { Stop-Process -Id $p.Id -Force -ErrorAction SilentlyContinue }
    if (-not $setup.HasExited) { Stop-Process -Id $setup.Id -Force -ErrorAction SilentlyContinue }
    Start-Sleep -Seconds 2
    $remove=Start-Process -FilePath 'msiexec.exe' -ArgumentList @('/x',"`"$msiPath`"",'/qn','/norestart','/l*v',"`"$(Join-Path $logs 'msi-finish-launch-uninstall.log')`"") -Wait -PassThru
    Write-Host "Silent removal exited with $($remove.ExitCode)"
}
if ($remove.ExitCode -ne 0) { throw "msiexec /x exited with $($remove.ExitCode)" }
Write-Output "PASS $BrandId MSI finish page: '$launchText' ticked by default, and Finish opened the app"
