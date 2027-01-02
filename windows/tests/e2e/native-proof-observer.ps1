param(
    [Parameter(Mandatory=$true)][ValidateSet('install','return','continue')][string]$Mode,
    [Parameter(Mandatory=$true)][string]$Directory
)
# Run in the logged-on fixture session, never in QGA's noninteractive desktop.
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes,System.Drawing,System.Windows.Forms
Add-Type @'
using System;
using System.Runtime.InteropServices;
using System.Text;
public static class NativeProofDesktop {
    [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
    [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr window, out uint process);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] public static extern int GetClassName(IntPtr window, StringBuilder text, int size);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] public static extern int GetWindowText(IntPtr window, StringBuilder text, int size);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] public static extern IntPtr FindWindowEx(IntPtr parent, IntPtr after, IntPtr className, IntPtr title);
    [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr window);
    [DllImport("dwmapi.dll")] public static extern int DwmGetWindowAttribute(IntPtr window, int attribute, out int value, int size);
    [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr window);
    [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr window, int command);
    [DllImport("user32.dll")] public static extern bool ShowWindowAsync(IntPtr window, int command);
    [DllImport("user32.dll")] public static extern bool BringWindowToTop(IntPtr window);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] public static extern bool PostMessage(IntPtr window, uint message, IntPtr wParam, IntPtr lParam);
    [DllImport("user32.dll")] public static extern void keybd_event(byte key, byte scan, uint flags, UIntPtr extra);
}
'@
$config = Get-Content -LiteralPath (Join-Path $Directory 'context.json') -Raw | ConvertFrom-Json
$utf8 = New-Object Text.UTF8Encoding($false)
function Write-Json($Name, $Value) {
    [IO.File]::WriteAllText((Join-Path $Directory $Name), ($Value | ConvertTo-Json -Depth 16), $utf8)
}
# Where to scroll on the nth try. One fixed percent never shows a control that
# is on screen at neither end of the page, so sweep the page in steps of 10.
# Start at the end where the control is expected.
function Get-ScrollPercent($Journey, $Try) {
    $step = ($Try % 11) * 10
    if ($Journey -in 'windows-return','first-boot-continue') { return [double]$step }
    return [double](100 - $step)
}
# Names the window that is in front instead of the app. A process ID alone says
# nothing after the run, when the VM is gone. One line, bounded: the harness
# prints at most 300 characters of the state.
function Get-ForegroundText($ForegroundProcess, $Class, $Title) {
    $name = (Get-Process -Id $ForegroundProcess -ErrorAction SilentlyContinue).ProcessName
    $parts = foreach ($part in $name, $Class, $Title) {
        $line = "$part" -replace '[\x00-\x1f]+', ' '
        $line.Substring(0, [Math]::Min(35, $line.Length))
    }
    return "foreground pid $ForegroundProcess '$($parts[0])', class '$($parts[1])', title '$($parts[2])'"
}
# What the engine connection is doing, in one line. The shell writes the HelpText
# of ConnectionStatus as 'Stage:<stage>; <failure>; Engine:<process>; ...'
# (NativeDiagnosticState.cs). Keep these three parts in at most 110 characters.
# Only the failure is cut, so the engine process stays readable.
function Get-ConnectionText($Controls) {
    $connection = @($Controls | Where-Object { $_.automationId -eq 'ConnectionStatus' })
    if (-not $connection.Count) { return 'ConnectionStatus missing' }
    $name = "$($connection[0].name)" -replace '[\x00-\x1f]+', ' '
    $name = $name.Substring(0, [Math]::Min(50, $name.Length))
    $doing = 'stage unknown'
    $help = "$($connection[0].helpText)" -replace '[\x00-\x1f]+', ' '
    if ($help -match '^(Stage:[^;]{1,40})[^;]*; (.*?); (Engine:[^;]{1,30})') {
        $stage, $failure, $engine = $Matches[1], $Matches[2], $Matches[3]
        $room = 110 - "$stage; ; $engine".Length
        $doing = "$stage; $($failure.Substring(0, [Math]::Min($room, $failure.Length))); $engine"
    }
    return "ConnectionStatus '$name', $doing"
}
# Why a required control cannot be used, in one line. On the return screen it
# also says what the installation details show, which tells three cases apart:
# the read never opened, it found no verified first boot, or only a part of the
# facts is there. The app's own words come last, because only they are cut: with
# the journey name the state stays under the 300 characters the harness prints.
# Before the connection is ready those details say nothing. The shell disables
# ConnectEngine while it connects, so for that control name the connection.
function Get-MissingControlText($Mode, $Journey, $Id, $Controls) {
    $found = @($Controls | Where-Object { $_.automationId -eq $Id })
    $text = "$Id controls: $($found.Count), enabled: $($found | ForEach-Object { $_.enabled })"
    if ($Id -eq 'ConnectEngine') {
        $text += "; $(Get-ConnectionText $Controls)"
    } elseif ($Mode -eq 'return') {
        foreach ($shown in 'ManageCardTitle','ManageInstalledTitle','ManageBootEvidence') {
            $answer = if (@($Controls | Where-Object { $_.automationId -eq $shown }).Count) { 'yes' } else { 'no' }
            $text += "; $shown $answer"
        }
        $read = @($Controls | Where-Object { $_.automationId -eq 'ReadInstallation' })
        $answer = if (-not $read.Count) { 'missing' } elseif ($read[0].enabled) { 'enabled' } else { 'disabled' }
        $text += "; ReadInstallation $answer"
    }
    # What the app says itself: a refused or failed read stays on screen.
    $says = @($Controls | Where-Object { $_.automationId -in 'StartupRoute','MaintenanceStatus' -and $_.name } | ForEach-Object { "$($_.automationId) '$($_.name)'" }) -join ', '
    $text = "$text; app says: $says" -replace '[\x00-\x1f]+', ' '
    return $text.Substring(0, [Math]::Min(290 - "$Journey".Length, $text.Length))
}
# An ApplicationFrameWindow is only the frame of another app's window, so its
# own process and empty title do not name it (#1234). Name what it hosts: the
# CoreWindow child, or else the first child of another process. This only
# reads. No step acts on the hosted window. The process comes first, because
# the caller cuts the end to keep the state short.
function Get-HostedText($Frame, $FrameProcess) {
    $child = [IntPtr]::Zero
    $found = $null
    for ($i = 0; $i -lt 32; $i++) {
        $child = [NativeProofDesktop]::FindWindowEx($Frame, $child, [IntPtr]::Zero, [IntPtr]::Zero)
        if ($child -eq [IntPtr]::Zero) { break }
        [uint32]$owner = 0
        [NativeProofDesktop]::GetWindowThreadProcessId($child, [ref]$owner) | Out-Null
        $class = New-Object Text.StringBuilder 256
        [NativeProofDesktop]::GetClassName($child, $class, $class.Capacity) | Out-Null
        $core = $class.ToString() -ceq 'Windows.UI.Core.CoreWindow'
        if ($core -or (-not $found -and $owner -ne $FrameProcess)) {
            $title = New-Object Text.StringBuilder 256
            [NativeProofDesktop]::GetWindowText($child, $title, $title.Capacity) | Out-Null
            $found = @((Get-Process -Id $owner -ErrorAction SilentlyContinue).ProcessName, "$class", "$title")
        }
        if ($core) { break }
    }
    if (-not $found) { return "hosts no other app's window" }
    $parts = foreach ($part in $found) {
        $line = "$part" -replace '[\x00-\x1f]+', ' '
        $line.Substring(0, [Math]::Min(50, $line.Length))
    }
    return "hosts '$($parts[0])', class '$($parts[1])', title '$($parts[2])'"
}
# Whether a window can be seen at all, in a few words. Run 53143169978 (#1234)
# shows why: GetForegroundWindow named an untitled explorer frame for 903s,
# while every captured frame and the screenshot show the app maximised and
# alone on the desktop. So that frame was not visible to a person: most likely
# hidden or cloaked (DWMWA_CLOAKED is 14), not a blocker to dismiss. The
# evidence was taken before the hosted-window report, so it does not say what
# the frame hosts. This only reads.
function Get-ShownText($Window) {
    [int]$cloaked = 0
    $result = [NativeProofDesktop]::DwmGetWindowAttribute($Window, 14, [ref]$cloaked, 4)
    $visible = if ([NativeProofDesktop]::IsWindowVisible($Window)) { 'yes' } else { 'no' }
    $hidden = if ($result -ne 0) { 'unknown' } elseif ($cloaked -ne 0) { 'yes' } else { 'no' }
    return "visible $visible, cloaked $hidden"
}
# What to do on the nth look in a row that finds the app behind. In run
# 51298043806 an explorer ApplicationFrameWindow without a title stayed in front
# for the whole wait, while the observer only repeated 'ask'. The cause is not
# known. Run 53143169978 timed out the same way, yet no captured frame shows
# any blocker (see Get-ShownText), so no harmless window is proven to dismiss.
# Every 20th look goes further: first restore our own window, then
# minimise that one kind of blocker. Minimising did not help in run
# 51834243345, and the cause is still unknown. So from look 200, every 80th look
# posts WM_CLOSE to that blocker instead, if it still has no title. That closing
# frees the foreground is unproven. No other window is ever minimised or closed,
# above all no UAC or credential prompt, and no process is killed.
function Get-BehindStep($Try, $ProcessName, $Class, $Title) {
    if ($Try % 20 -ne 0) { return 'ask' }
    if ($Try % 40 -eq 0 -and $Class -eq 'ApplicationFrameWindow' -and
        $ProcessName -in 'explorer','ApplicationFrameHost') {
        if ($Try -ge 200 -and ($Try - 200) % 80 -eq 0 -and $Title -ceq '') { return 'close-blocker' }
        return 'minimise-blocker'
    }
    return 'restore-app'
}
# #294: a standard account's reopened app shows Continue on the logon-status
# route, before any engine connects (LogonStatusRoute). A person presses
# Continue there. 'Read startup status' would start one more engine and ask for
# one more password.
function Test-LogonContinueRoute($Controls) {
    $connection = @($Controls | Where-Object { $_.automationId -eq 'ConnectionStatus' })
    $continue = @($Controls | Where-Object { $_.automationId -eq 'ContinueSetup' })
    $administrator = @($Controls | Where-Object { $_.automationId -eq 'ResumeAdministrator' })
    return $connection.Count -eq 1 -and $connection[0].name -eq 'Offline' -and
        $continue.Count -eq 1 -and [bool]$continue[0].enabled -and $administrator.Count -eq 1
}
function Observe($Journey, $Required) {
    $processes = @(Get-Process -Name Wootc.Shell -ErrorAction SilentlyContinue)
    if ($processes.Count -ne 1) { $script:why = "shell processes: $($processes.Count)"; return $false }
    $process = $processes[0]
    $path = $process.MainModule.FileName
    if ($path -ne $config.packagePath) { throw 'Observed shell is outside the installed package' }
    $hash = (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($hash -ne $config.identity.artifactSha256) { throw 'Observed shell differs from this run package' }
    $condition = New-Object Windows.Automation.PropertyCondition([Windows.Automation.AutomationElement]::ProcessIdProperty, $process.Id)
    $windows = [Windows.Automation.AutomationElement]::RootElement.FindAll([Windows.Automation.TreeScope]::Children, $condition)
    if ($process.MainWindowHandle -eq [IntPtr]::Zero) { $script:why = 'shell has no main window'; return $false }
    [NativeProofDesktop]::ShowWindow($process.MainWindowHandle, 3) | Out-Null
    [uint32]$foregroundProcess = 0
    $foreground = [NativeProofDesktop]::GetForegroundWindow()
    [NativeProofDesktop]::GetWindowThreadProcessId($foreground, [ref]$foregroundProcess) | Out-Null
    if ($foregroundProcess -ne $process.Id) {
        $class = New-Object Text.StringBuilder 256
        $title = New-Object Text.StringBuilder 256
        [NativeProofDesktop]::GetClassName($foreground, $class, $class.Capacity) | Out-Null
        [NativeProofDesktop]::GetWindowText($foreground, $title, $title.Capacity) | Out-Null
        $tries = ''
        # Read the frame before a step below can minimise or close it.
        $shown = Get-ShownText $foreground
        $hosted = ''
        if ($class.ToString() -eq 'ApplicationFrameWindow' -and
            (Get-Process -Id $foregroundProcess -ErrorAction SilentlyContinue).ProcessName -in 'explorer','ApplicationFrameHost') {
            $hosted = "; $(Get-HostedText $foreground $foregroundProcess)"
        }
        if ($Mode -in 'return','continue') {
            $script:behindTry++
            $blocker = (Get-Process -Id $foregroundProcess -ErrorAction SilentlyContinue).ProcessName
            $step = Get-BehindStep $script:behindTry $blocker $class.ToString() $title.ToString()
            # Keep the last step beyond 'ask': nearly every look is an 'ask'.
            if ($step -ne 'ask') { $script:behindStep = $step }
            if ($step -eq 'restore-app') {
                [NativeProofDesktop]::ShowWindow($process.MainWindowHandle, 6) | Out-Null
                [NativeProofDesktop]::ShowWindow($process.MainWindowHandle, 3) | Out-Null
            } elseif ($step -eq 'minimise-blocker') {
                [NativeProofDesktop]::ShowWindowAsync($foreground, 6) | Out-Null
            } elseif ($step -eq 'close-blocker') {
                [NativeProofDesktop]::PostMessage($foreground, 0x0010, [IntPtr]::Zero, [IntPtr]::Zero) | Out-Null
            }
            $tries = "; try $script:behindTry, last step $script:behindStep"
            # #276: the logon task, not this session's input, opened the app,
            # so Windows can refuse to bring it forward. One Alt press gives
            # this process the right to do so; it types nothing into the app.
            # A standard account's reopened app is behind after its UAC
            # prompts close (run 50264514414 timed out on return here).
            [NativeProofDesktop]::keybd_event(0x12, 0, 0, [UIntPtr]::Zero)
            [NativeProofDesktop]::keybd_event(0x12, 0, 2, [UIntPtr]::Zero)
            if ($step -eq 'restore-app') { [NativeProofDesktop]::BringWindowToTop($process.MainWindowHandle) | Out-Null }
        }
        [NativeProofDesktop]::SetForegroundWindow($process.MainWindowHandle) | Out-Null
        $front = "not in front ($(Get-ForegroundText $foregroundProcess $class $title), $shown; shell $($process.Id)$tries"
        # Only the hosted window is cut: with the journey name the state stays
        # under the 300 characters the harness prints.
        $room = [Math]::Max(0, 290 - "$Journey".Length - $front.Length)
        $script:why = "$front$($hosted.Substring(0, [Math]::Min($room, $hosted.Length))))"; return $false
    }
    $script:behindTry = 0
    $script:behindStep = 'ask'
    $controls = New-Object Collections.Generic.List[object]
    $elements = @{}
    foreach ($window in $windows) {
        $descendants = $window.FindAll([Windows.Automation.TreeScope]::Subtree, [Windows.Automation.Condition]::TrueCondition)
        if ($descendants.Count -gt 4096) { throw 'UIA tree exceeds proof bound' }
        foreach ($element in $descendants) {
            $current = $element.Current
            if ($current.IsPassword) { continue }
            $rect = $current.BoundingRectangle
            $value = $null
            $pattern = $null
            if ($element.TryGetCurrentPattern([Windows.Automation.ValuePattern]::Pattern, [ref]$pattern)) { $value = $pattern.Current.Value }
            $toggle = $null
            $pattern = $null
            if ($element.TryGetCurrentPattern([Windows.Automation.TogglePattern]::Pattern, [ref]$pattern)) { $toggle = $pattern.Current.ToggleState.ToString() }
            $control = [ordered]@{automationId=$current.AutomationId; name=$current.Name; value=$value; toggleState=$toggle;
                visible=(-not $current.IsOffscreen -and $rect.Width -gt 0 -and $rect.Height -gt 0); enabled=$current.IsEnabled;
                controlType=$current.ControlType.ProgrammaticName; processId=$current.ProcessId;
                bounds=@{x=$rect.X;y=$rect.Y;width=$rect.Width;height=$rect.Height}}
            if ($current.AutomationId -eq 'ConnectionStatus') { $control.helpText = $current.HelpText }
            $controls.Add($control)
            if ($current.AutomationId) {
                if (-not $elements.ContainsKey($current.AutomationId)) { $elements[$current.AutomationId] = @() }
                $elements[$current.AutomationId] += $element
            }
        }
    }
    $actionId = $null
    if ($Mode -in 'return','continue') {
        # The engine status and its actions are in the Details area, closed
        # at start. Open it through its real UIA expand action, then observe
        # the full tree again. The shell starts the startup read by itself;
        # ConnectEngine below runs only when that read did not reach Ready.
        if ($elements.ContainsKey('Details') -and $elements['Details'].Count -eq 1) {
            $expand = $null
            if ($elements['Details'][0].TryGetCurrentPattern([Windows.Automation.ExpandCollapsePattern]::Pattern, [ref]$expand) -and
                $expand.Current.ExpandCollapseState -ne [Windows.Automation.ExpandCollapseState]::Expanded) {
                $expand.Expand()
                $script:why = 'expanding Details'; return $false
            }
        }
        $connection = @($controls | Where-Object { $_.automationId -eq 'ConnectionStatus' })
        if ($connection.Count -ne 1) { $script:why = "ConnectionStatus controls: $($connection.Count)"; return $false }
        if ($Mode -eq 'continue' -and (Test-LogonContinueRoute $controls)) {
            # No engine gave this screen, so it has no ResumeMessage.
            $Required = @('ResumeAdministrator','ContinueSetup')
        } elseif ($connection[0].name -ne 'Ready') {
            if ($script:startupInvoked) { $script:why = "ConnectionStatus '$($connection[0].name)' after ConnectEngine"; return $false }
            $actionId = 'ConnectEngine'
        } elseif ($Mode -eq 'return' -and -not $script:installationInvoked) {
            $actionId = 'ReadInstallation'
        }
        if ($actionId) { $Required = @($actionId) }
    }
    foreach ($id in $Required) {
        $matches = @($controls | Where-Object { $_.automationId -eq $id })
        if ($matches.Count -ne 1 -or -not $matches[0].enabled) {
            $script:why = Get-MissingControlText $Mode $Journey $id $controls; return $false
        }
        if (-not $matches[0].visible) {
            # Real UIA scrolling, never marking an offscreen control visible.
            # Re-observe the full tree and framebuffer on the next iteration.
            $element = $elements[$id][0]
            $scroll = $null
            if ($element.TryGetCurrentPattern([Windows.Automation.ScrollItemPattern]::Pattern, [ref]$scroll)) {
                $scroll.ScrollIntoView()
            } else {
                $ancestor = [Windows.Automation.TreeWalker]::ControlViewWalker.GetParent($element)
                while ($ancestor -and $ancestor.Current.ProcessId -eq $process.Id) {
                    $scroll = $null
                    if ($ancestor.TryGetCurrentPattern([Windows.Automation.ScrollPattern]::Pattern, [ref]$scroll) -and $scroll.Current.VerticallyScrollable) {
                        $scroll.SetScrollPercent([Windows.Automation.ScrollPattern]::NoScroll, (Get-ScrollPercent $Journey $script:scrollTry))
                        $script:scrollTry++
                        break
                    }
                    $ancestor = [Windows.Automation.TreeWalker]::ControlViewWalker.GetParent($ancestor)
                }
            }
            $script:why = "scrolling $id into view"; return $false
        }
    }
    if ($actionId) {
        # Authenticate/open maintenance through the actual visible UI actions.
        # Connection readiness is re-read from UIA before ReadInstallation.
        $elements[$actionId][0].GetCurrentPattern([Windows.Automation.InvokePattern]::Pattern).Invoke()
        if ($actionId -eq 'ConnectEngine') { $script:startupInvoked = $true }
        if ($actionId -eq 'ReadInstallation') { $script:installationInvoked = $true }
        $script:scrollTry = 0
        $script:why = "invoked $actionId"; return $false
    }
    if ($Journey -eq 'install-confirmation' -and $elements.InstallConfirmation[0].Current.Name -ne 'Ready to install') { throw 'Unexpected install dialog' }
    if ($Journey -eq 'windows-return') {
        $os = Get-CimInstance Win32_OperatingSystem
        if ($env:OS -ne 'Windows_NT' -or -not $os.Version -or -not $os.LastBootUpTime) { throw 'Current Windows identity unavailable' }
        Write-Json 'windows-current-observation.json' @{runId=$config.runId;runAttempt=$config.runAttempt;sourceSha=$config.sourceSha;
            observer='windows-cim';capturedAt=[DateTime]::UtcNow.ToString('o');version=$os.Version;bootTime=$os.LastBootUpTime.ToUniversalTime().ToString('o')}
    }
    $stamp = [DateTime]::UtcNow.ToString('o')
    $screen = [Windows.Forms.SystemInformation]::VirtualScreen
    $bitmap = New-Object Drawing.Bitmap($screen.Width,$screen.Height)
    $graphics = [Drawing.Graphics]::FromImage($bitmap)
    try {
        $graphics.CopyFromScreen($screen.Left,$screen.Top,0,0,$bitmap.Size)
        $bitmap.Save((Join-Path $Directory "$Journey.png"), [Drawing.Imaging.ImageFormat]::Png)
    } finally { $graphics.Dispose(); $bitmap.Dispose() }
    $frame = Join-Path $Directory "$Journey.png"
    Write-Json "$Journey.uia.json" @{runId=$config.runId;runAttempt=$config.runAttempt;sourceSha=$config.sourceSha;capturedAt=$stamp;
        processId=$process.Id;processName='Wootc.Shell.exe';processPath=$path;processImageSha256=$hash;controls=@($controls.ToArray())}
    Write-Json "$Journey.observation.json" @{journey=$Journey;capturedAt=$stamp;uiaFile="$Journey.uia.json";
        framebufferFile="$Journey.png";framebufferSha256=(Get-FileHash -LiteralPath $frame -Algorithm SHA256).Hash.ToLowerInvariant()}
    if ($Journey -eq 'install-confirmation') {
        # The observer, not drive mode, accepts the real dialog, only AFTER capture.
        # Install waits for the backup answer. The waiver needs no typing.
        $waive = $elements.InstallConfirmation[0].FindFirst([Windows.Automation.TreeScope]::Descendants,
            (New-Object Windows.Automation.PropertyCondition([Windows.Automation.AutomationElement]::AutomationIdProperty, 'BackupWaive')))
        if (-not $waive) { throw 'Backup choice unavailable in the install dialog' }
        $waive.GetCurrentPattern([Windows.Automation.SelectionItemPattern]::Pattern).Select()
        Start-Sleep -Milliseconds 500
        # With a BitLocker warning, Install also waits for the recovery key box.
        $saved = $elements.InstallConfirmation[0].FindFirst([Windows.Automation.TreeScope]::Descendants,
            (New-Object Windows.Automation.PropertyCondition([Windows.Automation.AutomationElement]::AutomationIdProperty, 'RecoveryKeySaved')))
        if ($saved) {
            $box = $saved.GetCurrentPattern([Windows.Automation.TogglePattern]::Pattern)
            if ($box.Current.ToggleState -ne [Windows.Automation.ToggleState]::On) { $box.Toggle() }
            Start-Sleep -Milliseconds 500
        }
        $buttons = $elements.InstallConfirmation[0].FindAll([Windows.Automation.TreeScope]::Descendants,
            (New-Object Windows.Automation.PropertyCondition([Windows.Automation.AutomationElement]::ControlTypeProperty,[Windows.Automation.ControlType]::Button)))
        $install = @($buttons | Where-Object { $_.Current.AutomationId -eq 'PrimaryButton' -and $_.Current.IsEnabled -and -not $_.Current.IsOffscreen })
        if ($install.Count -ne 1) { throw 'Unique enabled dialog Install action unavailable' }
        $install[0].GetCurrentPattern([Windows.Automation.InvokePattern]::Pattern).Invoke()
    }
    if ($Journey -eq 'first-boot-continue') {
        # #270: a person's one click. The observer, not drive mode, presses
        # the real Continue button, only AFTER capture. The engine then arms
        # the one-shot and restarts Windows; the harness watches for that.
        $elements['ContinueSetup'][0].GetCurrentPattern([Windows.Automation.InvokePattern]::Pattern).Invoke()
    }
    return $true
}
# One line of what the screen says after Continue. A refusal on the logon route
# hides MaintenanceStatus and shows ContinueFailure, so a missing control is
# named too: the record is never empty.
function Get-ContinueLine($Names) {
    $parts = foreach ($id in 'MaintenanceStatus','ContinueFailure','ConnectionStatus') {
        if (-not $Names.ContainsKey($id)) { "$id missing"; continue }
        $text = "$($Names[$id])" -replace '[\x00-\x1f]+', ' '
        "$id '$($text.Substring(0, [Math]::Min(300, $text.Length)))'"
    }
    return $parts -join '; '
}
# After Continue, record what the screen says until Windows restarts, so a
# refusal or a failed restart has its words in the evidence.
function Watch-ContinueStatus {
    $until = [DateTime]::UtcNow.AddMinutes(5)
    $last = $null
    while ([DateTime]::UtcNow -lt $until) {
        $processes = @(Get-Process -Name Wootc.Shell -ErrorAction SilentlyContinue)
        if ($processes.Count -eq 1) {
            $names = @{}
            foreach ($id in 'MaintenanceStatus','ContinueFailure','ConnectionStatus') {
                $condition = New-Object Windows.Automation.PropertyCondition([Windows.Automation.AutomationElement]::AutomationIdProperty, $id)
                $found = [Windows.Automation.AutomationElement]::RootElement.FindFirst([Windows.Automation.TreeScope]::Descendants, $condition)
                if ($found) { $names[$id] = $found.Current.Name }
            }
            $text = Get-ContinueLine $names
            if ($text -ne $last) {
                $last = $text
                $line = "$([DateTime]::UtcNow.ToString('o')) $last`r`n"
                [IO.File]::AppendAllText((Join-Path $Directory 'continue-status.txt'), $line, $utf8)
            }
        }
        Start-Sleep -Seconds 2
    }
}
# #276: in continue mode nothing here starts the app. Wait for the app that
# the logon task opened, record it before anything touches its window, and
# wait for the harness to compare it with the engine's record.
function Wait-OpenedApp {
    $until = [DateTime]::UtcNow.AddMinutes(10)
    while ([DateTime]::UtcNow -lt $until) {
        $processes = @(Get-Process -Name Wootc.Shell -ErrorAction SilentlyContinue)
        if ($processes.Count -gt 1) { throw 'More than one app is open' }
        if ($processes.Count -eq 1 -and $processes[0].MainWindowHandle -ne [IntPtr]::Zero) {
            $process = $processes[0]
            $path = $process.MainModule.FileName
            if ($path -ne $config.packagePath) { throw 'The open app is outside the installed package' }
            $parent = (Get-CimInstance Win32_Process -Filter "ProcessId = $($process.Id)").ParentProcessId
            Write-Json 'opened.json' @{processId=$process.Id;processPath=$path;startedAt=$process.StartTime.ToUniversalTime().ToString('o');
                parentProcessId=$parent;seenAt=[DateTime]::UtcNow.ToString('o')}
            $go = Join-Path $Directory 'continue.go'
            $until = [DateTime]::UtcNow.AddMinutes(5)
            while (-not (Test-Path -LiteralPath $go)) {
                if ([DateTime]::UtcNow -ge $until) { throw 'The harness did not compare the open app' }
                Start-Sleep -Milliseconds 500
            }
            return
        }
        Start-Sleep -Milliseconds 500
    }
    throw 'The app did not open by itself after logon'
}
try {
    if ($Mode -eq 'continue') { Wait-OpenedApp }
    $deadline = [DateTime]::UtcNow.AddMinutes(20)
    $journeys = switch ($Mode) {
        'install' { @('install-confirmation') }
        'continue' { @('first-boot-continue') }
        default { @('installed-boot-summary','windows-return') }
    }
    foreach ($journey in $journeys) {
        $required = switch ($journey) {
            'install-confirmation' { @('InstallConfirmation') }
            'installed-boot-summary' { @('InstalledBootSource','InstalledBootKernel','InstalledBootBridge','InstalledBootId') }
            'windows-return' { @('WindowsReturnStatus') }
            'first-boot-continue' { @('ResumeMessage','ContinueSetup') }
        }
        $observed = $false
        $script:why = ''
        $script:scrollTry = 0
        $script:behindTry = 0
        $script:behindStep = 'ask'
        while ([DateTime]::UtcNow -lt $deadline) {
            if (Observe $journey $required) { $observed=$true; break }
            # Why it is still waiting, for the harness to print on a timeout.
            [IO.File]::WriteAllText((Join-Path $Directory "$Mode.state"), ("$journey" + ': ' + $script:why), $utf8)
            Start-Sleep -Milliseconds 250
        }
        if (-not $observed) { throw "Native UIA journey timed out: $journey" }
    }
    [IO.File]::WriteAllText((Join-Path $Directory "$Mode.done"), 'observed', $utf8)
    if ($Mode -eq 'continue') { Watch-ContinueStatus }
} catch {
    [IO.File]::WriteAllText((Join-Path $Directory "$Mode.error"), $_.Exception.ToString(), $utf8)
    exit 1
}
