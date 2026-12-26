# shellcheck shell=bash
# The engine-install lane (run-e2e.sh --engine-install, #212): the shipped
# command `wootc-engine.exe install --image REF [--signed-by OWNER/REPO]`
# moves the guest to a custom image. No shell runs in this lane: the engine of
# the installed package is started, not Wootc.Shell.exe.
#
#   1. a wrong signer and an unsigned image are refused, for their signature,
#      and a snapshot from just before each one shows that nothing changed;
#   2. the image installs with no --signed-by, so that the default signer rule
#      (withDefaultSigner, app/custom_image.go) is what runs;
#   3. Windows restarts and run-e2e.sh continues with the deployer monitor.
#
# engine-install-check.py gives the verdicts. Any failure ends the lane.
#
# Needs qga_powershell/qga_read, step/info/infra_fail/product_fail/
# product_pass, wootc_redact_fixture_password, gui-native.sh, migration.sh,
# gui_phase1_files_ps and gui_wait_handover, SCRIPT_DIR, ARTIFACT_DIR and
# IMAGE_REF.

# The signers of this lane are true only for this image.
ENGINE_INSTALL_IMAGE=ghcr.io/hanthor/bst-template-test:latest
ENGINE_INSTALL_OWNER=hanthor/bst-template-test
ENGINE_INSTALL_OTHER_SIGNER=tuna-os/bst-image-template
ENGINE_INSTALL_UNSIGNED_IMAGE=ghcr.io/hanthor/bst-template-test/live-iso:latest
# A run that skips one of these is red (RESULT_REQUIRED).
ENGINE_INSTALL_RESULTS=engine-install-package
ENGINE_INSTALL_RESULTS+=,engine-install-other-signer,engine-install-other-signer-unchanged
ENGINE_INSTALL_RESULTS+=,engine-install-unsigned,engine-install-unsigned-unchanged
ENGINE_INSTALL_RESULTS+=,engine-install-armed,engine-install-bundle
ENGINE_INSTALL_RESULTS+=,engine-install-require-bundle,engine-install-one-shot
# One for each picture of the VM screen (engine_install_picture).
ENGINE_INSTALL_RESULTS+=,engine-install-other-signer-refused-picture,engine-install-unsigned-refused-picture
ENGINE_INSTALL_RESULTS+=,engine-install-installed-picture,engine-install-first-linux-start-picture
# SYSTEM and Administrators only: the batch files hold the account's password.
ENGINE_INSTALL_GUEST='C:\ProgramData\wootc-e2e-engine'
ENGINE_INSTALL_CHECK_BUDGET="${ENGINE_INSTALL_CHECK_BUDGET:-600}"
# A refusal check without a verdict (a network answer) is tried again.
ENGINE_INSTALL_ATTEMPTS=3
ENGINE_INSTALL_RETRY_PAUSE="${ENGINE_INSTALL_RETRY_PAUSE:-30}"
# The image is downloaded on Windows, about 3.4 GiB.
ENGINE_INSTALL_BUDGET="${ENGINE_INSTALL_BUDGET:-2400}"
# The exit code of the last engine_install_run; empty when there was none.
ENGINE_INSTALL_RC=""

