# shellcheck shell=bash
# The MSIX arm of the native GUI E2E (run-e2e.sh --msix-package, e2e-hosted.yml
# input msix_package): the guest installs the app as the dev-signed MSIX that
# the native-installer job packed from the same bundle, instead of the preview
# installer. It runs the items of the checklist in windows/docs/msix.md that
# a disposable Windows VM can do and an agent-free run can accept:
#
#   1  trust the dev certificate and install (this file: msix_install)
#   2  start through the package application id (the GUI launch; run-e2e.sh)
#   4  the elevated engine runs from the package folder (gui-native.sh)
#   5  C:\wootc state, the ESP entries, the one-time BCD entry and the
#      deployer boot: the existing Phase-1 and Phase-2 checks, not copied here
#   7  uninstall flow, then Remove-AppxPackage (needs --uninstall-check)
#
# Each line is PASS, FAIL or NOT RUN with its checklist item number, the way
# shell/packaging/msix/test-msix-install.ps1 prints them. Items 6 and 8 stay
# manual and print as such. The run id in the workflow log is the evidence
# windows/docs/msix.md waits for; nothing is "proven" without it.
#
# Needs gui-native.sh, qga_powershell, wootc_annotation_field
# (result-runner.sh), step/info/pass/fail/infra_fail/
# product_pass/product_fail (run-e2e.sh), MSIX_DIR on the host and
# WOOTC_FAILURE_LEDGER.

MSIX_GUEST_DIR='C:\ProgramData\wootc-e2e-msix'
MSIX_BUDGET="${MSIX_BUDGET:-900}"
MSIX_FAMILY='EscapeHatch.EscapeHatch_fjygz19jrdjsa'
MSIX_PUBLISHER='CN=00398F6B-4DAD-4526-90A6-2903E9F842C0'
MSIX_USER_OUT=""
# shellcheck disable=SC2034 # Read by gui_native_observe_integrity (gui-native.sh).
MSIX_ITEM4_DONE=false

# msix_item PASS|FAIL|NOT_RUN N MESSAGE: one checklist line.
msix_item() {
    local status="$1" item="$2" message status_line annotation_type annotation
    shift 2
    message="$*"
    case "$status" in
        PASS) status_line="PASS: checklist item $item: $message"; annotation_type=notice ;;
        FAIL) status_line="FAIL: checklist item $item: $message"; annotation_type=error ;;
        NOT_RUN) status_line="NOT RUN: checklist item $item: $message"; annotation_type=notice ;;
        *) return 1 ;;
    esac
    annotation="$message"
    annotation="${annotation//'%'/'%25'}"
    annotation="${annotation//$'\r'/'%0D'}"
    annotation="${annotation//$'\n'/'%0A'}"
    annotation="::$annotation_type title=MSIX checklist item $item::$annotation"
    printf '%s\n%s\n' "$status_line" "$annotation"
    if [ -n "${GITHUB_STEP_SUMMARY:-}" ]; then
        printf '%s\n%s\n' "$status_line" "$annotation" >> "$GITHUB_STEP_SUMMARY"
    fi
}

# Classify the environment captured by the activated shell, not the registry
# values that were staged before Explorer handed the package off.
msix_drive_mode_failure() {
    local out="${1//$'\r'/}"
    [[ "$out" =~ ^shell-env:\ WOOTC_E2E_DRIVE=([^[:space:]]+)\ WOOTC_PRELOAD=([^[:space:]]+)$ ]] || return 2
    [[ "${BASH_REMATCH[1]}" == 1 && "${BASH_REMATCH[2]}" == 0 ]] && return 1
    msix_item FAIL 4 "the activated shell process did not receive the drive-mode environment; the readiness marker was not written"
}

