# shellcheck shell=bash
# A recovery password can exist while C: is still converting. Do not boot the
# Linux BitLocker consumer until Windows reports the supported fixture state.
bitlocker_wait_fixture_ready() {
    local timeout_s="${1:-1800}" deadline remaining call_timeout result pause
    deadline="${2:-$(deadline_in "$timeout_s")}"
    while ! past_deadline "$deadline"; do
        remaining=$((deadline - $(date +%s)))
        [ "$remaining" -gt 0 ] || break
        call_timeout=$remaining
        [ "$call_timeout" -le 10 ] || call_timeout=10
        # shellcheck disable=SC2016 # Literal PowerShell variables.
        if result=$(WOOTC_QGA_CALL_TIMEOUT="$call_timeout" qga_powershell '$ErrorActionPreference="Stop"; . "C:\OEM\fixture-bitlocker-readiness.ps1"; Get-WootcFixtureBitLockerReadiness' 2>/dev/null); then
            result=$(printf '%s' "$result" | tr -d '\r')
            if [[ "$result" =~ ^bitlocker-fixture\ status=(FullyDecrypted|FullyEncrypted|EncryptionInProgress|DecryptionInProgress|EncryptionPaused|DecryptionPaused)\ percentage=(100|[0-9]{1,2})\ protection=(On|Off|Unknown)\ ready=(True|False)$ ]]; then
                info "$result"
                if [[ "$result" == 'bitlocker-fixture status=FullyEncrypted percentage=100 protection=On ready=True' ]] && ! past_deadline "$deadline"; then
                    pass "BitLocker fixture C: fully encrypted, 100%, protection on"
                    return 0
                fi
            else
                info "BitLocker fixture observation malformed; readiness not established"
            fi
        else
            info "BitLocker fixture observation unavailable; readiness not established"
        fi
        remaining=$((deadline - $(date +%s)))
        [ "$remaining" -gt 0 ] || break
        pause=$remaining
        [ "$pause" -le 5 ] || pause=5
        sleep "$pause"
    done
    fail "BitLocker fixture C: not positively ready within $timeout_s s; installed Linux boot was not scheduled"
    return 1
}