# Refuses, before any VM work, whatever would change what this lane proves.
engine_install_options_valid() {
    local why=""
    if [ "$GUI_INSTALL" != true ]; then why="needs --gui-install: it uses that path's staging"
    elif [ "$GUI_FRONTEND" != native ]; then why="needs the native frontend, not '$GUI_FRONTEND'"
    elif [ "$OFFLINE" = true ]; then why="cannot combine with --offline"
    elif [ "${RUN_PHASE3:-false}" = true ]; then why="cannot combine with --phase3"
    elif [ "$STANDARD_USER" = true ]; then why="cannot combine with --standard-user"
    elif [ "$MSIX_PACKAGE" = true ] || [ "${WOOTC_E2E_NATIVE_INSTALLER:-}" = msix ]; then why="cannot combine with --msix-package"
    elif [ "$REPLACE_WINDOWS" = true ]; then why="cannot combine with --replace-windows"
    elif [ "$REMOVE_WINDOWS" = true ]; then why="cannot combine with --remove-windows"
    elif [ "$MOK_MISS_FIRST" = true ]; then why="cannot combine with --mok-miss-first"
    elif [ -n "$FAULT_INJECT" ] || [ "$RECOVERY_CHECK" = true ]; then why="cannot combine with --fault-inject or --recovery-check"
    elif [ "${WOOTC_E2E_BITLOCKER:-off}" = on ]; then why="cannot combine with WOOTC_E2E_BITLOCKER=on"
    elif [ "${WOOTC_E2E_GUI_DOCUMENTS:-0}" = 1 ]; then why="cannot combine with the GUI Documents gate"
    elif [ "${WOOTC_E2E_NATIVE_PROOF:-0}" = 1 ]; then why="cannot combine with the native proof: no shell runs"
    elif [ "${WOOTC_E2E_WINDOWS_STYLE:-on}" = off ]; then why="cannot combine with WOOTC_E2E_WINDOWS_STYLE=off: it proves a choice of the shell"
    elif [ "$FIRMWARE_DB" = none ]; then why="cannot combine with WOOTC_E2E_FIRMWARE_DB=none"
    elif [ -n "${WOOTC_E2E_SNAPSHOT_OUT:-}" ]; then why="cannot prepare a base image"
    elif [ "$IMAGE_REF" != "$ENGINE_INSTALL_IMAGE" ]; then why="knows the signers of $ENGINE_INSTALL_IMAGE only, not of $IMAGE_REF"
    fi
    [ -n "$why" ] || return 0
    echo "[FAIL] --engine-install $why" >&2
    return 1
}

# Makes the EFI partition of answer file $1 $2 MiB and changes no other byte.
# Fails when the file does not have exactly one such partition with a size.
# For the lanes that need another size than the 512 MiB of autounattend.xml.
answer_esp_render() {
    python3 - "$1" "$2" <<'PY'
import re
import sys
path, size = sys.argv[1], sys.argv[2].encode()
with open(path, 'rb') as f:
    text = f.read()
text, count = re.subn(rb'(<Type>EFI</Type>\s*<Size>)\d+(</Size>)', rb'\g<1>' + size + rb'\g<2>', text)
if count != 1:
    sys.exit(f'{count} EFI partitions with a size, not 1')
with open(path, 'wb') as f:
    f.write(text)
PY
}

# The engine's arguments for image $1, one per line; $2 names a signer. The
# account and the disk size are the GUI lane's, which the later checks expect.
engine_install_args() {
    local image="$1" signer="${2:-}" disk
    disk=$(python3 "$SCRIPT_DIR/gui-drive-directive.py" --disk-gb "$image") || return 1
    printf '%s\n' install --image "$image" --username "$MIGRATION_LINUX_USER" \
        --password "$(migration_password)" --hostname "$MIGRATION_HOSTNAME" --disk-size "$disk"
    [ -z "$signer" ] || printf '%s\n' --signed-by "$signer"
}

engine_install_redact() {
    local text pw
    text=$(wootc_redact_fixture_password "$1")
    pw=$(migration_password)
    printf '%s' "${text//"$pw"/(removed)}"
}

# The launcher's environment. ENGINE_INSTALL_PRELOAD=true makes the engine
# download a catalog image, which the launcher switches off; a signed custom
# image is always downloaded.
engine_install_environment() {
    gui_native_launcher_environment
    [ "${ENGINE_INSTALL_PRELOAD:-false}" != true ] || printf '%s\n' 'set WOOTC_PRELOAD=1'
}

# PowerShell that starts <exe> of the installed package and returns at once.
# A scheduled task runs it as the signed-in person at the highest run level,
# as an elevated prompt does: the engine refuses an account that is not the
# signed-in one. $1 names the output files.
engine_install_run_ps() { # <name> <exe> <arg>...
    local name="$1" exe="$2" arg bundle_ps
    shift 2
    [[ "$name" =~ ^[a-z-]+$ ]] || return 1
    case "$exe" in wootc-engine.exe|tunaos-media-helper.exe) ;; *) return 1 ;; esac
    # The engine without a subcommand is the app, not the installer.
    [ "$#" -gt 0 ] || return 1
    # Nothing that cmd.exe or a PowerShell here-string would read.
    for arg in "$@"; do [[ "$arg" =~ ^[A-Za-z0-9._:/@=-]+$ ]] || return 1; done
    bundle_ps=$(gui_native_bundle_ps) || return 1
    cat <<PS