# Read the startup probe written by Wootc.Shell itself. HKLM is verified during
# staging, but Explorer activation can start the shell with Explorer's older
# environment block.
msix_drive_mode_check() {
    local final="${1:-false}" probe query_rc check_rc shell_env
    if probe=$(qga_powershell '$ErrorActionPreference = "Stop"
$e = Get-ItemProperty "HKLM:\SYSTEM\CurrentControlSet\Control\Session Manager\Environment"
Write-Output ("machine-env: WOOTC_E2E_DRIVE=" + $e.WOOTC_E2E_DRIVE + " WOOTC_PRELOAD=" + $e.WOOTC_PRELOAD)
$probe = "C:\ProgramData\wootc-e2e-msix\shell-environment.txt"
if (Test-Path -LiteralPath $probe) { Get-Content -LiteralPath $probe -Raw } else { Write-Output "shell-env: unavailable" }' 2>&1); then
        shell_env=$(printf '%s\n' "${probe//$'\r'/}" | grep '^shell-env:' | tail -n 1)
        if msix_drive_mode_failure "$shell_env"; then
            product_fail msix-item-4 "MSIX checklist item 4: the activated shell process did not receive drive mode"
            return 1
        else
            check_rc=$?
            if [ "$check_rc" -ne 1 ]; then
                if [ "$final" = true ]; then
                    info "MSIX checklist item 4: the activated shell did not leave an environment probe; readiness timeout remains unclassified"
                    printf '%s\n' "$probe" | sed 's/^/  environment probe: /'
                fi
            fi
        fi
    else
        query_rc=$?
        infra_fail "MSIX checklist item 4: QGA failed reading the activated shell environment probe (exit $query_rc)"
        if [ -n "$probe" ]; then
            printf '%s\n' "$probe" | sed 's/^/  QGA response: /'
        fi
        return 1
    fi
}

# PowerShell for msix_readiness_warning: at most four lines, each on its own
# try, so one failure does not hide the others. "refused" names the files the
# package checks of the shell and the engine refuse. "windows-owned" names the
# unrecorded files they accept (ProtectedPackage.cs, native_package_store.go).
msix_readiness_ps() {
    cat <<'PS'
try { Write-Output ("processes: shell=" + @(Get-Process -Name Wootc.Shell -ErrorAction SilentlyContinue).Count + " engine=" + @(Get-Process -Name wootc-engine -ErrorAction SilentlyContinue).Count) }
catch { Write-Output "processes: unavailable" }
$envLine = ""
try { $envLine = [string](Get-Content -LiteralPath "C:\ProgramData\wootc-e2e-msix\shell-environment.txt" -ErrorAction Stop | Where-Object { $_ -like "shell-env:*" } | Select-Object -First 1) } catch { $envLine = "" }
if ($envLine) { Write-Output $envLine } else { Write-Output "shell-env: unavailable" }
try {
    $root = (Get-AppxPackage -AllUsers -Name EscapeHatch.EscapeHatch | Select-Object -First 1).InstallLocation
    if (-not $root) { throw "the MSIX is not registered" }
    $root = $root.TrimEnd("\") + "\"
    $owned = "AppxManifest.xml","AppxBlockMap.xml","AppxSignature.p7x","[Content_Types].xml","AppxMetadata/CodeIntegrity.cat"
    $recorded = @((Get-Content -LiteralPath ($root + "native-package.json") -Raw -ErrorAction Stop | ConvertFrom-Json).files.PSObject.Properties | ForEach-Object { $_.Name })
    $extra = @(Get-ChildItem -LiteralPath $root -Recurse -File -Force -ErrorAction Stop | ForEach-Object { $_.FullName.Substring($root.Length).Replace("\", "/") } | Where-Object { $_ -cne "native-package.json" -and $recorded -cnotcontains $_ })
    $refused = @($extra | Where-Object { $owned -cnotcontains $_ })
    $names = @($refused | Select-Object -First 8) -join ", "
    if (-not $names) { $names = "none" }
    Write-Output ("unrecorded: refused=" + $refused.Count + " (" + $names + ")")
    Write-Output ("unrecorded: windows-owned=" + (@($extra | Where-Object { $owned -ccontains $_ }) -join ", "))
} catch { Write-Output ("unrecorded: unavailable (" + $_.Exception.Message + ")") }
PS
}

# The MSIX run missed readiness: one ::warning:: line with what the guest
# shows. One bounded call, best effort: it always returns 0 and records no
# failure, so the caller's own failure stands.
msix_readiness_warning() {
    local out line text="" lines=0
    out=$(WOOTC_QGA_CALL_TIMEOUT=60 qga_powershell "$(msix_readiness_ps)" 2>&1) \
        || out="${out:+$out$'\n'}the guest call failed"
    out="${out//$'\r'/}"
    [[ $'\n'"$out" == *$'\n'shell-env:* ]] || out="${out:+$out$'\n'}shell-env: unavailable"
    while IFS= read -r line; do
        [ -n "$line" ] || continue
        # Four lines are normal; an error text could have many more.
        lines=$((lines + 1))
        [ "$lines" -gt 8 ] || text+="${text:+; }$(wootc_annotation_field "$line")"
    done <<< "$out"
    printf '::warning::MSIX readiness missed, guest: %s\n' "$text"
    return 0
}

# The items no VM run does. Never a silent skip.
msix_not_run_items() {
    msix_item NOT_RUN 3 "the tunaos-media-writer link is proven by the windows-msix-spike install job on a hosted runner, not repeated in the VM"
    printf 'NOT RUN: manual checklist item 6: the helper writes a real USB device, and the device starts a computer (the VM has no USB stick to sacrifice)\n'
    printf 'NOT RUN: manual checklist item 8: a higher-version package installed over this one, then the recovery task paths checked (needs a second package and the recovery tasks from item 5; see "Updates and the recovery tasks" under Open problems in windows/docs/msix.md)\n'
}

# PowerShell for the stage script: sets $msix and, for an MSIX install, counts
# only the files native-package.json records (Windows adds the manifest, the
# block map and the signature) and prints the registered identity.
msix_verify_ps() {
    if [ "${NATIVE_INSTALLER:-}" != msix ]; then
        printf '%s\n' '$msix = $false'
        return 0
    fi
    # shellcheck disable=SC2016
    printf '%s\n' '$msix = $true' \
        '$present = @($m.files.PSObject.Properties | Where-Object { Test-Path -LiteralPath (Join-Path $bundle $_.Name) -PathType Leaf }).Count' \
        '$pk = @(Get-AppxPackage -AllUsers -Name EscapeHatch.EscapeHatch)' \
        'if ($pk.Count -ne 1) { Write-Output ("MSIX-REGISTERED: " + $pk.Count) } else { Write-Output ("msix-identity: " + $pk[0].Name + " " + $pk[0].PackageFamilyName + " " + $pk[0].Publisher + " " + $pk[0].Version) }'
}

# The package application id the launcher starts, as PowerShell that sets
# $launch (the e2e-ready marker comes from the shell the package starts).
msix_launch_ps() {
    # shellcheck disable=SC2016
    printf '%s\n' '$fam = (Get-AppxPackage -AllUsers -Name EscapeHatch.EscapeHatch | Select-Object -First 1).PackageFamilyName' \
        'if (-not $fam) { throw "the MSIX is not registered" }' \
        '$launch = "explorer.exe shell:AppsFolder\$fam!App"'
}

# Runs a PowerShell 5.1 script as the autologged user in their desktop session
# (Add-AppxPackage and Remove-AppxPackage act on the current user), through a
# one-shot scheduled task like the GUI launch. Sets MSIX_USER_OUT to its output.
# msix_user_run NAME BODY; returns 0 only when the script exited 0.
msix_user_run() {
    local name="$1" body="$2" b64 out rc=1
    [[ "$name" =~ ^[a-z]+$ ]] || return 1
    b64=$(printf '%s' "$body" | base64 -w0)
    # shellcheck disable=SC2016
    out=$(qga_powershell '$ErrorActionPreference = "Stop"
$dir = "'"$MSIX_GUEST_DIR"'"
New-Item -ItemType Directory -Force -Path $dir | Out-Null
$g = cmd.exe /d /c "icacls $dir /grant *S-1-5-32-545:(OI)(CI)M 2>&1"
[IO.File]::WriteAllBytes("$dir\'"$name"'.ps1", [Convert]::FromBase64String("'"$b64"'"))
Remove-Item "$dir\'"$name"'.rc","$dir\'"$name"'.log" -Force -ErrorAction SilentlyContinue
@"
@echo off
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "$dir\'"$name"'.ps1" > "$dir\'"$name"'.log" 2>&1
>"$dir\'"$name"'.rc" echo rc=%ERRORLEVEL%
"@ | Set-Content -Path "$dir\'"$name"'.cmd" -Encoding ascii
$who = ""
foreach ($i in 1..36) {
    $who = (Get-CimInstance Win32_ComputerSystem).UserName -replace "^.*\\",""
    if ($who) { break }
    Start-Sleep -Seconds 5
}
if (-not $who) { throw "no interactive user to run the MSIX step as" }
Write-Output ("running as: " + $who)
$start = (Get-Date).AddMinutes(-1).ToString("HH:mm")
$mk = cmd.exe /d /c "schtasks /Create /TN wootc-msix-'"$name"' /SC ONCE /ST $start /TR $dir\'"$name"'.cmd /RU $who /IT /RL LIMITED /F 2>&1"
if ($LASTEXITCODE -ne 0) { throw ("schtasks /Create failed: " + ($mk -join " ")) }
$rn = cmd.exe /d /c "schtasks /Run /TN wootc-msix-'"$name"' 2>&1"
if ($LASTEXITCODE -ne 0) { throw ("schtasks /Run failed: " + ($rn -join " ")) }
Write-Output "task-started"' 2>&1) || true
    printf '%s\n' "$out" | sed 's/^/    msix: /'
    printf '%s\n' "${out//$'\r'/}" | grep -qx 'task-started' || { MSIX_USER_OUT="$out"; return 1; }
    if gui_native_wait_rc "$MSIX_GUEST_DIR\\$name.rc" "$MSIX_BUDGET" gui_native_exit_verdict >/dev/null; then rc=0; fi
    MSIX_USER_OUT=$(qga_powershell "Get-Content '$MSIX_GUEST_DIR\\$name.log' -ErrorAction SilentlyContinue; schtasks /Delete /TN wootc-msix-$name /F 2>&1 | Out-Null" 2>&1 | tr -d '\r' || true)
    printf '%s\n' "$MSIX_USER_OUT" | sed "s/^/    msix-$name: /"
    return "$rc"
}

# Checklist item 1: copy the package, trust the certificate for the machine,
# install for the autologged user.
msix_install() {
    local digest cer_digest out pk_ps
    [ -s "$MSIX_DIR/EscapeHatch.msix" ] && [ -s "$MSIX_DIR/EscapeHatch-dev.cer" ] \
        || { infra_fail "the MSIX or its certificate is missing in $MSIX_DIR"; return 1; }
    digest=$(sha256sum "$MSIX_DIR/EscapeHatch.msix" | cut -d' ' -f1)
    cer_digest=$(sha256sum "$MSIX_DIR/EscapeHatch-dev.cer" | cut -d' ' -f1)
    # shellcheck disable=SC2016
    out=$(WOOTC_QGA_CALL_TIMEOUT=900 qga_powershell '$ErrorActionPreference = "Stop"
$dir = "'"$MSIX_GUEST_DIR"'"
if (Test-Path -LiteralPath $dir) { Remove-Item -LiteralPath $dir -Recurse -Force }
New-Item -ItemType Directory -Force -Path $dir | Out-Null
$g = cmd.exe /d /c "icacls $dir /grant *S-1-5-32-545:(OI)(CI)M 2>&1"
Copy-Item "\\host.lan\Data\native-msix\EscapeHatch.msix" "$dir\EscapeHatch.msix" -Force
Copy-Item "\\host.lan\Data\native-msix\EscapeHatch-dev.cer" "$dir\EscapeHatch-dev.cer" -Force
Write-Output ("msix-digest: " + (Get-FileHash -LiteralPath "$dir\EscapeHatch.msix" -Algorithm SHA256).Hash.ToLowerInvariant())
Write-Output ("cer-digest: " + (Get-FileHash -LiteralPath "$dir\EscapeHatch-dev.cer" -Algorithm SHA256).Hash.ToLowerInvariant())
$old = @(Get-AppxPackage -AllUsers -Name EscapeHatch.EscapeHatch)
foreach ($p in $old) { Remove-AppxPackage -Package $p.PackageFullName -AllUsers }
$cert = Import-Certificate -FilePath "$dir\EscapeHatch-dev.cer" -CertStoreLocation Cert:\LocalMachine\TrustedPeople
if ($cert.Subject -ne "'"$MSIX_PUBLISHER"'") { throw ("the certificate subject is " + $cert.Subject) }
if (-not (Test-Path ("Cert:\LocalMachine\TrustedPeople\" + $cert.Thumbprint))) { throw "the certificate is not in the store" }
Write-Output ("trusted: " + $cert.Thumbprint)' 2>&1) || true
    printf '%s\n' "$out" | sed 's/^/    msix: /'
    out="${out//$'\r'/}"
    if ! printf '%s\n' "$out" | grep -qx "msix-digest: $digest" || ! printf '%s\n' "$out" | grep -qx "cer-digest: $cer_digest" \
        || ! printf '%s\n' "$out" | grep -q '^trusted: [0-9A-F]\{40\}$'; then
        msix_item FAIL 1 "the package did not reach the guest whole, or its certificate was not trusted in LocalMachine\\TrustedPeople"
        infra_fail "MSIX copy or certificate trust failed in the guest"
        return 1
    fi
    pk_ps='$ErrorActionPreference = "Stop"
Add-AppxPackage -Path "'"$MSIX_GUEST_DIR"'\EscapeHatch.msix"
$found = @(Get-AppxPackage -Name EscapeHatch.EscapeHatch)
if ($found.Count -ne 1) { throw ("Get-AppxPackage found " + $found.Count + " packages") }
Write-Output ("registered: " + $found[0].PackageFullName)'
    if ! msix_user_run install "$pk_ps"; then
        msix_item FAIL 1 "Add-AppxPackage did not install the dev-signed package for the user"
        infra_fail "Add-AppxPackage failed in the guest"
        return 1
    fi
    msix_item PASS 1 "the dev certificate is trusted in LocalMachine\\TrustedPeople and Add-AppxPackage installed the package for the user"
}

# The verdict on the removal output: every claim, positively.
msix_removal_proven() {
    local out="${1:-}"
    out="${out//$'\r'/}"
    printf '%s\n' "$out" | grep -qx 'msix-removed: registered=0' || return 1
    printf '%s\n' "$out" | grep -qx 'msix-folder: gone' || return 1
    printf '%s\n' "$out" | grep -qx 'msix-scheme: unresolved' || return 1
    printf '%s\n' "$out" | grep -qx 'wootc-state: install=absent state=absent' || return 1
    printf '%s\n' "$out" | grep -qx 'msix-removal-done' || return 1
}

# The claims in the removal output $1 that msix_removal_proven refuses, as one
# comma-separated line; nothing when every claim holds. A claim with no line in
# the output is "not observed", which is not the same as "still there".
msix_removal_failures() {
    local out="${1:-}" name good seen bad failed=""
    out="${out//$'\r'/}"
    # name | line that proves the claim | line that shows it was looked at | failure
    while IFS='|' read -r name good seen bad; do
        if printf '%s\n' "$out" | grep -qxE "$good"; then continue; fi
        if ! printf '%s\n' "$out" | grep -qE "$seen"; then bad="not observed"; fi
        failed+="${failed:+, }$name $bad"
    done <<'CLAIMS'
the package registration|msix-removed: registered=0|^msix-removed: registered=|still there
the package folder|msix-folder: gone|^msix-folder: |still there
the link scheme|msix-scheme: unresolved|^msix-scheme: |still there
C:\wootc\install|wootc-state: install=absent state=.*|^wootc-state: install=|still there
C:\wootc\state.json|wootc-state: install=.* state=absent|^wootc-state: .*state=|still there
the done marker of the state query|msix-removal-done|^msix-removal-done|not observed
CLAIMS
    printf '%s' "$failed"
}

# Checklist item 5: reads what the run already proved. The Phase-1 checks
# (ESP entries, the one-time BCD entry, C:\wootc state) and the Phase-2 boot
# are the run's own; this line only refuses to call them the item's proof when
# any failure is on the ledger or the deployer never booted.
msix_item5_check() {
    local state
    if [ -s "$WOOTC_FAILURE_LEDGER" ]; then
        msix_item FAIL 5 "the run recorded failures in the Phase-1 or Phase-2 checks (see the failure list)"
        product_fail "MSIX checklist item 5: earlier failures in the ESP, BCD and deployer checks"
        return 0
    fi
    if [ "${BOOT_SUCCESS:-false}" != true ]; then
        msix_item FAIL 5 "the guest did not boot the deployer to its real root"
        product_fail "MSIX checklist item 5: the deployer boot was not observed"
        return 0
    fi
    state=$(qga_powershell 'Write-Output ("state=" + (Test-Path C:\wootc\state.json))' 2>&1 | tr -d '\r' || true)
    if ! printf '%s\n' "$state" | grep -qx 'state=True'; then
        msix_item FAIL 5 "C:\\wootc\\state.json is missing after the move"
        product_fail "MSIX checklist item 5: C:\\wootc\\state.json is missing"
        return 0
    fi
    msix_item PASS 5 "the packaged engine wrote C:\\wootc state, the ESP entries and the one-time BCD entry (Phase-1 checks), the guest booted the deployer once (Phase-2 boot) and returned to Windows"
    product_pass msix-item-5 "MSIX checklist item 5: the package's engine did the ESP and BCD write, and the guest booted the deployer once"
}

# Checklist item 7, after the app's uninstall flow (uninstall_check) and its
# reboot: remove the package as the user, then hold the removal to its claims.
# C:\wootc itself keeps root.disk by the documented default (the user's Linux
# data), so the claim is that the install state and state.json are gone.
msix_removal_check() {
    local user_ps sys_out
    if [ "${WOOTC_E2E_UNINSTALL:-0}" != 1 ]; then
        msix_item NOT_RUN 7 "needs uninstall_check: the app's uninstall flow must run before the package is removed, so the package was left installed"
        return 0
    fi
    step "MSIX checklist item 7: removing the package after the uninstall flow..."
    # shellcheck disable=SC2016
    user_ps='$ErrorActionPreference = "Stop"
Add-Type -TypeDefinition @"
using System;
using System.Runtime.InteropServices;
using System.Text;
public static class EscapeHatchScheme {
    [DllImport("shlwapi.dll", CharSet = CharSet.Unicode)]
    private static extern int AssocQueryStringW(int flags, int str, string assoc, string extra, StringBuilder output, ref uint length);
    public static string Query(string scheme) {
        uint length = 1024;
        var output = new StringBuilder((int)length);
        int hr = AssocQueryStringW(0x1000 | 0x20, 21, scheme, null, output, ref length);
        return hr == 0 ? output.ToString() : null;
    }
}
"@
$pk = @(Get-AppxPackage -Name EscapeHatch.EscapeHatch)
if ($pk.Count -ne 1) { throw ("Get-AppxPackage found " + $pk.Count + " packages before the removal") }
$root = $pk[0].InstallLocation
Remove-AppxPackage -Package $pk[0].PackageFullName
Write-Output ("msix-removed: registered=" + @(Get-AppxPackage -Name EscapeHatch.EscapeHatch).Count)
$deadline = (Get-Date).AddSeconds(60)
while ((Test-Path -LiteralPath $root) -and (Get-Date) -lt $deadline) { Start-Sleep -Seconds 1 }
if (Test-Path -LiteralPath $root) { Write-Output "msix-folder: present" } else { Write-Output "msix-folder: gone" }
if ([EscapeHatchScheme]::Query("tunaos-media-writer") -eq "'"$MSIX_FAMILY"'!App") { Write-Output "msix-scheme: resolved" } else { Write-Output "msix-scheme: unresolved" }'
    if ! msix_user_run remove "$user_ps"; then
        msix_item FAIL 7 "Remove-AppxPackage did not complete for the user"
        product_fail "MSIX checklist item 7: the package removal failed"
        return 0
    fi
    # shellcheck disable=SC2016
    sys_out=$(qga_powershell '$i = if (Test-Path C:\wootc\install) { "present" } else { "absent" }
$s = if (Test-Path C:\wootc\state.json) { "present" } else { "absent" }
Write-Output ("wootc-state: install=" + $i + " state=" + $s)
Write-Output ("wootc-left: " + ((Get-ChildItem C:\wootc -Force -ErrorAction SilentlyContinue | ForEach-Object { $_.Name }) -join ","))
Write-Output "msix-removal-done"' 2>&1 | tr -d '\r' || true)
    printf '%s\n' "$sys_out" | sed 's/^/    msix-state: /'
    if msix_removal_proven "$MSIX_USER_OUT"$'\n'"$sys_out"; then
        msix_item PASS 7 "after the app's uninstall flow, Remove-AppxPackage left no registration, no package folder and no tunaos-media-writer handler, and C:\\wootc\\install and state.json are gone (root.disk stays by the documented default)"
        product_pass msix-item-7 "MSIX checklist item 7: the package, its folder and its scheme are gone after the uninstall flow"
    else
        msix_item FAIL 7 "the removal is not proven: $(msix_removal_failures "$MSIX_USER_OUT"$'\n'"$sys_out")"
        product_fail "MSIX checklist item 7: the removal is incomplete"
    fi
}