# Dedicated fixture activation and final read-only readiness share one deadline.
bitlocker_prepare_fixture() {
    local timeout_s="${1:-1800}" deadline remaining limit result root activation
    deadline=$(deadline_in "$timeout_s")
    while ! past_deadline "$deadline"; do
        remaining=$((deadline - $(date +%s)))
        [ "$remaining" -gt 0 ] || break
        limit=$remaining; [ "$limit" -le 10 ] || limit=10
        if result=$(WOOTC_QGA_CALL_TIMEOUT="$limit" qga_powershell '$ErrorActionPreference="Stop"; . "C:\OEM\fixture-bitlocker-readiness.ps1"; Get-WootcFixtureBitLockerReadiness' 2>/dev/null); then
            result=$(printf '%s' "$result" | tr -d '\r')
            if [[ "$result" =~ ^bitlocker-fixture\ status=(FullyDecrypted|FullyEncrypted|EncryptionInProgress|DecryptionInProgress|EncryptionPaused|DecryptionPaused)\ percentage=(100|[0-9]{1,2})\ protection=(On|Off|Unknown)\ ready=(True|False)$ ]]; then
                info "$result"
            fi
            if [[ "$result" =~ ^bitlocker-fixture\ status=FullyEncrypted\ percentage=100\ protection=(On|Off)\ ready=(True|False)$ ]] && ! past_deadline "$deadline"; then
                break
            fi
        fi
        remaining=$((deadline - $(date +%s)))
        [ "$remaining" -gt 0 ] || break
        limit=$remaining; [ "$limit" -le 5 ] || limit=5
        sleep "$limit"
    done
    remaining=$((deadline - $(date +%s)))
    [ "$remaining" -gt 0 ] || { infra_fail "BitLocker fixture conversion did not complete within $timeout_s s; Linux was not scheduled"; return 1; }
    # Identity is independent from QGA liveness and precedes any fixture write.
    WOOTC_QGA_CALL_TIMEOUT="$remaining" qga_windows_probe || { infra_fail "BitLocker fixture activation requires positive Windows identity"; return 1; }
    remaining=$((deadline - $(date +%s)))
    [ "$remaining" -gt 0 ] || return 1
    # One actual tree, never the guest_wootc_root fallback to C:.
    root=$(WOOTC_QGA_CALL_TIMEOUT="$remaining" qga_current_storage_root 2>/dev/null) || { infra_fail "Actual BitLocker fixture storage root was not established"; return 1; }
    case "$root" in [A-Za-z]) root="${root}:" ;; *) infra_fail "BitLocker fixture storage root unavailable or ambiguous"; return 1 ;; esac
    remaining=$((deadline - $(date +%s)))
    [ "$remaining" -gt 0 ] || return 1
    # The activation exports the recovery key to the product's handoff path,
    # \wootc\install\bitlocker-key.txt, as its verified receipt. That path is
    # consumed before this runs: the deployer moved the key into the installed
    # system and shredded the handoff (persist_bitlocker_key, #279). Record
    # whether a handoff is still there: only the deployer's own kept copy
    # (persistence failed, so the bridge still needs it) may outlive the
    # activation. A copy the activation writes after deploy is removed below,
    # or it stays in plaintext on the unencrypted volume for good
    # (E2E 39974443063: "ntfs-key: .../wootc/install/bitlocker-key.txt").
    local handoff="$root\wootc\install\bitlocker-key.txt" handoff_before
    handoff_before=$(WOOTC_QGA_CALL_TIMEOUT="$remaining" qga_powershell "\$ErrorActionPreference='Stop'; # wootc-fixture-key-handoff
if (Test-Path -LiteralPath '$handoff' -PathType Leaf) { 'handoff=present' } else { 'handoff=absent' }" 2>/dev/null | tr -d '\r') || handoff_before=""
    case "$handoff_before" in
        handoff=present|handoff=absent) ;;
        *) infra_fail "BitLocker fixture: cannot tell whether the recovery key handoff is still on the storage volume"; return 1 ;;
    esac
    remaining=$((deadline - $(date +%s)))
    [ "$remaining" -gt 0 ] || return 1
    activation="$ARTIFACT_DIR/bitlocker-activation.txt"
    printf '%s\n' "$RUN_ID" > "$ARTIFACT_DIR/bitlocker-activation-run-id.txt" || return 1
    # A timeout/failure does not replay enrollment. This command is called once.
    # Its only output is whitelisted before metadata and the final observation.
    if ! WOOTC_QGA_CALL_TIMEOUT="$remaining" qga_powershell '$ErrorActionPreference="Stop"; . "C:\OEM\fixture-bitlocker-key.ps1"; . "C:\OEM\fixture-bitlocker-protection.ps1"; Initialize-WootcFixtureBitLockerProtection -RecoveryKeyPath '"'$root\wootc\install\bitlocker-key.txt'" \
        2>&1 | python3 "$SCRIPT_DIR/safe-log.py" > "$activation"; then
        infra_fail "BitLocker fixture activation failed or timed out; enrollment will not be replayed"; return 1
    fi
    python3 "$SCRIPT_DIR/fixture-bitlocker-receipt.py" "$activation" || { infra_fail "BitLocker fixture activation has no valid current receipt"; return 1; }
    remaining=$((deadline - $(date +%s)))
    [ "$remaining" -gt 0 ] || { infra_fail "BitLocker fixture activation exceeded its deadline"; return 1; }
    if [ "$handoff_before" = handoff=absent ]; then
        # Zero, then delete, then prove absence: the same scrub the product
        # applies to its install secrets (app/secret_scrub.go).
        local retired
        retired=$(WOOTC_QGA_CALL_TIMEOUT="$remaining" qga_powershell "\$ErrorActionPreference='Stop'; # wootc-fixture-key-retire
\$p = '$handoff'
if (Test-Path -LiteralPath \$p -PathType Leaf) {
    \$n = (Get-Item -LiteralPath \$p).Length
    [IO.File]::WriteAllBytes(\$p, (New-Object byte[] \$n))
    Remove-Item -LiteralPath \$p -Force
}
if (Test-Path -LiteralPath \$p) { throw 'recovery key copy survived its removal' }
'fixture-key-retired'" 2>/dev/null | tr -d '\r') || retired=""
        if [ "$retired" != fixture-key-retired ]; then
            infra_fail "BitLocker fixture: the activation's recovery key copy could not be removed from the unencrypted storage volume"
            return 1
        fi
        info "BitLocker fixture: activation's recovery key copy removed from $handoff (the installed system holds its own)"
    else
        info "BitLocker fixture: the deployer left its recovery key handoff in place; kept for the bridge"
    fi
    remaining=$((deadline - $(date +%s)))
    [ "$remaining" -gt 0 ] || { infra_fail "BitLocker fixture activation exceeded its deadline"; return 1; }
    # No activation receipt substitutes for an independent ProtectionOn readback.
    bitlocker_wait_fixture_ready "$remaining" "$deadline"
}