\$ErrorActionPreference = "Stop"
$bundle_ps
\$dir = "$ENGINE_INSTALL_GUEST"
if (-not (Test-Path -LiteralPath \$dir)) {
    \$acl = New-Object System.Security.AccessControl.DirectorySecurity
    \$acl.SetSecurityDescriptorSddlForm("O:BAG:BAD:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)")
    [IO.Directory]::CreateDirectory(\$dir, \$acl) | Out-Null
}
Remove-Item "\$dir\\$name.*" -Force -ErrorAction SilentlyContinue
@"
@echo off
$(engine_install_environment)
>"\$dir\\$name.out" 2>"\$dir\\$name.err" <NUL "\$bundle\\$exe" $*
>"\$dir\\$name.rc" echo rc=%ERRORLEVEL%
"@ | Set-Content -LiteralPath "\$dir\\$name.cmd" -Encoding ascii
\$who = (Get-CimInstance Win32_ComputerSystem).UserName -replace "^.*\\\\",""
if (-not \$who) { throw "no signed-in person" }
# In the past: only /Run starts it. schtasks writes a warning to stderr then.
\$start = (Get-Date).AddMinutes(-1).ToString('HH:mm')
\$made = cmd.exe /d /c "schtasks /Create /TN wootc-e2e-engine /SC ONCE /ST \$start /TR \$dir\\$name.cmd /RU \$who /IT /RL HIGHEST /F 2>&1"
if (\$LASTEXITCODE -ne 0) { throw "schtasks /Create failed: \$made" }
\$ran = cmd.exe /d /c "schtasks /Run /TN wootc-e2e-engine 2>&1"
if (\$LASTEXITCODE -ne 0) { throw "schtasks /Run failed: \$ran" }
Write-Output "engine-run-started: $name"
PS
}

# Any exit code ends the wait (gui_native_wait_rc).
engine_install_rc_verdict() {
    if [[ "${1//[$'\r\n']/}" =~ ^rc=-?[0-9]+$ ]]; then echo ok; else echo pending; fi
}

# The last non-empty line of <file base>.out, or of .err when .out has none:
# where the engine was. One line, no control characters, no password, at most
# 300 characters. A stream that could not be read says nothing about the
# engine, so it is named as unread and never as empty.
engine_install_last_line() { # <file base> [<unread streams>]
    local unread=" ${2:-} " stream line
    for stream in out err; do
        [[ "$unread" != *" $stream "* ]] || continue
        line=$(tr '\t\r' ' \n' < "$1.$stream" 2>/dev/null | tr -d '\000-\011\013-\037\177' \
            | grep -a '[^[:space:]]' | tail -n 1) || true
        [ -n "$line" ] || continue
        # Again: a control character can have split the password.
        line=$(engine_install_redact "$line")
        [ "${#line}" -le 300 ] || line="${line:0:297}..."
        if [ "$stream" = err ] && [[ "$unread" == *" out "* ]]; then
            printf 'its .out could not be read; the last line of its .err: %s' "$line"
        else
            printf 'the last line it printed: %s' "$line"
        fi
        return 0
    done
    case "$unread" in
        *" out err "*) printf 'its output could not be read' ;;
        *" out "*) printf 'its .out could not be read and its .err is empty' ;;
        *" err "*) printf 'its .out is empty and its .err could not be read' ;;
        *) printf 'the engine printed nothing' ;;
    esac
}

# PowerShell that reads, twice about 20 s apart, whether <process> runs and how
# large the download is, .part files included. A size is read through an open
# handle: the directory entry of a file that is being written can be stale.
engine_install_timeout_ps() { # <process>
    # shellcheck disable=SC2016 # Literal PowerShell.
    printf '$process = "%s"\n' "$1"
    cat <<'PS'
$blobs = "C:\wootc\bundle\oci\blobs\sha256"
foreach ($reading in 1, 2) {
    if ($reading -eq 2) { Start-Sleep -Seconds 20 }
    $running = "unknown"
    try { $running = @(Get-Process -ErrorAction Stop | Where-Object { $_.ProcessName -eq $process }).Count } catch { }
    $count = 0
    $bytes = [long]0
    # Files whose size is the directory entry's, which can be stale.
    $stale = 0
    $state = "absent"
    try {
        if (Test-Path -LiteralPath $blobs -ErrorAction Stop) {
            foreach ($file in @(Get-ChildItem -LiteralPath $blobs -File -Force -ErrorAction Stop)) {
                $count++
                try {
                    $s = [IO.File]::Open($file.FullName, "Open", "Read", "ReadWrite, Delete")
                    try { $bytes += $s.Length } finally { $s.Dispose() }
                } catch { $bytes += $file.Length; $stale++ }
            }
            $state = "read"
        }
    } catch { $state = "unreadable"; $count = $bytes = $stale = "unknown" }
    Write-Output "engine-timeout reading=$reading time=$(Get-Date -Format HH:mm:ss) engine-processes=$running blob-dir=$state blob-files=$count blob-bytes=$bytes blob-sizes-stale=$stale"
}
PS
}

