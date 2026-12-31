# shellcheck shell=bash
# msix_verify_ps is rendered into the stage script on every install method.
# shellcheck source=tests/e2e/lib/msix.sh
source "$(dirname "${BASH_SOURCE[0]}")/msix.sh"
# Native shell staging for the GUI E2E (WOOTC_E2E_GUI_FRONTEND=native, #344).
#
# The native shell runs only from a protected package: the shell and the
# engine each refuse a package whose directory a non-administrator could
# change, or whose files differ from native-package.json
# (shell/Wootc.Shell.Native/ProtectedPackage.cs, app/native_package_windows.go).
#
# Installation (NATIVE_INSTALLER):
#   inno      the default. The real preview installer (shell/packaging/preview.iss),
#             compiled for this run's brand by e2e-hosted.yml's native-installer job,
#             runs silently in the guest. It puts the package at
#             {autopf}\wootc Native Preview\<brand>\bundle and registers its
#             uninstaller, which the verification below observes.
#   robocopy  a copy into the same directory. Only when the runner could not
#             obtain the pinned Inno compiler, and never silently: the run says
#             so and the native-shell assertion names the method.
#   msix      --msix-package (lib/msix.sh): the dev-signed EscapeHatch.msix that
#             e2e-hosted.yml's native-installer job packs from the same bundle,
#             installed for the autologged user. Windows owns the folder
#             (C:\Program Files\WindowsApps\EscapeHatch.EscapeHatch_*), so the
#             path assertions below follow it. Checklist item 3 of
#             windows/docs/msix.md.
#
# Elevation (NATIVE_UNELEVATED):
#   1  the default. launch-gui.cmd runs from a /RL LIMITED task as the
#      autologged administrator, so the shell starts at medium integrity, as a
#      real user's does. The shell asks for the engine with ShellExecute
#      "runas" at startup. That engine also serves the first plan check and
#      install (engine-handoff below); a later plan check starts a new one.
#      ConsentPromptBehaviorAdmin=0 elevates each of those without a prompt.
#      gui_native_observe_integrity records both levels.
#   0  the earlier mode: a /RL HIGHEST task, so the shell itself is elevated.
# Neither mode proves interactive consent on the secure desktop.
#
# The elevated engine is a fresh process whose environment need not be the
# shell's, so its two switches are set machine-wide, not only in
# launch-gui.cmd.
#
# Needs qga_powershell, step/info/pass/warn/fail/infra_fail/product_pass,
# deadline_in, past_deadline (run-e2e.sh), NATIVE_BRAND, NATIVE_INSTALLER,
# NATIVE_INSTALLER_FILE (inno) and NATIVE_UNELEVATED.

GUI_NATIVE_COPY_BUDGET="${GUI_NATIVE_COPY_BUDGET:-900}"
GUI_NATIVE_SHELL_UNELEVATED_PROVEN=false
GUI_NATIVE_ENGINE_ELEVATED_PROVEN=false
GUI_NATIVE_INTEGRITY_LAST=""
# What the last read of the engine's exit record gave, for the timeout warning:
# not read (no report went stale), absent, unreadable, or its stage.
# shellcheck disable=SC2034 # read by lib/result-runner.sh
GUI_NATIVE_EXIT_RECORD="not read"

# Where launch-gui.cmd lives. C:\wootc carries the installer-state ACL
# (SYSTEM and Administrators only, tests/e2e/state-trust.ps1). A /RL LIMITED
# token holds Administrators deny-only, so it cannot read a launcher there:
# run 38888315334's task exited 1 (cmd.exe could not open the script) and
# Wootc.Shell.exe never started. The unelevated launch reads its launcher from
# a directory that Users can read and only SYSTEM and Administrators can change.
gui_launcher_path() {
    if [ "$(gui_task_runlevel)" = LIMITED ]; then
        echo 'C:\ProgramData\wootc-e2e-launch\launch-gui.cmd'
    else
        echo 'C:\wootc\launch-gui.cmd'
    fi
}

# Explorer forwards MSIX activation to its existing process, so environment
# assignments in launch-gui.cmd do not reliably reach the packaged shell.
# MSIX activation uses the machine environment provisioned during staging.
gui_native_launcher_environment() {
    [ "${NATIVE_INSTALLER:-}" = msix ] && return 0
    printf '%s\n' 'set WOOTC_E2E_DRIVE=1' 'set WOOTC_PRELOAD=0'
}

# PowerShell that sets $launcher and, for the unelevated launch, creates its
# directory with that ACL before anything is written into it.
gui_launcher_ps() {
    local path
    path=$(gui_launcher_path)
    printf '%s\n' "\$launcher = '$path'"
    if [ "$(gui_task_runlevel)" = LIMITED ]; then
        # shellcheck disable=SC2016
        printf '%s\n' '$launchDir = Split-Path -Parent $launcher' \
            'if (Test-Path -LiteralPath $launchDir) { Remove-Item -LiteralPath $launchDir -Recurse -Force }' \
            '$launchAcl = New-Object System.Security.AccessControl.DirectorySecurity' \
            '$launchAcl.SetSecurityDescriptorSddlForm("O:BAG:BAD:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;0x1200a9;;;BU)")' \
            '[IO.Directory]::CreateDirectory($launchDir, $launchAcl) | Out-Null' \
            'Write-Output ("launcher acl: " + (Get-Acl -LiteralPath $launchDir).Sddl)'
    fi
}

# Validates the two native options. Prints nothing; returns 1 on a bad value.
gui_native_options_valid() {
    case "${NATIVE_UNELEVATED:-}" in 0|1) ;; *) return 1 ;; esac
    case "${NATIVE_INSTALLER:-}" in inno|robocopy|msix) ;; *) return 1 ;; esac
}

# The launch task's run level: LIMITED for an unelevated native shell,
# HIGHEST otherwise (the Wails app needs its elevation from the task).
gui_task_runlevel() {
    if [ "${GUI_FRONTEND:-}" = native ] && [ "${NATIVE_UNELEVATED:-}" = 1 ]; then
        echo LIMITED
    else
        echo HIGHEST
    fi
}