# BitLocker refuses a TPM protector while bootable media sits in the drive:
# FVE_E_BOOTABLE_CD_OR_DVD (0x80310030), "remove the media and restart the
# computer". A fresh install leaves Dockur's Windows installer ISO attached,
# so the fixture activation failed at enroll-tpm (run 47544250518). A restored
# base image boots without it. Eject every installer ISO under /storage
# through the private QMP socket (qmp-optical-media.py), before setup. The
# deployer's reboot back to Windows then supplies the restart.
bitlocker_eject_installer_media() {
    local listing iso expected receipt="$ARTIFACT_DIR/optical-eject.json" removed
    local -a allow=()
    # A restored base image has no ISO, so the glob stays literal: the test
    # must not be the loop's last status, or the listing itself "fails" and
    # every scheduled BitLocker nightly stopped here (run 47660493186).
    # shellcheck disable=SC2016,SC2086 # The loop runs in the container; DOCKER may carry a runtime prefix.
    listing=$(timeout 20 $DOCKER exec "$CONTAINER_NAME" sh -c 'for f in /storage/*.iso; do if [ -f "$f" ]; then echo "$f"; fi; done' 2>/dev/null) || {
        infra_fail "BitLocker fixture: cannot list installer ISOs in the Windows container"; return 1; }
    while IFS= read -r iso; do
        [ -n "$iso" ] || continue
        [[ "$iso" =~ ^/storage/[A-Za-z0-9_.-]+\.iso$ ]] || {
            infra_fail "BitLocker fixture: unexpected installer ISO name: $iso"; return 1; }
        allow+=(--allow "$iso")
    done <<< "$listing"
    if [ "${#allow[@]}" -eq 0 ]; then
        info "BitLocker fixture: no installer ISO in /storage; nothing to eject"
        return 0
    fi
    expected=$(sha256sum "$SCRIPT_DIR/qmp-optical-media.py") || return 1
    expected=${expected%% *}
    # shellcheck disable=SC2086
    timeout 20 $DOCKER cp "$SCRIPT_DIR/qmp-optical-media.py" "$CONTAINER_NAME:/tmp/wootc-optical-media.py" || {
        infra_fail "BitLocker fixture: cannot copy the optical-media helper into the container"; return 1; }
    # The helper refuses media outside the allowlist and verifies the drive
    # reads empty afterwards. Its receipt is the only proof of the eject.
    # shellcheck disable=SC2016,SC2086 # The hash check runs inside the container.
    if ! timeout 30 $DOCKER exec "$CONTAINER_NAME" sh -c '
        observed=$(sha256sum /tmp/wootc-optical-media.py) || exit 1
        [ "${observed%% *}" = "$1" ] || exit 1
        shift
        exec python3 /tmp/wootc-optical-media.py --socket /run/shm/wootc-control/qmp.sock --timeout 15 "$@"
    ' sh "$expected" "${allow[@]}" > "$receipt"; then
        infra_fail "BitLocker fixture: could not eject the installer ISO; BitLocker refuses a TPM protector while it is attached (0x80310030)"
        return 1
    fi
    removed=$(python3 -c 'import json, sys
r = json.load(open(sys.argv[1]))
assert r.get("empty") is True and isinstance(r.get("removed"), list)
assert all(row.get("medium") is None for row in r["after"])
print(len(r["removed"]))' "$receipt" 2>/dev/null) || {
        infra_fail "BitLocker fixture: the optical-media receipt does not show an empty drive"; return 1; }
    pass "BitLocker fixture: installer ISO ejected ($removed medium removed; drive reads empty)"
}