# Best effort, after a command without an exit code: tells a slow download from
# one that stands still. It never records a result.
engine_install_timeout_reading() { # <host file> <exe>
    local out read=true
    out=$(WOOTC_QGA_CALL_TIMEOUT=90 qga_powershell "$(engine_install_timeout_ps "${2%.exe}")" 2>/dev/null) || read=false
    out=${out//$'\r'/}
    # A failed call can still have returned the first reading.
    if [ "$read" = false ] || [ -z "$out" ]; then
        out="${out:+$out$'\n'}engine-timeout: the guest could not be read"
    fi
    engine_install_redact "$out" > "$1" || return 0
    printf '\n' >> "$1"
    # The engine's last line above can be without its newline.
    printf '\n'
    sed 's/^/    /' "$1"
}

# Starts <exe> and waits in short reads: the guest agent cannot hold a long
# call. Keeps <name>.out and .err in the artifacts and sets ENGINE_INSTALL_RC.
engine_install_run() { # <name> <budget> <exe> <arg>...
    local name="$1" budget="$2" exe="$3" dir="$ARTIFACT_DIR/engine-install" script out raw stream unread=""
    shift 2
    ENGINE_INSTALL_RC=""
    mkdir -p "$dir"
    engine_install_redact "$exe $*" > "$dir/$name.args.txt"
    script=$(engine_install_run_ps "$name" "$@") || { infra_fail "Engine install: unsafe command for $name"; return 1; }
    info "$(engine_install_redact "  $name: $*")"
    out=$(qga_powershell "$script" 2>&1) || true
    if ! printf '%s\n' "${out//$'\r'/}" | grep -qx "engine-run-started: $name"; then
        engine_install_redact "$out" | sed 's/^/    engine: /'
        infra_fail "Engine install: $name did not start in the guest"
        return 1
    fi
    if raw=$(gui_native_wait_rc "$ENGINE_INSTALL_GUEST\\$name.rc" "$budget" engine_install_rc_verdict); then
        ENGINE_INSTALL_RC="${raw#rc=}"
    fi
    # The engine prints one line for each step of the download: keep the end.
    for stream in out err; do
        if [ "$stream" = out ] && [ "$1" = tunaos-media-helper.exe ]; then
            out=$(qga_read "$ENGINE_INSTALL_GUEST\\$name.out" 2>/dev/null) || unread+=" $stream"
        else
            out=$(qga_powershell "Get-Content -LiteralPath '$ENGINE_INSTALL_GUEST\\$name.$stream' -Tail 100 -Encoding UTF8 -ErrorAction SilentlyContinue" 2>/dev/null) || unread+=" $stream"
        fi
        engine_install_redact "${out//$'\r'/}" > "$dir/$name.$stream"
        tail -n 8 "$dir/$name.$stream" | sed "s/^/    $name.$stream: /"
        [[ "$unread " != *" $stream "* ]] || echo "    $name.$stream: could not be read"
    done
    # While the engine may still run.
    if [ -z "$ENGINE_INSTALL_RC" ]; then
        engine_install_timeout_reading "$dir/$name.timeout.txt" "$exe" || true
        # In the artifact, an unread stream is an empty file.
        for stream in $unread; do
            echo "engine-timeout: $name.$stream could not be read" >> "$dir/$name.timeout.txt" || true
        done
    fi
    # The batch file holds the password. The task is not needed again.
    qga_powershell "cmd.exe /d /c 'schtasks /Delete /TN wootc-e2e-engine /F >NUL 2>&1'; Remove-Item -LiteralPath '$ENGINE_INSTALL_GUEST\\$name.cmd' -Force -ErrorAction SilentlyContinue" >/dev/null 2>&1 || true
    if [ -z "$ENGINE_INSTALL_RC" ]; then
        infra_fail "Engine install: $name gave no exit code within $budget s; $(engine_install_last_line "$dir/$name" "$unread")"
        return 1
    fi
    info "  $name: exit $ENGINE_INSTALL_RC"
}

# PowerShell that sets $espRoot to the ESP of the Windows disk; the script
# must end with engine_install_esp_release_ps. mountvol fails when the ESP has a
# letter already, so an existing one is used.
engine_install_esp_ps() {
    cat <<'PS'
$disk = (Get-Partition -DriveLetter C).DiskNumber
$esp = Get-Partition -DiskNumber $disk | Where-Object { $_.GptType -eq "{c12a7328-f81f-11d2-ba4b-00a0c93ec93b}" } | Select-Object -First 1
if (-not $esp) { throw "no ESP on the Windows disk" }
$espRoot = @($esp.AccessPaths) | Where-Object { $_ -match "^[A-Za-z]:.$" } | Select-Object -First 1
$espMounted = ""
if (-not $espRoot) {
    $used = @([IO.DriveInfo]::GetDrives() | ForEach-Object { $_.Name.Substring(0, 1) })
    $espMounted = @("S","T","U","V","W","Q") | Where-Object { $used -notcontains $_ } | Select-Object -First 1
    mountvol.exe "${espMounted}:" /S | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "mountvol could not mount the ESP" }
    $espRoot = "${espMounted}:" + [IO.Path]::DirectorySeparatorChar
}
try {
PS
}

engine_install_esp_release_ps() {
    # shellcheck disable=SC2016 # Literal PowerShell.
    printf '%s\n' '} finally { if ($espMounted) { mountvol.exe "${espMounted}:" /D | Out-Null } }'
}

# PowerShell that lists what a refused install must not touch: root.disk and
# the staged bundle on each fixed drive, every file on the ESP, the firmware
# entries and the boot manager. Windows itself writes "System Volume
# Information" on a mounted ESP, and it holds its BCD open, so those files
# are left out or listed without a digest. bcdedit shows what the BCD says.
engine_install_snapshot_ps() {
    cat <<'PS'
$ErrorActionPreference = "Stop"
Write-Output "snapshot-begin"
foreach ($d in @(Get-CimInstance Win32_LogicalDisk -Filter "DriveType=3")) {
    $root = $d.DeviceID + "\wootc"
    foreach ($n in "root.disk", "root.vhdx") {
        $p = "$root\disks\$n"
        if (Test-Path -LiteralPath $p) { Write-Output "root-disk $p" }
    }
    $b = $d.DeviceID + "\wootc\bundle"
    if (Test-Path -LiteralPath $b) {
        Write-Output "bundle $b"
        Get-ChildItem -LiteralPath $b -Recurse -Force | ForEach-Object { $p = $_.FullName; $l = $_.Length; Write-Output "bundle $p $l" }
    }
}
PS
    engine_install_esp_ps
    cat <<'PS'
    $sha = [Security.Cryptography.SHA256]::Create()
    $files = foreach ($top in [IO.Directory]::GetFileSystemEntries($espRoot)) {
        if ((Split-Path -Leaf $top) -eq "System Volume Information") { continue }
        if ([IO.Directory]::Exists($top)) {
            [IO.Directory]::GetFiles($top, "*", [IO.SearchOption]::AllDirectories)
        } else { $top }
    }
    foreach ($f in @($files | Sort-Object)) {
        $rel = $f.Substring($espRoot.Length)
        $digest = "-"
        if ($rel -notlike "EFI\Microsoft\*") {
            $s = [IO.File]::OpenRead($f)
            try { $digest = [BitConverter]::ToString($sha.ComputeHash($s)).Replace("-", "").ToLowerInvariant() } finally { $s.Dispose() }
        }
        Write-Output "esp $rel $digest"
    }
PS
    engine_install_esp_release_ps
    cat <<'PS'
$out = bcdedit /enum firmware
if ($LASTEXITCODE -ne 0) { throw "bcdedit could not list the firmware entries" }
$out | Where-Object { $_ } | ForEach-Object { Write-Output "firmware $_" }
$out = bcdedit /enum "{bootmgr}"
if ($LASTEXITCODE -ne 0) { throw "bcdedit could not read the boot manager" }
$out | Where-Object { $_ } | ForEach-Object { Write-Output "bootmgr $_" }
Write-Output "snapshot-complete"
PS
}

engine_install_snapshot() { # <host file>
    # An unreadable snapshot has no snapshot-complete; the comparison refuses it.
    WOOTC_QGA_CALL_TIMEOUT=120 qga_powershell "$(engine_install_snapshot_ps)" > "$1" 2> "$1.stderr" || true
}

# The engine's own record of a refusal, to <host file>.
engine_install_read_state() { # <host file>
    local raw
    raw=$(qga_read 'C:\wootc\state.json' 2>/dev/null) || raw=""
    engine_install_redact "$raw" > "$1"
}

# Records verdict $1 (engine-install-check.py) of assertion $2.
engine_install_verdict() { # <code> <assertion> <message>
    case "$1" in
        0) product_pass "$2" "$3" ;;
        3) product_fail "$2: $3"; return 1 ;;
        *) infra_fail "$2: $3"; return 1 ;;
    esac
}