# The one installer this run installs: <brand>-native-preview-<build>.exe,
# which preview.iss names it, and the only executable in its directory.
gui_native_installer_file() {
    local dir="$1" brand="$2" build="$3" want count
    [[ "$brand" =~ ^[a-z]+$ ]] && [[ "$build" =~ ^[0-9a-f]{40}$ ]] || return 1
    want="$dir/$brand-native-preview-$build.exe"
    [ -f "$want" ] && [ ! -L "$want" ] && [ -s "$want" ] || return 1
    count=$(find "$dir" -maxdepth 1 -name '*.exe' | wc -l)
    [ "$count" -eq 1 ] || return 1
    printf '%s\n' "$want"
}

# PowerShell that sets $bundle to the package directory. ProgramW6432 is the
# 64-bit Program Files even when the guest agent runs as a 32-bit process.
# NATIVE_BUNDLE_PARENT names the installer that put the package there: the
# preview installer (preview.iss, the GUI cell's default) or the production
# setup (setup.iss), which the OEM cell installs (lib/oem-native-summary.sh).
gui_native_bundle_ps() {
    [[ "${NATIVE_BRAND:-}" =~ ^[a-z]+$ ]] || return 1
    if [ "${NATIVE_INSTALLER:-}" = msix ]; then
        # Windows, not the installer, picks the folder: ask it.
        # shellcheck disable=SC2016
        printf '%s\n' '$bundle = (Get-AppxPackage -AllUsers -Name EscapeHatch.EscapeHatch | Select-Object -First 1).InstallLocation' \
            'if (-not $bundle) { throw "the MSIX is not registered" }'
        return 0
    fi
    local parent="${NATIVE_BUNDLE_PARENT:-wootc Native Preview}"
    case "$parent" in
        'wootc Native Preview'|'wootc Native') ;;
        *) return 1 ;;
    esac
    # shellcheck disable=SC2016
    printf '%s\n' '$pf = $env:ProgramW6432' \
        'if (-not $pf) { $pf = $env:ProgramFiles }' \
        "\$bundle = Join-Path \$pf \"$parent\\$NATIVE_BRAND\\bundle\""
}

# robocopy's exit code: 0-7 copied (bits for extra/mismatched files), 8+ failed.
# Prints ok, failed or pending.
gui_native_copy_verdict() {
    local raw="${1:-}"
    raw="${raw//$'\r'/}"
    raw="${raw//$'\n'/}"
    case "$raw" in
        rc=[0-7]) echo ok ;;
        rc=[0-9]|rc=[0-9][0-9]) echo failed ;;
        *) echo pending ;;
    esac
}

# A copy (cmd.exe copy) or an Inno Setup exit code: only 0 is success. Inno
# uses 1-8 for its failures (2 and 5 are cancellations, 7 and 8 a refusal by
# PrepareToInstall, e.g. an existing destination). Prints ok, failed or pending.
gui_native_exit_verdict() {
    local raw="${1:-}"
    raw="${raw//$'\r'/}"
    raw="${raw//$'\n'/}"
    if [ "$raw" = rc=0 ]; then
        echo ok
    elif [[ "$raw" =~ ^rc=-?[0-9]+$ ]]; then
        echo failed
    else
        echo pending
    fi
}

# Positive evidence only: the package landed whole by the stated method, both
# binaries match the manifest, and the engine's switches and non-interactive
# UAC are in place. An Inno install must also show the uninstall entry and
# the one uninstaller that only the real installer writes.
gui_native_installed_proven() {
    local out="${1:-}" recorded present
    out="${out//$'\r'/}"
    printf '%s\n' "$out" | grep -qx 'native-package-installed' || return 1
    printf '%s\n' "$out" | grep -q '^PACKAGE-' && return 1
    recorded=$(printf '%s\n' "$out" | sed -n 's/^package-files: recorded=\([0-9]*\) present=[0-9]*$/\1/p')
    present=$(printf '%s\n' "$out" | sed -n 's/^package-files: recorded=[0-9]* present=\([0-9]*\)$/\1/p')
    [ -n "$recorded" ] && [ "$recorded" -gt 0 ] && [ "$recorded" = "$present" ] || return 1
    printf '%s\n' "$out" | grep -qx 'package-digests: Wootc.Shell.exe wootc-engine.exe' || return 1
    printf '%s\n' "$out" | grep -qx "package-brand: ${NATIVE_BRAND:-?}" || return 1
    printf '%s\n' "$out" | grep -qx 'machine-env: WOOTC_E2E_DRIVE=1 WOOTC_PRELOAD=0' || return 1
    printf '%s\n' "$out" | grep -qx 'uac: ConsentPromptBehaviorAdmin=0' || return 1
    case "${NATIVE_INSTALLER:-}" in
        inno)
            printf '%s\n' "$out" | grep -qx 'install-method: inno' || return 1
            printf '%s\n' "$out" | grep -qE "^inno-uninstall-entry: wootc-native-preview-${NATIVE_BRAND:-?}_is1 " || return 1
            printf '%s\n' "$out" | grep -qx 'inno-uninstallers: 1' || return 1
            ;;
        robocopy)
            printf '%s\n' "$out" | grep -qx 'install-method: robocopy' || return 1
            ;;
        msix)
            # The identity the Store reserved, as Get-AppxPackage reports it.
            printf '%s\n' "$out" | grep -qx 'install-method: msix' || return 1
            printf '%s\n' "$out" | grep -qE '^msix-identity: EscapeHatch\.EscapeHatch EscapeHatch\.EscapeHatch_fjygz19jrdjsa CN=00398F6B-4DAD-4526-90A6-2903E9F842C0 [0-9]+(\.[0-9]+){3}$' || return 1
            ;;
        *) return 1 ;;
    esac
}