# ── The GUI cell of the BitLocker axis (gui_install + bitlocker=on, #232) ──
# The OEM path (setup-wootc.ps1) makes an unencrypted volume for Linux when
# C: is encrypted. The GUI path never runs it, and the native shell offers
# only unencrypted volumes, so on this axis it had no storage to offer. This
# makes that volume the same way, before the shell starts, and records what
# the FDE assertion and the directive need:
#   GUI_BL_SEEN       "on" once C: is fully encrypted (the app refuses a C:
#                     that Windows is still encrypting)
#   GUI_STORAGE_ROOT  the new volume, e.g. E: (C: off this axis)
# The C: of this fixture has no recovery password until the activation after
# the deploy (bitlocker_prepare_fixture). A person's encrypted PC has one,
# and "Replace Windows" refuses without it, so it is added here, as the OEM
# path does (Export-WootcFixtureBitLockerKeyCore -EnsureProtector). The key
# itself never crosses QGA.
# shellcheck disable=SC2034 # Read by run-e2e.sh.
GUI_BL_SEEN=""
GUI_STORAGE_ROOT="C:"
GUI_STORAGE_GIB="${WOOTC_E2E_GUI_STORAGE_GIB:-64}"

gui_bitlocker_prepare_storage() {
    [ "${WOOTC_E2E_BITLOCKER:-off}" = on ] || return 0
    local deadline result out root clean=0
    step "BitLocker GUI cell: waiting for C: to be fully encrypted, then making a volume for Linux..."
    deadline=$(deadline_in 1800)
    while :; do
        if past_deadline "$deadline"; then
            infra_fail "BitLocker GUI cell: C: was not fully encrypted within 30 minutes"
            return 1
        fi
        # shellcheck disable=SC2016 # Literal PowerShell.
        if result=$(WOOTC_QGA_CALL_TIMEOUT=10 qga_powershell '$ErrorActionPreference="Stop"; . "C:\OEM\fixture-bitlocker-readiness.ps1"; Get-WootcFixtureBitLockerReadiness' 2>/dev/null); then
            result=$(printf '%s' "$result" | tr -d '\r')
            if [[ "$result" =~ ^bitlocker-fixture\ status=([A-Za-z]+)\ percentage=([0-9]{1,3})\ protection=(On|Off|Unknown)\ ready=(True|False)$ ]]; then
                info "$result"
                [ "${BASH_REMATCH[1]}" = FullyEncrypted ] && [ "${BASH_REMATCH[2]}" = 100 ] && [ "${BASH_REMATCH[3]}" != Unknown ] && break
            fi
        fi
        sleep 10
    done
    # shellcheck disable=SC2034 # Read by run-e2e.sh.
    GUI_BL_SEEN=on

    # shellcheck disable=SC2016 # Literal PowerShell.
    out=$(WOOTC_QGA_CALL_TIMEOUT=120 qga_powershell '$ErrorActionPreference = "Stop"
$has = { @((Get-BitLockerVolume -MountPoint "C:").KeyProtector | Where-Object { [string]$_.KeyProtectorType -eq "RecoveryPassword" }).Count -gt 0 }
if (-not (& $has)) {
    Add-BitLockerKeyProtector -MountPoint "C:" -RecoveryPasswordProtector -ErrorAction Stop -WarningAction SilentlyContinue -InformationAction SilentlyContinue *> $null
}
if (-not (& $has)) { throw "no recovery protector" }
"recovery-protector=present"' 2>/dev/null | tr -d '\r') || out=""
    if ! printf '%s\n' "$out" | grep -qx 'recovery-protector=present'; then
        infra_fail "BitLocker GUI cell: C: has no recovery password protector"
        return 1
    fi
    pass "BitLocker GUI cell: C: is fully encrypted and has a recovery password"

    # The volume for root.disk and the deployer's working space, after C:.
    # The room of "Replace Windows" goes between the two later. Same size
    # rule as setup-wootc.ps1: the Linux disk (30 GiB, gui-drive-directive.py)
    # plus about 23 GiB to unpack the image, with headroom.
    # shellcheck disable=SC2016 # Literal PowerShell.
    out=$(WOOTC_QGA_CALL_TIMEOUT=600 qga_powershell '$ErrorActionPreference = "Stop"
. "\\host.lan\Data\state-trust.ps1"
$need = [int64]'"$GUI_STORAGE_GIB"' * 1GB
$c = Get-Partition -DriveLetter C
$sup = Get-PartitionSupportedSize -DriveLetter C
$target = [int64]$c.Size - $need
if ($target -lt [int64]$sup.SizeMin) { throw "not enough room on C: for a volume for Linux" }
Resize-Partition -DriveLetter C -Size $target
$p = New-Partition -DiskNumber $c.DiskNumber -UseMaximumSize -AssignDriveLetter
Format-Volume -Partition $p -FileSystem NTFS -NewFileSystemLabel "wootc-data" -Confirm:$false | Out-Null
$root = [string]$p.DriveLetter + ":"
Set-Acl -LiteralPath ($root + [IO.Path]::DirectorySeparatorChar) -AclObject (New-WootcStateSecurity)
"storage-root=" + $root' 2>&1 | tr -d '\r') || true
    printf '%s\n' "$out" | sed 's/^/    storage: /' | tail -5
    root=$(printf '%s\n' "$out" | sed -n 's/^storage-root=\([A-Za-z]:\)$/\1/p' | tail -1)
    if [ -z "$root" ] || [ "$root" = "C:" ]; then
        infra_fail "BitLocker GUI cell: could not make an unencrypted volume for Linux"
        return 1
    fi

    # Device encryption encrypts new fixed volumes too: keep this one
    # decrypted, and require two clean readings in a row (setup-wootc.ps1).
    deadline=$(deadline_in 1800)
    while [ "$clean" -lt 2 ]; do
        if past_deadline "$deadline"; then
            infra_fail "BitLocker GUI cell: $root did not stay decrypted"
            return 1
        fi
        # shellcheck disable=SC2016 # Literal PowerShell.
        result=$(WOOTC_QGA_CALL_TIMEOUT=30 qga_powershell '$v = Get-BitLockerVolume -MountPoint "'"$root"'" -ErrorAction SilentlyContinue
if ((-not $v) -or ([string]$v.ProtectionStatus -eq "Off" -and [string]$v.VolumeStatus -eq "FullyDecrypted")) { "volume=clear" } else {
    try { Disable-BitLocker -MountPoint "'"$root"'" -ErrorAction SilentlyContinue | Out-Null } catch {}
    "volume=" + [string]$v.VolumeStatus + "/" + [string]$v.ProtectionStatus }' 2>/dev/null | tr -d '\r' | grep '^volume=' | tail -1) || result=""
        if [ "$result" = volume=clear ]; then
            clean=$((clean + 1))
        else
            clean=0
            [ -z "$result" ] || info "  $root: ${result#volume=}"
        fi
        sleep 10
    done
    GUI_STORAGE_ROOT="$root"
    export WOOTC_E2E_NATIVE_STORAGE="$root"
    pass "BitLocker GUI cell: Linux goes on the unencrypted volume $root (C: stays encrypted)"
    gui_storage_query_probe
}

# Diagnostic only: run the engine's storage query (app/native_storage_query.ps1,
# unpaired) in the guest and print its phases, exit code and rows. Nightly
# 49257556657 stopped with "StorageObservationFailure: Native configuration
# observation refused" on this cell, and the shell keeps the failing phase
# only in an accessibility property. The rows hold no secrets.
gui_storage_query_probe() {
    local script b64 out
    script="$SCRIPT_DIR/../../app/native_storage_query.ps1"
    [ -f "$script" ] || { info "storage query probe: script not found"; return 0; }
    b64=$(base64 -w0 < "$script")
    # shellcheck disable=SC2016 # Literal PowerShell.
    out=$(WOOTC_QGA_CALL_TIMEOUT=120 qga_powershell '$p = "C:\wootc-storage-query-probe.ps1"
[IO.File]::WriteAllBytes($p, [Convert]::FromBase64String("'"$b64"'"))
$sw = [Diagnostics.Stopwatch]::StartNew()
$o = & "$env:windir\System32\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -NonInteractive -ExecutionPolicy Bypass -File $p 2>&1
$rc = $LASTEXITCODE
Remove-Item -LiteralPath $p -Force -ErrorAction SilentlyContinue
"probe-exit=" + $rc + " ms=" + $sw.ElapsedMilliseconds
$o | ForEach-Object { "probe: " + [string]$_ }' 2>&1 | tr -d '\r') || true
    # Diagnostic only: never the verdict of the caller. Under pipefail a grep
    # that matched nothing ended nightly 49403148521 here.
    out=$(printf '%s\n' "$out" | grep -E '^(probe-exit=|probe: )' | grep -v 'storage-cost|' | tail -25 || true)
    if [ -n "$out" ]; then
        printf '%s\n' "$out" | sed 's/^/    storage-query: /'
    else
        info "storage query probe: no output from the guest"
    fi
    return 0
}

# PowerShell for the GUI staging script: the storage volume gets the same
# staged installer files as C:\wootc\install, since the engine reads them
# from the drive that holds Linux. The BitLocker cell also runs on the beta
# channel: the alpha channel installs nothing on a BitLocker PC (#34).
gui_storage_stage_ps() {
    [ "${WOOTC_E2E_BITLOCKER:-off}" = on ] || return 0
    printf '%s\n' '$storageRoot = "'"$GUI_STORAGE_ROOT"'"' \
        'if ($storageRoot -ne "C:") {' \
        '    Initialize-WootcStateDirectory -Path ($storageRoot + "\wootc")' \
        '    New-Item -ItemType Directory -Force -Path ($storageRoot + "\wootc\install") | Out-Null' \
        '    foreach ($f in Get-ChildItem -LiteralPath C:\wootc\install -File) { Copy-Item -LiteralPath $f.FullName -Destination ($storageRoot + "\wootc\install\" + $f.Name) -Force }' \
        '    Set-Content -LiteralPath ($storageRoot + "\wootc\channel.txt") -Value "beta" -Encoding ascii' \
        '}' \
        'Set-Content -LiteralPath C:\wootc\channel.txt -Value "beta" -Encoding ascii' \
        'Write-Output ("staged for storage " + $storageRoot + " on the beta channel")'
}