# Prints what a failed check saw, and records its verdict.
engine_install_record() { # <code> <check output> <assertion> <what holds>
    local rc="$1" out="$2" assertion="$3" what="$4"
    [ "$rc" -eq 0 ] || printf '%s\n' "$out" | head -n 40 | sed 's/^/    check: /'
    engine_install_verdict "$rc" "$assertion" "$what ($(printf '%s' "$out" | head -n 1))"
}

engine_install_check() { # <assertion> <what holds> <check arg>...
    local assertion="$1" what="$2" out rc=0
    shift 2
    out=$(python3 "$SCRIPT_DIR/engine-install-check.py" "$@") || rc=$?
    engine_install_record "$rc" "$out" "$assertion" "$what"
}

# A picture of the VM screen for the lane's small artifact. vm_screendump never
# fails a run, so this says whether the capture exists: a PNG, or the PPM that
# vm_screendump leaves when this host has no ffmpeg, with the header of its
# format. A run without it is red (<name>-picture is in ENGINE_INSTALL_RESULTS).
# It does not stop the lane. It does not say that anyone has opened the picture.
engine_install_picture() { # <name>
    local name="$1" file head
    # Wakes a sleeping display; the unit tests stub only vm_screendump.
    if declare -F demo_sendkeys > /dev/null 2>&1; then
        demo_sendkeys shift || true
        sleep 2
    fi
    vm_screendump "$name"
    for file in "$ARTIFACT_DIR/$name.png" "$ARTIFACT_DIR/$name.ppm"; do
        [ -s "$file" ] || continue
        head=$(head -c 8 "$file" | od -An -tx1 | tr -d ' \n')
        case "$file:$head" in
            *.png:89504e470d0a1a0a | *.ppm:5036*)
                product_pass "$name-picture" "Engine install: the picture $(basename "$file") of the VM screen was captured"
                return 0 ;;
        esac
    done
    infra_fail "Engine install: no picture of the VM screen was captured as $name.png or $name.ppm"
    return 0
}