# The one running shell must be the installed package's, not a stray copy.
gui_native_shell_path_proven() {
    local out="${1:-}"
    out="${out//$'\r'/}"
    printf '%s\n' "$out" | grep -qiE "^native-shell-path: $(gui_native_integrity_path_re 'Wootc\.Shell\.exe')$"
}

# Polls a guest rc file written by a detached cmd.exe until VERDICT_FN says
# ok or failed, or the budget runs out. Prints the last raw answer; returns
# 0 only for ok.
gui_native_wait_rc() {
    local rc_file="$1" budget="$2" verdict_fn="$3" deadline raw="" verdict=pending
    deadline=$(deadline_in "$budget")
    while ! past_deadline "$deadline"; do
        raw=$(qga_powershell "if (Test-Path $rc_file) { (Get-Content $rc_file -Raw).Trim() } else { 'pending' }" 2>/dev/null || true)
        verdict=$("$verdict_fn" "$raw")
        [ "$verdict" = pending ] || break
        sleep 10
    done
    printf '%s\n' "${raw//$'\r'/}"
    [ "$verdict" = ok ]
}

# Copies the robocopy fallback's package into the bundle directory.
gui_native_robocopy_package() {
    local bundle_ps="$1" out raw
    # Kick off and poll: ~250 MB over SMB can outlast one 60 s QGA call, and a
    # client killed mid-command poisons the single-connection socket.
    # The batch file is written from a here-string so %ERRORLEVEL% reaches
    # cmd.exe untouched; the redirection comes first so "1>" is never read
    # as a handle number.
    # shellcheck disable=SC2016
    out=$(qga_powershell '$ErrorActionPreference = "Stop"
'"$bundle_ps"'
New-Item -ItemType Directory -Force -Path $bundle | Out-Null
Remove-Item C:\Windows\Temp\wootc-native-copy.rc,C:\Windows\Temp\wootc-native-copy.log -Force -ErrorAction SilentlyContinue
@"
robocopy \\host.lan\Data\native-shell "$bundle" /E /R:3 /W:5 /NP /NFL /NDL /LOG:C:\Windows\Temp\wootc-native-copy.log
>C:\Windows\Temp\wootc-native-copy.rc echo rc=%ERRORLEVEL%
"@ | Set-Content -Path C:\Windows\Temp\wootc-native-copy.cmd -Encoding ascii
Start-Process cmd.exe -WindowStyle Hidden -ArgumentList "/c","C:\Windows\Temp\wootc-native-copy.cmd"
Write-Output ("native-copy-started: " + $bundle)' 2>&1) || true
    printf '%s\n' "$out" | sed 's/^/    native: /'
    printf '%s' "$out" | grep -q 'native-copy-started:' || {
        infra_fail "native package copy did not start in the guest"
        return 1
    }
    if ! raw=$(gui_native_wait_rc 'C:\Windows\Temp\wootc-native-copy.rc' "$GUI_NATIVE_COPY_BUDGET" gui_native_copy_verdict); then
        infra_fail "native package copy into the guest did not succeed (robocopy: ${raw:-no exit code})"
        qga_powershell 'Get-Content C:\Windows\Temp\wootc-native-copy.log -Tail 20 -ErrorAction SilentlyContinue' 2>&1 | sed 's/^/    robocopy: /' || true
        return 1
    fi
    info "  package copied (robocopy $raw)"
}

# Runs the real preview installer silently. The installer is copied to the
# guest first and its digest compared with the host's, so a short copy is a
# refused copy rather than a corrupt install.
gui_native_inno_install() {
    local name digest out raw
    name=$(basename "$NATIVE_INSTALLER_FILE")
    [[ "$name" =~ ^[a-z]+-native-preview-[0-9a-f]{40}\.exe$ ]] || { fail "native installer name is invalid: $name"; return 1; }
    digest=$(sha256sum "$NATIVE_INSTALLER_FILE" | cut -d' ' -f1)
    # shellcheck disable=SC2016,SC1003
    out=$(qga_powershell '$ErrorActionPreference = "Stop"
Remove-Item C:\Windows\Temp\wootc-native-setup.exe,C:\Windows\Temp\wootc-native-setup-copy.rc,C:\Windows\Temp\wootc-native-setup.rc,C:\Windows\Temp\wootc-native-setup.log -Force -ErrorAction SilentlyContinue
@"
copy /Y "\\host.lan\Data\native-installer\'"$name"'" C:\Windows\Temp\wootc-native-setup.exe
>C:\Windows\Temp\wootc-native-setup-copy.rc echo rc=%ERRORLEVEL%
"@ | Set-Content -Path C:\Windows\Temp\wootc-native-setup-copy.cmd -Encoding ascii
Start-Process cmd.exe -WindowStyle Hidden -ArgumentList "/c","C:\Windows\Temp\wootc-native-setup-copy.cmd"
Write-Output "native-installer-copy-started"' 2>&1) || true
    printf '%s\n' "$out" | sed 's/^/    native: /'
    printf '%s\n' "${out//$'\r'/}" | grep -qx 'native-installer-copy-started' || {
        infra_fail "native installer copy did not start in the guest"
        return 1
    }
    if ! raw=$(gui_native_wait_rc 'C:\Windows\Temp\wootc-native-setup-copy.rc' "$GUI_NATIVE_COPY_BUDGET" gui_native_exit_verdict); then
        infra_fail "native installer copy into the guest did not succeed (${raw:-no exit code})"
        return 1
    fi

    # shellcheck disable=SC2016
    out=$(qga_powershell '$ErrorActionPreference = "Stop"
$h = (Get-FileHash -LiteralPath C:\Windows\Temp\wootc-native-setup.exe -Algorithm SHA256).Hash.ToLowerInvariant()
if ($h -ne "'"$digest"'") { Write-Output ("INSTALLER-DIGEST-MISMATCH: " + $h); exit 0 }
Write-Output ("installer-digest: " + $h)
@"
C:\Windows\Temp\wootc-native-setup.exe /VERYSILENT /SUPPRESSMSGBOXES /NORESTART /SP- /LOG="C:\Windows\Temp\wootc-native-setup.log"
>C:\Windows\Temp\wootc-native-setup.rc echo rc=%ERRORLEVEL%
"@ | Set-Content -Path C:\Windows\Temp\wootc-native-setup.cmd -Encoding ascii
Start-Process cmd.exe -WindowStyle Hidden -ArgumentList "/c","C:\Windows\Temp\wootc-native-setup.cmd"
Write-Output "native-installer-started"' 2>&1) || true
    printf '%s\n' "$out" | sed 's/^/    native: /'
    out="${out//$'\r'/}"
    if ! printf '%s\n' "$out" | grep -qx "installer-digest: $digest" || ! printf '%s\n' "$out" | grep -qx 'native-installer-started'; then
        infra_fail "the native installer in the guest is not the one this run built, or it did not start"
        return 1
    fi
    if ! raw=$(gui_native_wait_rc 'C:\Windows\Temp\wootc-native-setup.rc' "$GUI_NATIVE_COPY_BUDGET" gui_native_exit_verdict); then
        product_fail "the native preview installer failed in the guest (Inno Setup ${raw:-no exit code})"
        qga_powershell 'Get-Content C:\Windows\Temp\wootc-native-setup.log -Tail 25 -ErrorAction SilentlyContinue' 2>&1 | sed 's/^/    inno: /' || true
        return 1
    fi
    info "  preview installer finished (Inno Setup $raw)"
}

gui_native_stage_package() {
    local bundle_ps out filesystem_ps filesystem="${WOOTC_E2E_FILESYSTEM:-}"
    bundle_ps=$(gui_native_bundle_ps) || { fail "native package brand is invalid: '${NATIVE_BRAND:-}'"; return 1; }
    gui_native_options_valid || { fail "native options are invalid: installer '${NATIVE_INSTALLER:-}', unelevated '${NATIVE_UNELEVATED:-}'"; return 1; }
    case "$filesystem" in
        ""|auto) filesystem_ps='Remove-ItemProperty -LiteralPath $envKey -Name WOOTC_E2E_FILESYSTEM -ErrorAction SilentlyContinue' ;;
        xfs|ext4|btrfs) filesystem_ps="Set-ItemProperty -LiteralPath \$envKey -Name WOOTC_E2E_FILESYSTEM -Value '$filesystem' -Type String" ;;
        *) fail "unsupported E2E filesystem: $filesystem"; return 1 ;;
    esac
    step "Installing the native shell package (brand $NATIVE_BRAND, by $NATIVE_INSTALLER) in the guest..."
    # The MSIX has no destination to clear: Windows owns its folder, and
    # msix_install replaces any earlier registration.
    if [ "$NATIVE_INSTALLER" != msix ]; then
        # A fresh destination: preview.iss refuses an existing one, and a copy
        # must not merge into stale files.
        # shellcheck disable=SC2016
        out=$(qga_powershell '$ErrorActionPreference = "Stop"
'"$bundle_ps"'
$owner = Split-Path -Parent $bundle
if (Test-Path -LiteralPath $owner) { Remove-Item -LiteralPath $owner -Recurse -Force }
if (Test-Path -LiteralPath $owner) { throw "stale native destination remains" }
Write-Output "native-destination-clear"' 2>&1) || true
        printf '%s' "$out" | grep -q 'native-destination-clear' || {
            printf '%s\n' "$out" | sed 's/^/    native: /'
            infra_fail "could not clear the native package destination in the guest"
            return 1
        }
    fi
    if [ "$NATIVE_INSTALLER" = msix ]; then
        msix_install || return 1
    elif [ "$NATIVE_INSTALLER" = inno ]; then
        gui_native_inno_install || return 1
    else
        warn "  NOT the preview installer: the package is copied with robocopy because the runner could not obtain the pinned Inno compiler"
        gui_native_robocopy_package "$bundle_ps" || return 1
    fi

    # Verify what landed, then provision the engine's environment and UAC.
    # Registry writes, not [Environment]::SetEnvironmentVariable: no settings
    # broadcast to wait on, and a new process's environment block is built
    # from these keys when it is created.
    # shellcheck disable=SC2016
    out=$(qga_powershell '$ErrorActionPreference = "Stop"
'"$bundle_ps"'
$owner = Split-Path -Parent $bundle
$m = Get-Content -LiteralPath (Join-Path $bundle "native-package.json") -Raw | ConvertFrom-Json
$recorded = @($m.files.PSObject.Properties).Count
$present = @(Get-ChildItem -LiteralPath $bundle -Recurse -File -Force | Where-Object { $_.Name -ne "native-package.json" }).Count
'"$(msix_verify_ps)"'
Write-Output ("package-files: recorded=" + $recorded + " present=" + $present)
foreach ($f in "Wootc.Shell.exe","wootc-engine.exe") {
    $h = (Get-FileHash -LiteralPath (Join-Path $bundle $f) -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($h -ne $m.files.$f) { Write-Output ("PACKAGE-DIGEST-MISMATCH: " + $f) }
}
Write-Output "package-digests: Wootc.Shell.exe wootc-engine.exe"
Write-Output ("package-brand: " + $m.brandId)
Write-Output ("package-build: " + $m.buildId)
Write-Output "install-method: '"$NATIVE_INSTALLER"'"
$appId = "wootc-native-preview-" + $m.brandId + "_is1"
$hive = [Microsoft.Win32.RegistryKey]::OpenBaseKey([Microsoft.Win32.RegistryHive]::LocalMachine, [Microsoft.Win32.RegistryView]::Registry64)
$entry = $hive.OpenSubKey("SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\" + $appId)
if ($entry) { Write-Output ("inno-uninstall-entry: " + $appId + " " + $entry.GetValue("InstallLocation")); $entry.Close() }
$hive.Close()
if ($msix) { Write-Output "inno-uninstallers: 0" } else { Write-Output ("inno-uninstallers: " + @(Get-ChildItem -LiteralPath $owner -Filter "unins*.exe" -File -Force).Count) }
$envKey = "HKLM:\SYSTEM\CurrentControlSet\Control\Session Manager\Environment"
Set-ItemProperty -LiteralPath $envKey -Name WOOTC_E2E_DRIVE -Value "1" -Type String
Set-ItemProperty -LiteralPath $envKey -Name WOOTC_PRELOAD -Value "0" -Type String
'"$filesystem_ps"'
$e = Get-ItemProperty -LiteralPath $envKey
Write-Output ("machine-env: WOOTC_E2E_DRIVE=" + $e.WOOTC_E2E_DRIVE + " WOOTC_PRELOAD=" + $e.WOOTC_PRELOAD)
if ($e.WOOTC_E2E_FILESYSTEM) { Write-Output ("machine-filesystem: " + $e.WOOTC_E2E_FILESYSTEM) }
$uacKey = "HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Policies\System"
Set-ItemProperty -LiteralPath $uacKey -Name ConsentPromptBehaviorAdmin -Value 0 -Type DWord
$u = Get-ItemProperty -LiteralPath $uacKey
Write-Output ("uac: ConsentPromptBehaviorAdmin=" + $u.ConsentPromptBehaviorAdmin)
Write-Output ("uac-lua: EnableLUA=" + $u.EnableLUA)
Write-Output "native-package-installed"' 2>&1) || true
    printf '%s\n' "$out" | sed 's/^/    native: /'
    if ! gui_native_installed_proven "$out"; then
        infra_fail "the native shell package is not provably installed (by $NATIVE_INSTALLER) and provisioned in the guest"
        return 1
    fi
    if [ "$filesystem" != "" ] && [ "$filesystem" != auto ] &&
        ! printf '%s\n' "$out" | grep -qx "machine-filesystem: $filesystem"; then
        infra_fail "the GUI installer process was not provisioned with the requested E2E filesystem"
        return 1
    fi
    if [ "$NATIVE_INSTALLER" = msix ]; then
        pass "Native shell installed as the dev-signed MSIX under the package folder Windows owns (brand $NATIVE_BRAND); engine switches machine-wide; UAC non-interactive"
    elif [ "$NATIVE_INSTALLER" = inno ]; then
        pass "Native shell installed by the preview installer under Program Files (brand $NATIVE_BRAND; uninstall entry registered); engine switches machine-wide; UAC non-interactive"
    else
        warn "Native shell copied with robocopy (NOT the preview installer) under Program Files (brand $NATIVE_BRAND); engine switches machine-wide; UAC non-interactive"
    fi
}

# PowerShell that defines [WootcIntegrity]::Probe(pid), which prints the rid,
# elevated and sid fields of the lines below.
gui_native_integrity_type_ps() {
    cat <<'PS'
$ErrorActionPreference = "Stop"
if (-not ("WootcIntegrity" -as [type])) {
Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public static class WootcIntegrity {
    [DllImport("kernel32.dll", SetLastError = true)] static extern IntPtr OpenProcess(uint access, bool inherit, int pid);
    [DllImport("kernel32.dll")] static extern bool CloseHandle(IntPtr handle);
    [DllImport("advapi32.dll", SetLastError = true)] static extern bool OpenProcessToken(IntPtr process, uint access, out IntPtr token);
    [DllImport("advapi32.dll", SetLastError = true)] static extern bool GetTokenInformation(IntPtr token, int information, IntPtr buffer, int length, out int returned);
    [DllImport("advapi32.dll")] static extern IntPtr GetSidSubAuthorityCount(IntPtr sid);
    [DllImport("advapi32.dll")] static extern IntPtr GetSidSubAuthority(IntPtr sid, uint index);
    [DllImport("advapi32.dll", SetLastError = true, CharSet = CharSet.Unicode)] static extern bool ConvertSidToStringSid(IntPtr sid, out IntPtr text);
    [DllImport("kernel32.dll")] static extern IntPtr LocalFree(IntPtr memory);
    static IntPtr Query(IntPtr token, int information) {
        int length;
        GetTokenInformation(token, information, IntPtr.Zero, 0, out length);
        if (length <= 0) return IntPtr.Zero;
        IntPtr buffer = Marshal.AllocHGlobal(length);
        if (!GetTokenInformation(token, information, buffer, length, out length)) { Marshal.FreeHGlobal(buffer); return IntPtr.Zero; }
        return buffer;
    }
    static string SidText(IntPtr sid) {
        IntPtr text;
        if (!ConvertSidToStringSid(sid, out text)) return "unknown";
        string value = Marshal.PtrToStringUni(text);
        LocalFree(text);
        return value;
    }
    public static string Probe(int pid) {
        IntPtr process = OpenProcess(0x1000, false, pid);
        if (process == IntPtr.Zero) return "error=open-" + Marshal.GetLastWin32Error();
        IntPtr token;
        if (!OpenProcessToken(process, 0x0008, out token)) { int code = Marshal.GetLastWin32Error(); CloseHandle(process); return "error=token-" + code; }
        IntPtr label = Query(token, 25), user = Query(token, 1), elevation = Query(token, 20);
        try {
            if (label == IntPtr.Zero || user == IntPtr.Zero || elevation == IntPtr.Zero) return "error=query";
            IntPtr levelSid = Marshal.ReadIntPtr(label);
            int count = Marshal.ReadByte(GetSidSubAuthorityCount(levelSid));
            int rid = Marshal.ReadInt32(GetSidSubAuthority(levelSid, (uint)(count - 1)));
            return "rid=0x" + rid.ToString("x4") + " elevated=" + Marshal.ReadInt32(elevation) + " sid=" + SidText(Marshal.ReadIntPtr(user));
        } finally {
            if (label != IntPtr.Zero) Marshal.FreeHGlobal(label);
            if (user != IntPtr.Zero) Marshal.FreeHGlobal(user);
            if (elevation != IntPtr.Zero) Marshal.FreeHGlobal(elevation);
            CloseHandle(token);
            CloseHandle(process);
        }
    }
}
'@
}
PS
}

# PowerShell that prints one line per Wootc.Shell.exe and wootc-engine.exe:
#   native-integrity: role=<shell|engine-install|engine-handoff|engine-config> pid=N rid=0x2000 elevated=0 sid=S-... path=...
# rid is the token's mandatory integrity level (0x2000 medium, 0x3000 high);
# engine-handoff is the check's engine, which also serves one install session
# (--then-install, ADR 0006).
# elevated is TokenElevation. An unreadable token prints error=... instead.
gui_native_integrity_ps() {
    gui_native_integrity_type_ps
    cat <<'PS'
foreach ($p in @(Get-CimInstance Win32_Process | Where-Object { $_.Name -eq "Wootc.Shell.exe" -or $_.Name -eq "wootc-engine.exe" })) {
    $role = "shell"
    if ($p.Name -eq "wootc-engine.exe") {
        $role = "engine-config"
        if ($p.CommandLine -match "--purpose\s+install(\s|$)") { $role = "engine-install" }
        elseif ($p.CommandLine -match "--then-install(\s|$)") { $role = "engine-handoff" }
    }
    Write-Output ("native-integrity: role=" + $role + " pid=" + $p.ProcessId + " " + [WootcIntegrity]::Probe([int]$p.ProcessId) + " path=" + $p.ExecutablePath)
}
Write-Output "native-integrity-done"
PS
}

# The package path a probe line must name, as an ERE (case-insensitive).
gui_native_integrity_path_re() {
    if [ "${NATIVE_INSTALLER:-}" = msix ]; then
        printf '%s' "[A-Z]:\\\\Program Files\\\\WindowsApps\\\\EscapeHatch\\.EscapeHatch_[^\\\\]+\\\\$1"
        return
    fi
    printf '%s' "[A-Z]:\\\\Program Files\\\\wootc Native Preview\\\\${NATIVE_BRAND:-?}\\\\bundle\\\\$1"
}

# The shell's SID from a probe, when exactly one shell answered.
gui_native_integrity_shell_sid() {
    local out="${1//$'\r'/}" lines
    lines=$(printf '%s\n' "$out" | grep '^native-integrity: role=shell ' || true)
    [ "$(printf '%s' "$lines" | grep -c '^native-integrity:')" -eq 1 ] || return 1
    printf '%s\n' "$lines" | sed -n 's/^.* sid=\(S-1-5-21-[0-9-]*\) path=.*$/\1/p' | grep . || return 1
}

# Positive evidence only: exactly one shell, from the installed package, at
# medium integrity (0x2000) and not elevated.
gui_native_shell_unelevated_proven() {
    local out="${1//$'\r'/}"
    printf '%s\n' "$out" | grep -qx 'native-integrity-done' || return 1
    gui_native_integrity_shell_sid "$out" >/dev/null || return 1
    printf '%s\n' "$out" | grep '^native-integrity: role=shell ' \
        | grep -qiE "^native-integrity: role=shell pid=[0-9]+ rid=0x2000 elevated=0 sid=S-1-5-21-[0-9-]+ path=$(gui_native_integrity_path_re 'Wootc\.Shell\.exe')$"
}

# Positive evidence only: an engine that serves, or can serve, the install
# session, from the installed package, at high integrity (0x3000), elevated,
# for the shell's own user. engine-handoff has that role from the check on, so
# it does not prove that the install session is open.
gui_native_engine_elevated_proven() {
    local out="${1//$'\r'/}" sid
    printf '%s\n' "$out" | grep -qx 'native-integrity-done' || return 1
    sid=$(gui_native_integrity_shell_sid "$out") || return 1
    printf '%s\n' "$out" | grep -E '^native-integrity: role=engine-(install|handoff) ' \
        | grep -qiE "^native-integrity: role=engine-(install|handoff) pid=[0-9]+ rid=0x3000 elevated=1 sid=${sid} path=$(gui_native_integrity_path_re 'wootc-engine\.exe')$"
}

# Samples the shell's and the install engine's integrity until each is
# proven, recording a product assertion for each the first time. Prints the
# probe whenever its answer changes, so a run that never proves one shows
# what it saw instead.
gui_native_observe_integrity() {
    local out shown
    [ "$GUI_NATIVE_SHELL_UNELEVATED_PROVEN" = true ] && [ "$GUI_NATIVE_ENGINE_ELEVATED_PROVEN" = true ] && return 0
    out=$(qga_powershell "$(gui_native_integrity_ps)" 2>&1 | tr -d '\r') || true
    shown=$(printf '%s\n' "$out" | sed 's/ pid=[0-9]*//')
    if [ "$shown" != "$GUI_NATIVE_INTEGRITY_LAST" ]; then
        printf '%s\n' "$out" | sed 's/^/    integrity: /'
        GUI_NATIVE_INTEGRITY_LAST="$shown"
    fi
    if [ "$GUI_NATIVE_SHELL_UNELEVATED_PROVEN" = false ] && gui_native_shell_unelevated_proven "$out"; then
        GUI_NATIVE_SHELL_UNELEVATED_PROVEN=true
        product_pass native-shell-unelevated "Wootc.Shell.exe runs unelevated at medium integrity (0x2000) from the installed package"
    fi
    if [ "${STANDARD_USER:-false}" = true ]; then
        # the engine runs as the administrator who typed the password.
        if [ "$GUI_NATIVE_ENGINE_ELEVATED_PROVEN" = false ] && gui_native_engine_elevated_for_standard_user "$out"; then
            GUI_NATIVE_ENGINE_ELEVATED_PROVEN=true
            product_pass native-engine-elevated "The install-session wootc-engine.exe runs elevated at high integrity (0x3000) as the administrator, for the standard account's shell, through the UAC credential prompt"
        fi
    elif [ "$GUI_NATIVE_ENGINE_ELEVATED_PROVEN" = false ] && gui_native_engine_elevated_proven "$out"; then
        GUI_NATIVE_ENGINE_ELEVATED_PROVEN=true
        product_pass native-engine-elevated "The wootc-engine.exe that serves, or can serve, the install session runs elevated at high integrity (0x3000) for the shell's own user, through runas with ConsentPromptBehaviorAdmin=0"
    fi
    # Checklist item 4: the path regex above already demands the package
    # folder under WindowsApps, so the same proof is the item's proof.
    if [ "${NATIVE_INSTALLER:-}" = msix ] && [ "$GUI_NATIVE_ENGINE_ELEVATED_PROVEN" = true ] && [ "${MSIX_ITEM4_DONE:-false}" = false ]; then
        MSIX_ITEM4_DONE=true
        msix_item PASS 4 "wootc-engine.exe ran elevated (high integrity) from the package folder under C:\\Program Files\\WindowsApps\\EscapeHatch.EscapeHatch_*; the shell started unelevated"
        product_pass msix-item-4 "MSIX checklist item 4: the elevated engine runs from the package folder (runas, ConsentPromptBehaviorAdmin=0; no secure-desktop prompt)"
    fi
}

# PowerShell that removes the exit record of an earlier run. It runs before the
# app starts, and so before the install directive: a failure this run's engine
# records in between is kept.
gui_native_exit_record_clear_ps() {
    printf '%s\n' 'Remove-Item -LiteralPath C:\wootc\e2e-engine-exit.json -Force -ErrorAction SilentlyContinue'
}

# Validates the engine's exit record (app/native_exit_record.go) on stdin.
# Prints its stage and, on a second line, its error text in one line.
gui_native_exit_record_parse() {
    python3 -c 'import json, re, sys
raw = sys.stdin.buffer.read(16385)
value = json.loads(raw.decode("utf-8")) if len(raw) <= 16384 else None
fields = {"schemaVersion", "session", "stage", "error", "at"}
stages = {"waiting", "connected", "handshake", "ready", "plan-refused", "plan-granted", "confirmed", "ended"}
if (not isinstance(value, dict) or set(value) != fields
        or type(value["schemaVersion"]) is not int or value["schemaVersion"] != 1
        or any(type(value[key]) is not str for key in fields - {"schemaVersion"})
        or not re.fullmatch("[0-9a-f]{32}", value["session"]) or value["stage"] not in stages):
    sys.exit(1)
text = "".join(c if c.isprintable() else " " for c in value["error"])
if value["stage"] == "plan-refused" and not text.strip():
    text = "no reason recorded"
sys.stdout.buffer.write((value["stage"] + "\n" + " ".join(text.split())[:1000]).encode("utf-8"))' 2>/dev/null
}

# Reads the exit record of the --then-install engine. Returns 1 only when it
# holds a refusal or a failure; GUI_NATIVE_EXIT_STAGE and GUI_NATIVE_EXIT_TEXT
# then say which. No record, or one that cannot be read, is no verdict: the
# caller goes on to its own deadline.
gui_native_exit_record_ok() {
    local raw parsed rc=0
    GUI_NATIVE_EXIT_STAGE="" GUI_NATIVE_EXIT_TEXT=""
    raw=$(WOOTC_QGA_CALL_TIMEOUT=15 qga_read 'C:\wootc\e2e-engine-exit.json' 2>/dev/null) || rc=$?
    if [ "$rc" -ne 0 ]; then
        # A timeout or a dead channel says nothing about the file.
        case "$rc" in
            124|"${WOOTC_QGA_TRANSPORT_EXIT:-42}") GUI_NATIVE_EXIT_RECORD=unreadable ;;
            *) GUI_NATIVE_EXIT_RECORD=absent ;;
        esac
        return 0
    fi
    if ! parsed=$(printf '%s' "$raw" | gui_native_exit_record_parse); then
        GUI_NATIVE_EXIT_RECORD=unreadable
        return 0
    fi
    GUI_NATIVE_EXIT_STAGE="${parsed%%$'\n'*}"
    # shellcheck disable=SC2034 # read by lib/result-runner.sh
    GUI_NATIVE_EXIT_RECORD="stage=$GUI_NATIVE_EXIT_STAGE"
    [ "$parsed" != "$GUI_NATIVE_EXIT_STAGE" ] || return 0
    GUI_NATIVE_EXIT_TEXT=$(wootc_redact_fixture_password "${parsed#*$'\n'}")
    return 1
}

# Fails the run with what gui_native_exit_record_ok found.
gui_native_exit_record_report() {
    fail "the engine's install session ended at stage $GUI_NATIVE_EXIT_STAGE: $GUI_NATIVE_EXIT_TEXT"
    printf '::warning::Engine exit record: stage=%s; error=%s\n' "$GUI_NATIVE_EXIT_STAGE" "$(wootc_annotation_field "$GUI_NATIVE_EXIT_TEXT")"
    vm_screendump "native-engine-exit" || true
}

# Takes the guest's boot identity before the install directive, so the drive
# loop can see a restart: the app and engine do not come back from one, and the
# last drive report stays on disk (run 52997036289 read it for 30 minutes).
# No answer means no baseline and no verdict.
gui_guest_boot_baseline() {
    local try
    GUI_BOOT_BASELINE="" GUI_BOOT_BASELINE_AT=$SECONDS
    for try in 1 2 3; do
        if GUI_BOOT_BASELINE=$(qga_windows_boot_observe 5); then
            GUI_BOOT_BASELINE_AT=$SECONDS
            return 0
        fi
        [ "$try" -eq 3 ] || sleep 5
    done
    GUI_BOOT_BASELINE=""
    warn "  no boot time from the guest before the install; a guest restart will not be detected"
}

# A Windows boot token (FILETIME) as a UTC time by the guest's clock.
gui_guest_boot_time() {
    date -u -d "@$(($1 / 10000000 - 11644473600))" +%FT%TZ
}

# Returns 0 only for a proven restart since the baseline; GUI_BOOT_NOW then
# holds the new token. LastBootUpTime also moves when the guest clock is set,
# so the guest's uptime (a monotonic counter) must be shorter than the time
# since the baseline as well. A query that fails gives no verdict.
gui_guest_restarted() {
    local uptime
    [ -n "${GUI_BOOT_BASELINE:-}" ] || return 1
    GUI_BOOT_NOW=$(qga_windows_boot_observe 5) || return 1
    [ "$GUI_BOOT_NOW" != "$GUI_BOOT_BASELINE" ] || return 1
    uptime=$(WOOTC_QGA_CALL_TIMEOUT=5 qga_powershell \
        '[long][math]::Floor([Diagnostics.Stopwatch]::GetTimestamp() / [Diagnostics.Stopwatch]::Frequency)' \
        2>/dev/null | tr -d '\r\n') || return 1
    [[ "$uptime" =~ ^[0-9]{1,9}$ ]] || return 1
    [ "$uptime" -lt $((SECONDS - GUI_BOOT_BASELINE_AT)) ]
}

# Fails the run with what gui_guest_restarted found. $1 is the last progressStep.
gui_guest_restart_report() {
    local step="${1:-<none>}" before after
    before=$(gui_guest_boot_time "$GUI_BOOT_BASELINE")
    after=$(gui_guest_boot_time "$GUI_BOOT_NOW")
    infra_fail "unexpected guest restart during the GUI-driven install (last progressStep: $(wootc_redact_fixture_password "$step"); booted $before before the install, now $after)"
    printf '::warning::Unexpected guest restart during the GUI-driven install: progressStep=%s; boot time before=%s; after=%s\n' \
        "$(wootc_annotation_field "$step")" "$before" "$after"
}

# PowerShell that says what the guest runs when the drive loop times out.
# Read-only. Engine roles are those of gui_native_integrity_ps; the command
# line itself is never printed. A query that fails says so: it must not read
# as "not running" or "no events".
gui_native_drive_timeout_ps() {
    cat <<'PS'
$ErrorActionPreference = "Stop"
$now = (Get-Date).ToUniversalTime().ToString("s")
Write-Output "guest time ${now}Z"
try {
    $boot = (Get-CimInstance Win32_OperatingSystem).LastBootUpTime.ToUniversalTime().ToString("s")
    Write-Output "booted ${boot}Z"
} catch { Write-Output "boot time unreadable: $_" }
try {
    $all = @(Get-CimInstance Win32_Process)
    foreach ($name in "Wootc.Shell.exe", "wootc-engine.exe", "consent.exe") {
        $found = @($all | Where-Object { $_.Name -eq $name })
        if ($found.Count -eq 0) { Write-Output "$name not running" }
        foreach ($p in $found) {
            $role = ""
            if ($name -eq "wootc-engine.exe") {
                $role = " role=engine-config"
                if ($p.CommandLine -match "--purpose\s+install(\s|$)") { $role = " role=engine-install" }
                elseif ($p.CommandLine -match "--then-install(\s|$)") { $role = " role=engine-handoff" }
            }
            $started = "unknown"
            if ($p.CreationDate) { $started = $p.CreationDate.ToUniversalTime().ToString("s") + "Z" }
            $id = $p.ProcessId
            Write-Output "$name pid=$id started=$started$role"
        }
    }
} catch { Write-Output "processes unreadable: $_" }
try {
    $path = "C:\wootc\e2e-drive-state.json"
    if (Test-Path -LiteralPath $path) {
        $file = Get-Item -LiteralPath $path -Force
        $size = $file.Length
        $written = $file.LastWriteTimeUtc.ToString("s")
        Write-Output "drive report $size bytes, written ${written}Z"
    } else { Write-Output "drive report absent" }
} catch { Write-Output "drive report unreadable: $_" }
try {
    $since = (Get-Date).AddHours(-1)
    $log = @(Get-WinEvent -FilterHashtable @{ LogName = "Application"; Level = 2; StartTime = $since } -MaxEvents 200)
    $shown = 0
    foreach ($e in $log) {
        if ($e.ProviderName -ne "Application Error" -and $e.ProviderName -ne ".NET Runtime") { continue }
        $text = $e.Message
        if (-not $text) { $text = ($e.Properties | ForEach-Object { $_.Value }) -join " " }
        if ($text -notmatch "Wootc\.Shell|wootc-engine") { continue }
        $text = $text -replace "\s+", " "
        $at = $e.TimeCreated.ToUniversalTime().ToString("s")
        $provider = $e.ProviderName
        Write-Output "event ${at}Z ${provider}: $text"
        $shown++
        if ($shown -ge 3) { break }
    }
    if ($shown -eq 0) { Write-Output "no crash events" }
} catch {
    if ($_.FullyQualifiedErrorId -like "NoMatchingEventsFound*") { Write-Output "no crash events" }
    else { Write-Output "events unreadable: $_" }
}
PS
}

# Logs that answer and repeats it in one ::warning:: line. One bounded call,
# best effort: it always returns 0, so the caller's own failure stands.
gui_native_drive_timeout_guest() {
    local out line text="" lines=0
    out=$(WOOTC_QGA_CALL_TIMEOUT=30 qga_powershell "$(gui_native_drive_timeout_ps)" 2>&1) \
        || out="${out:+$out$'\n'}the guest call failed"
    out=$(wootc_redact_fixture_password "${out//$'\r'/}")
    while IFS= read -r line; do
        [ -n "$line" ] || continue
        printf '    guest: %s\n' "$line"
        # Ten lines are normal; an error text could have many more.
        lines=$((lines + 1))
        [ "$lines" -gt 12 ] || text+="${text:+; }$(wootc_annotation_field "$line")"
    done <<< "$out"
    printf '::warning::GUI drive timeout, guest: %s\n' "${text:-no answer}"
    return 0
}
