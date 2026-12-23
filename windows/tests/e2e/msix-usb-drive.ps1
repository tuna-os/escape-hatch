# Drives the "Write a USB installer" mode of the installed app through UI
# Automation, as the signed-in user (item 6 of the MSIX checklist,
# lib/msix.sh). It opens the app with its own link, so the image is chosen the
# way a person's click on a web page chooses it, then selects the USB disk,
# confirms the erase and waits for the result screen. The runner sets $System
# (a system id of the Bootables catalog) and $DiskNumber (the Windows number
# of the virtual USB disk) before this text. The verdict is not made here.
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
$automation = [Windows.Automation.AutomationElement]
$scope = [Windows.Automation.TreeScope]

function Find-Control([string]$Id) {
    $shell = @(Get-Process -Name Wootc.Shell -ErrorAction SilentlyContinue)
    if ($shell.Count -ne 1) { return $null }
    $ofShell = New-Object Windows.Automation.PropertyCondition($automation::ProcessIdProperty, $shell[0].Id)
    $byId = New-Object Windows.Automation.PropertyCondition($automation::AutomationIdProperty, $Id)
    foreach ($window in $automation::RootElement.FindAll($scope::Children, $ofShell)) {
        $control = $window.FindFirst($scope::Descendants, $byId)
        if ($control) { return $control }
    }
    return $null
}
# Waits until the control exists and $Test holds for it.
function Wait-Control([string]$Id, [int]$Seconds, [scriptblock]$Test) {
    $deadline = (Get-Date).AddSeconds($Seconds)
    while ((Get-Date) -lt $deadline) {
        try {
            $control = Find-Control $Id
            if ($control -and (& $Test $control)) { return $control }
        } catch {
            # The page changed under the read; read it again.
            Write-Verbose $_.Exception.Message
        }
        Start-Sleep -Seconds 1
    }
    $says = @('WriterLinkMessage', 'WriterLoadingText', 'WriterSource', 'WriterDriveStatus', 'WriterProgressTitle') | ForEach-Object {
        $shown = Find-Control $_
        if ($shown) { $_ + "='" + $shown.Current.Name + "'" }
    }
    throw ($Id + ' was not ready in ' + $Seconds + ' s; the app shows ' + ($says -join ', '))
}
function Invoke-Control([string]$Id, [int]$Seconds) {
    $button = Wait-Control $Id $Seconds { param($c) $c.Current.IsEnabled }
    $button.GetCurrentPattern([Windows.Automation.InvokePattern]::Pattern).Invoke()
    Write-Output ('usb-ui: pressed ' + $Id)
}

Start-Process ('tunaos-media-writer://build?system=' + $System)
# The help text of the source line names the installer file and where it comes
# from. Only a selected system has that form.
$source = Wait-Control 'WriterSource' 300 { param($c) $c.Current.HelpText -match '\.(iso|img)\s\(' }
Write-Output ('usb-ui: image ' + $source.Current.HelpText)

Invoke-Control 'WriterRefreshDrives' 120
# The button is disabled while the app reads the drives. A read that ends
# later would replace the list under the selection.
Start-Sleep -Seconds 3
$null = Wait-Control 'WriterRefreshDrives' 120 { param($c) $c.Current.IsEnabled }
$isItem = New-Object Windows.Automation.PropertyCondition($automation::ControlTypeProperty, [Windows.Automation.ControlType]::ListItem)
$items = @()
$deadline = (Get-Date).AddSeconds(120)
# The drives are a list on the page, not a drop-down: its items are there
# without opening anything.
while ($items.Count -eq 0 -and (Get-Date) -lt $deadline) {
    $choice = Find-Control 'WriterDriveChoice'
    if ($choice) { $items = @($choice.FindAll($scope::Descendants, $isItem)) }
    if ($items.Count -eq 0) { Start-Sleep -Seconds 2 }
}
foreach ($item in $items) { Write-Output ('usb-ui: offers ' + $item.Current.Name) }
# The app must offer the virtual USB disk and nothing else of this computer.
if ($items.Count -ne 1) { throw ('the app offers ' + $items.Count + ' drives, not 1') }
if ($items[0].Current.Name -notmatch ('PHYSICALDRIVE' + $DiskNumber + '(\D|$)')) { throw 'the offered drive is not the virtual USB disk' }
$items[0].GetCurrentPattern([Windows.Automation.SelectionItemPattern]::Pattern).Select()

Invoke-Control 'WriterContinue' 60
Invoke-Control 'WriterErase' 60
# One line for each text, as lib/msix.sh copies whole lines. The console writer
# does not wrap a long line, which the output of Windows PowerShell can do.
function Write-Text([string]$Label, [string]$Text) {
    [Console]::Out.WriteLine('usb-ui: ' + $Label + ' ' + ($Text -replace '\s+', ' ').Trim())
}
$result = Wait-Control 'WriterResultTitle' 2400 { param($c) $c.Current.Name }
Write-Text 'result' $result.Current.Name
$body = Find-Control 'WriterResultBody'
if ($body) { Write-Text 'detail' $body.Current.Name }