# One refusal: install <image> with <signer>, ask the helper for the same
# pair, and compare the PC with a snapshot from just before. Exit 4 of the
# check (no verdict) repeats both commands; exit 3 (wrong) never does. The two
# snapshots enclose every attempt.
engine_install_refusal() { # <reason> <image> <signer>
    local reason="$1" image="$2" signer="$3" dir="$ARTIFACT_DIR/engine-install" engine_rc helper_rc
    local attempt=1 rc out
    local -a args
    step "Engine install: $image signed by $signer must be refused ($reason)..."
    mapfile -t args < <(engine_install_args "$image" "$signer")
    engine_install_snapshot "$dir/$reason.before"
    while :; do
        qga_powershell 'Remove-Item -LiteralPath C:\wootc\state.json -Force -ErrorAction SilentlyContinue' >/dev/null 2>&1 || true
        engine_install_run "$reason" "$ENGINE_INSTALL_CHECK_BUDGET" wootc-engine.exe "${args[@]}" || return 1
        engine_rc="$ENGINE_INSTALL_RC"
        engine_install_read_state "$dir/$reason.state.json"
        engine_install_run "$reason-check" "$ENGINE_INSTALL_CHECK_BUDGET" tunaos-media-helper.exe \
            check-image --image "$image" --signed-by "$signer" || return 1
        helper_rc="$ENGINE_INSTALL_RC"
        rc=0
        out=$(python3 "$SCRIPT_DIR/engine-install-check.py" refusal "$reason" "$engine_rc" "$helper_rc" \
            "$dir/$reason-check.out" "$dir/$reason.state.json") || rc=$?
        if [ "$rc" -ne 4 ] || [ "$attempt" -ge "$ENGINE_INSTALL_ATTEMPTS" ]; then break; fi
        warn "Engine install: $reason, attempt $attempt of $ENGINE_INSTALL_ATTEMPTS gave no verdict (${out%%$'\n'*}); trying again"
        attempt=$((attempt + 1))
        sleep "$ENGINE_INSTALL_RETRY_PAUSE"
    done
    engine_install_snapshot "$dir/$reason.after"
    engine_install_picture "engine-install-$reason-refused"
    engine_install_record "$rc" "$out" "engine-install-$reason" \
        "wootc-engine.exe install refused $image for signer $signer" || return 1
    engine_install_check "engine-install-$reason-unchanged" \
        "after the refusal: no root.disk, bundle, ESP file or boot entry is new" \
        unchanged "$dir/$reason.before" "$dir/$reason.after"
}

# The helper that the engine runs is the one beside it: it must be the file
# that the package installed.
engine_install_package_check() {
    local out bundle_ps
    bundle_ps=$(gui_native_bundle_ps) || return 1
    # shellcheck disable=SC2016 # Literal PowerShell.
    out=$(qga_powershell '$ErrorActionPreference = "Stop"
'"$bundle_ps"'
$m = Get-Content -LiteralPath (Join-Path $bundle "native-package.json") -Raw | ConvertFrom-Json
foreach ($f in "wootc-engine.exe","tunaos-media-helper.exe") {
    $h = (Get-FileHash -LiteralPath (Join-Path $bundle $f) -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($h -ne $m.files.$f) { throw "$f is not the file of the package" }
}
Write-Output "engine-package: $bundle"' 2>&1 | tr -d '\r') || true
    if ! printf '%s\n' "$out" | grep -q '^engine-package: '; then
        printf '%s\n' "$out" | sed 's/^/    engine: /'
        product_fail "engine-install-package: the installed package does not hold its engine and its media helper"
        return 1
    fi
    product_pass engine-install-package "The package installed wootc-engine.exe and tunaos-media-helper.exe together: ${out#*engine-package: }"
}

# The files of Phase 1 (gui_phase1_files_ps), and the beta channel: the alpha
# channel, the default, refuses each custom image.
engine_install_stage() {
    local out
    # shellcheck disable=SC2016 # Literal PowerShell.
    out=$(qga_powershell '$ErrorActionPreference = "Stop"
'"$(gui_phase1_files_ps)"'
Set-Content -LiteralPath C:\wootc\channel.txt -Value "beta" -Encoding ascii
powercfg.exe /change monitor-timeout-ac 0 | Out-Null
powercfg.exe /change standby-timeout-ac 0 | Out-Null
Write-Output "engine-install-staged"' 2>&1 | tr -d '\r') || true
    printf '%s\n' "$out" | grep -qx engine-install-staged && return 0
    printf '%s\n' "$out" | sed 's/^/    stage: /'
    infra_fail "Engine install: the boot files could not be staged in the guest"
    return 1
}

# What the engine staged: bundle.json, the deployer's menu and the one-shot.
engine_install_staged_evidence() { # <host directory>
    qga_read 'C:\wootc\bundle\bundle.json' > "$1/bundle.json" 2>/dev/null || true
    # shellcheck disable=SC2016 # Literal PowerShell.
    WOOTC_QGA_CALL_TIMEOUT=120 qga_powershell '$ErrorActionPreference = "Stop"
'"$(engine_install_esp_ps)"'
[IO.File]::ReadAllText((Join-Path $espRoot "EFI\fedora\grub.cfg"))
'"$(engine_install_esp_release_ps)" > "$1/grub.cfg" 2>/dev/null || true
    # shellcheck disable=SC2016 # Literal PowerShell.
    qga_powershell '$g = (Get-Content -LiteralPath C:\wootc\install\bcd-guid.txt -Raw).Trim()
Write-Output "entry=$g"
bcdedit /enum "{fwbootmgr}"' 2>/dev/null | tr -d '\r' > "$1/one-shot.txt" || true
}

# The engine's own reason for a failed install, for the failure message: one
# line, no password, at most 600 characters. <state fresh> is false when the
# state.json of an earlier refusal may still be there.
engine_install_failure_reason() { # <state fresh>
    local dir="$ARTIFACT_DIR/engine-install" state="" reason
    if [ "$1" = true ]; then
        engine_install_read_state "$dir/install.state.json"
        state=$(engine_install_redact "$(cat "$dir/install.state.json")")
    fi
    printf '%s\n' "$state" > "$dir/install.state.json"
    reason=$(python3 "$SCRIPT_DIR/engine-install-check.py" failure-reason "$dir/install.state.json" "$dir/install.err") \
        || reason="its reason could not be read"
    # Again, now that the JSON is decoded, and before the cut.
    reason=$(engine_install_redact "$reason")
    [ "${#reason}" -le 600 ] || reason="${reason:0:597}..."
    printf '%s' "$reason"
}

engine_install_right_signer() {
    local dir="$ARTIFACT_DIR/engine-install" failed=0 out state_fresh=false
    local -a args
    step "Engine install: $IMAGE_REF with no --signed-by (the default signer rule)..."
    mapfile -t args < <(engine_install_args "$IMAGE_REF")
    # The refusal before this one left its state.json.
    out=$(qga_powershell 'Remove-Item -LiteralPath C:\wootc\state.json -Force -ErrorAction SilentlyContinue
if (-not (Test-Path -LiteralPath C:\wootc\state.json)) { Write-Output "state-removed" }' 2>/dev/null | tr -d '\r') || true
    if printf '%s\n' "$out" | grep -qx state-removed; then state_fresh=true; fi
    engine_install_run install "$ENGINE_INSTALL_BUDGET" wootc-engine.exe "${args[@]}" || return 1
    if [ "$ENGINE_INSTALL_RC" != 0 ]; then
        product_fail "engine-install-armed: wootc-engine.exe install of $IMAGE_REF exited $ENGINE_INSTALL_RC: $(engine_install_failure_reason "$state_fresh")"
        return 1
    fi
    product_pass engine-install-armed "wootc-engine.exe install of $IMAGE_REF exited 0 with the default signer"
    engine_install_read_state "$dir/install.state.json"
    engine_install_picture engine-install-installed
    engine_install_staged_evidence "$dir"
    engine_install_check engine-install-bundle "bundle.json names the image, its digest and its signer" \
        bundle "$dir/bundle.json" "$IMAGE_REF" "$ENGINE_INSTALL_OWNER" || failed=1
    engine_install_check engine-install-require-bundle "the deployer installs only the checked bundle" \
        cmdline "$dir/grub.cfg" "$IMAGE_REF" || failed=1
    engine_install_check engine-install-one-shot "the next start is the deployer, once" \
        one-shot "$dir/one-shot.txt" || failed=1
    return "$failed"
}

# One restart request, never repeated. qga_restart_windows (qga-transport.sh)
# does not fit: it waits for a new Windows boot, and the deployer starts next.
engine_install_restart() {
    local out
    # shellcheck disable=SC2016 # Literal PowerShell.
    out=$(qga_powershell '$ErrorActionPreference = "Stop"
cmd.exe /d /c "shutdown.exe /a >NUL 2>&1"
shutdown.exe /r /t 1 /f
if ($LASTEXITCODE -ne 0) { throw "Windows restart request refused" }
Write-Output "windows-restart-requested"' 2>/dev/null | tr -d '\r\n') || true
    [ "$out" = windows-restart-requested ] && return 0
    infra_fail "Engine install: Windows did not acknowledge the restart request"
    return 1
}

# From the installed package to the restart into the deployer.
engine_install_arm() {
    mkdir -p "$ARTIFACT_DIR/engine-install"
    engine_install_package_check || return 1
    engine_install_stage || return 1
    engine_install_refusal other-signer "$IMAGE_REF" "$ENGINE_INSTALL_OTHER_SIGNER" || return 1
    engine_install_refusal unsigned "$ENGINE_INSTALL_UNSIGNED_IMAGE" "$ENGINE_INSTALL_OWNER" || return 1
    engine_install_right_signer || return 1
    # The command line collects no Windows look and was given no apps.
    if [ -s "$MIGRATION_EXPECTED" ]; then
        python3 "$SCRIPT_DIR/gui-drive-directive.py" --manifest engine >> "$MIGRATION_EXPECTED" \
            || { infra_fail "Could not record this run's choices in the migration manifest"; return 1; }
    fi
    migration_seed_wifi C: || warn "Migration Wi-Fi profiles were not staged"
    migration_record_windows_handoff C:
    step "Restarting Windows into the deployer..."
    engine_install_restart || return 1
    gui_wait_handover 600 || return 1
    info "Handover after the engine install: $WOOTC_GUI_HANDOVER_OBSERVATION; the deployer monitor must establish the boot"
}
