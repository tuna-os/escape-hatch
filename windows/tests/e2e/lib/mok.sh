#!/usr/bin/env bash
# Source-only helpers for the Phase-2 MokManager driver in run-e2e.sh.

# Succeeds only when the serial span since a MISSED MokManager countdown shows
# the untrusted kernel being refused by GRUB and nothing starting after it.
# MokManager deletes the enrollment request when its countdown runs out, so
# this is a terminal state for the run: Phase 2 cannot boot until someone
# queues the key again from Linux. Run 38755153727 (bazzite:stable): GRUB
# printed "bad shim signature" (wrapped across two serial lines, hence the
# "bad shim" match) and parked at its menu; run 38776066218 reset from there
# and MokManager never came back.
mok_missed_boot_refused() {
    local span="${1:-}"
    printf '%s\n' "$span" | grep -aq 'bad shim' || return 1
    # Anything that started after the refusal — a kernel, or Windows with its
    # NTFS volumes — is a different boot; never reset on top of it.
    local after
    after=$(printf '%s\n' "$span" | awk '/bad shim/{seen=1} seen')
    if printf '%s\n' "$after" | grep -aqE 'Linux version [0-9]|EFI stub:|starting Boot'; then
        return 1
    fi
    return 0
}

# Prints the catalog's mokEnroll value for <image-ref> (empty when the image
# needs no enrollment, is absent, or the catalog cannot be read). This is the
# field the app's imageNeedsMok reads to put wootc.mok=enroll on the deployer
# cmdline, so the script path (setup-wootc.ps1) asks for enrollment for
# exactly the images the GUI path does. Keyed on the catalog, never on an
# image or brand name: run 39886118219 (bluefin:stable) showed a non-bazzite
# image needing the key too.
mok_catalog_enroll() {  # <catalog.json> <image-ref>
    local catalog="$1" ref="$2"
    [ -r "$catalog" ] || return 0
    "${PYTHON_BIN:-python3}" -I -c '
import json, sys
try:
    entries = json.load(open(sys.argv[1]))
except Exception:
    sys.exit(0)
for entry in entries if isinstance(entries, list) else []:
    if isinstance(entry, dict) and entry.get("imageRef") == sys.argv[2]:
        print(entry.get("mokEnroll") or "")
        break
' "$catalog" "$ref" 2>/dev/null || true
}

# True when <span> shows the firmware handing over to Windows Boot Manager.
# MokManager's post-enroll reboot follows the firmware default (Windows), and
# the harness re-arms Phase 2 when it sees that. Either BdsDxe line counts:
# 'loading' precedes 'starting', so a snapshot that cuts one of the two lines
# in half still leaves the other whole. Callers pass the WHOLE span since the
# sequence began, not one poll's delta (run 49797532407: sequence driven,
# Windows booted, the re-arm never fired, ten idle minutes to timeout). The
# span goes to grep through a here-string, never `printf | grep -q`, which
# under pipefail can report a match as a failure once grep exits early.
mok_windows_return_seen() {
    grep -aqE '(loading|starting) Boot[0-9A-Fa-f]* "Windows Boot Manager"' <<<"${1:-}"
}

# ── Deliberate missed countdown (#286) ──────────────────────────────────────
# --mok-miss-first (WOOTC_E2E_MOK_MISS_FIRST=1) lets the FIRST MokManager
# countdown run out, as a person who looks away does. The product must then
# recover with no technical step: GRUB refuses the kernel and starts Windows
# by itself, the app opens at logon and says the blue screen timed out,
# Continue writes the key request again, and the blue screen comes back. The
# driver then enrols as usual and Phase 2 must boot. Only an image whose
# KERNEL needs the key (bazzite) can show the refusal: bluefin and aurora
# boot a Fedora-signed kernel (run 39886118219), so a miss there boots Linux
# without the key and never returns to Windows. On those the Linux helper
# (wootc-mok-rearm) asks for the key again; see mok_linux_rearm_check.
MOK_MISS_FIRST="${MOK_MISS_FIRST:-false}"
MOK_DELIBERATE_MISS=false   # the first countdown was left to run out
MOK_DELIBERATE_MISS_AT=0
# shellcheck disable=SC2034 # read by run-e2e.sh for the serial span
MOK_DELIBERATE_MISS_BYTE=0
MOK_MISS_RESHOWN=false      # MokManager appeared again after Continue
MOK_MISS_LINUX=false        # Linux started after the missed countdown
MOK_ENROLLED_BOOT_PROOF=""  # proof-of-life lines from the enrolled boot's journal
# Positive evidence that Phase 2 really booted (run-e2e.sh Step 9 HARD GATE).
# shellcheck disable=SC2034 # run-e2e.sh reads it
PHASE2_PROOF_RE="wootc: attached dynamic VHDX|host NTFS mounted via|wootc-host-bind|Reached target (multi-user|graphical)"

# mok_miss_sighting <now> <byte>: called on every MokManager sighting.
# Returns 0 when the harness must NOT answer this sighting (it lets the
# countdown run out, or it is a redraw of the countdown it already let go),
# and 1 when the usual driver answers it.
mok_miss_sighting() {
    local now="$1" byte="$2"
    [ "$MOK_MISS_FIRST" = true ] || return 1
    if [ "$MOK_DELIBERATE_MISS" = false ]; then
        MOK_DELIBERATE_MISS=true
        MOK_DELIBERATE_MISS_AT=$now
        # shellcheck disable=SC2034 # read by run-e2e.sh
        MOK_DELIBERATE_MISS_BYTE=$byte
        info "MokManager sighted: letting its countdown run out on purpose (--mok-miss-first)"
        return 0
    fi
    # The countdown is 10 s; its redraws can repeat the marker. A request
    # written again by Continue appears only after a Windows boot.
    if [ $((now - MOK_DELIBERATE_MISS_AT)) -lt 60 ]; then
        return 0
    fi
    if [ "$MOK_MISS_RESHOWN" = false ]; then
        MOK_MISS_RESHOWN=true
        product_pass mok-miss-reshown "After the missed countdown, Continue in Windows brought the blue MokManager screen back"
    fi
    return 1
}

# mok_miss_consuming: true while the screens of the deliberately missed
# countdown are on (MokManager, GRUB's refusal, the start of Windows), until
# Windows answers and mok_continue_phase2 takes over. The wait loop then
# consumes the serial instead of reading it, as it does after a driven
# sequence: MokManager paints its screen as one long line of cursor moves
# (4265 bytes with no newline in run 50117952707), which overflows the phase
# observer's 4096-byte carry and failed that run ("Could not read serial
# output"). The miss checks read the capture directly, from the miss byte.
mok_miss_consuming() {
    [ "$MOK_DELIBERATE_MISS" = true ] && [ "${MOK_REARM_WANTED:-false}" = true ] && [ "$MOK_MISS_RESHOWN" = false ]
}

# mok_marker_in_span <file> <from> <to> <marker>: true when <marker> is in
# the serial bytes from <from> to <to>, or starts in the last bytes before
# <from> and ends after it: a prompt split by a poll edge still counts. A
# marker that ends at or before <from> was already read, so it never counts
# twice. The bytes go into a variable, not into `grep -q`: under pipefail,
# grep -q stopping early fails the pipe with SIGPIPE on a match.
mok_marker_in_span() {
    local file="$1" from="$2" to="$3" marker="$4" start span LC_ALL=C
    [[ "$from" =~ ^[0-9]+$ && "$to" =~ ^[0-9]+$ ]] || return 1
    start=$((from - ${#marker} + 1))
    [ "$start" -ge 0 ] || start=0
    [ "$to" -gt "$start" ] || return 1
    span=$(dd if="$file" bs=64K iflag=skip_bytes,count_bytes skip="$start" count="$((to - start))" status=none 2>/dev/null | tr -d '\000') || return 1
    [[ "$span" == *"$marker"* ]]
}

# mok_miss_fresh <json> <field>: with --mok-miss-first, true only when the
# file's <field> time is not older than the last MokManager screen
# (MOK_SEQ_DONE_AT). Without the option, always true. QGA answers before the
# startup task runs, and the file from the boot before the screen also says
# "Continue": run 50137263226 judged the miss on a 17 s older observation.
mok_miss_fresh() {
    local at
    [ "$MOK_DELIBERATE_MISS" = true ] || return 0
    at=$(mok_json_field "$1" "$2")
    [ -n "$at" ] || return 1
    at=$(date -u -d "$at" +%s 2>/dev/null) || return 1
    [ "$at" -ge "${MOK_SEQ_DONE_AT:-0}" ]
}

# mok_json_field <json> <field>: prints the value, or nothing.
mok_json_field() {
    "${PYTHON_BIN:-python3}" -I -c '
import json, sys
try:
    v = json.loads(sys.argv[1]).get(sys.argv[2])
except Exception:
    sys.exit(0)
print(str(v).lower() if isinstance(v, bool) else ("" if v is None else v))
' "$1" "$2" 2>/dev/null || true
}

# mok_verdict_diagnose <storage-root> <continue-number>: why no startup verdict
# was read (#223). Read-only, best effort, about two minutes at most. Saves
# the facts, puts them on one line in MOK_VERDICT_DIAGNOSIS, and succeeds only
# when Windows answers the identity probe.
mok_verdict_diagnose() {
    local root="$1" out="$ARTIFACT_DIR/mok-continue-verdict-diagnosis-$2.txt" facts="" answers=false rc=0
    for _ in 1 2 3; do
        if qga_windows_probe; then answers=true; break; fi
        sleep 5
    done
    if [ "$answers" = true ]; then
        # shellcheck disable=SC2016 # PowerShell variables are literal.
        facts=$(WOOTC_QGA_CALL_TIMEOUT=60 qga_powershell '$install = "'"$root"'\wootc\install"
foreach ($name in "recovery-verdict.json", "armed.json") {
    $found = "absent"
    if (Test-Path -LiteralPath "$install\$name") { $found = "present" }
    Write-Output "$name=$found"
}
try {
    $stream = [System.IO.File]::Open("$install\armed.json", "Open", "Read", "ReadWrite")
    try {
        $head = New-Object byte[] 3
        $count = $stream.Read($head, 0, 3)
    } finally { $stream.Dispose() }
    $bom = [System.BitConverter]::ToString($head, 0, $count) -eq "EF-BB-BF"
    Write-Output "armed.json-bom=$bom"
} catch { Write-Output "armed.json-bom=unknown" }
try {
    $task = Get-ScheduledTask -TaskName "wootc-recovery" -ErrorAction Stop | Get-ScheduledTaskInfo -ErrorAction Stop
    Write-Output "LastTaskResult=$($task.LastTaskResult)"
    $ran = "never"
    if ($task.LastRunTime) { $ran = $task.LastRunTime.ToUniversalTime().ToString("s") + "Z" }
    Write-Output "LastRunTime=$ran"
} catch { Write-Output "wootc-recovery-task=unreadable" }' 2>&1) || rc=$?
        [ "$rc" -eq 0 ] || facts+=$'\n'"facts incomplete (exit $rc)"
    fi
    facts=$(printf 'windows-answers=%s\n%s\n' "$answers" "$facts" | tr -d '\r' | sed '/^[[:space:]]*$/d') || true
    { printf '%s\n' "$facts" > "$out"; } 2>/dev/null || true
    MOK_VERDICT_DIAGNOSIS="${facts//$'\n'/; }"
    MOK_VERDICT_DIAGNOSIS="${MOK_VERDICT_DIAGNOSIS:0:400}"
    [ "$answers" = true ]
}

# mok_judge_verdict <verdict> <storage-root> <continue-number>: records
# whether the startup verdict offers Continue. No verdict from a Windows that
# does not answer says nothing about the product.
mok_judge_verdict() {
    local verdict="$1" got
    if grep -q '"canContinue"[[:space:]]*:[[:space:]]*true' <<<"$verdict"; then
        product_pass mok-continue-offered "Windows after MokManager: the startup verdict offers Continue (#270)"
        return
    fi
    got="${verdict//$'\n'/}"
    if [ -n "$got" ]; then
        product_fail "Windows after MokManager: the startup verdict does not offer Continue (got: '${got:0:400}')"
    elif mok_verdict_diagnose "$2" "$3"; then
        product_fail "Windows after MokManager: the startup verdict does not offer Continue (got: ''; $MOK_VERDICT_DIAGNOSIS)"
    else
        infra_fail "Windows after MokManager: no startup verdict could be read ($MOK_VERDICT_DIAGNOSIS)"
    fi
}

# mok_miss_after_verdict <storage-root> <continue-number> <serial-since-miss>:
# called by mok_continue_phase2 once Windows answers and the verdict is read.
# The first return after the deliberate miss must show the refusal and the
# product's own observation of it; the second (after the re-shown screen was
# enrolled) must show the request written again, read back, and the refused
# record cleared.
mok_miss_after_verdict() {
    local root="$1" n="$2" span="$3" obs retries
    [ "$MOK_DELIBERATE_MISS" = true ] || return 0
    local deadline
    deadline=$(deadline_in 120)
    while :; do
        obs=$(qga_read "${root}\\wootc\\install\\mok-observation.json" 2>/dev/null | tr -d '\r' || true)
        mok_miss_fresh "$obs" observed && break
        past_deadline "$deadline" && break
        sleep 10
    done
    printf '%s\n' "$obs" > "$ARTIFACT_DIR/mok-observation-$n.json"
    if [ "$n" = 1 ]; then
        if grep -aq 'bad shim' <<<"$span"; then
            product_pass mok-miss-refused "After the missed countdown, GRUB refused the unenrolled kernel"
        else
            product_fail "After the missed countdown the serial shows no refused kernel ('bad shim'); the miss was not exercised"
        fi
        if grep -aqE 'Linux version [0-9]' <<<"$span"; then
            product_fail "A Linux kernel started after the missed countdown; this image's kernel does not need the key"
        else
            product_pass mok-miss-windows "After the refused kernel the PC started Windows by itself; the harness pressed nothing"
        fi
        info "  Windows-side view of the key: MokListRT=$(mok_json_field "$obs" mokListRT) requestPending=$(mok_json_field "$obs" requestPending)"
        if [ "$(mok_json_field "$obs" kernelRefused)" = true ] && [ "$(mok_json_field "$obs" requestPending)" = false ] \
            && [ "$(mok_json_field "$obs" action)" = recreate ]; then
            product_pass mok-miss-observed "The startup task saw the refused start and no pending request, and offers to ask for the key again"
        else
            product_fail "The startup task did not see the missed countdown (mok-observation.json: '$(printf '%s' "$obs" | tr -d '\n' | head -c 400)')"
        fi
    elif [ "$n" = 2 ]; then
        retries=$(qga_read "${root}\\wootc\\install\\mok-retries.json" 2>/dev/null | tr -d '\r' || true)
        printf '%s\n' "$retries" > "$ARTIFACT_DIR/mok-retries.json"
        if [ "$(mok_json_field "$retries" attempts)" = 1 ] && [ "$(mok_json_field "$retries" verified)" = true ]; then
            product_pass mok-miss-rewritten "Continue wrote MokAuth and MokNew again and read them back unchanged (one request)"
        else
            product_fail "No verified re-written key request is recorded (mok-retries.json: '$(printf '%s' "$retries" | tr -d '\n' | head -c 300)')"
        fi
        if [ "$(mok_json_field "$obs" kernelRefused)" = false ] && [ "$(mok_json_field "$obs" action)" = none ]; then
            product_pass mok-miss-cleared "After enrolment the refused-start record is cleared, so Continue only restarts"
        else
            product_fail "After enrolment the startup task still sees a refused start (mok-observation.json: '$(printf '%s' "$obs" | tr -d '\n' | head -c 400)')"
        fi
    fi
}

# mok_miss_summary: after the Phase-2 wait. A requested miss that never
# brought the blue screen back is a failure, whatever else passed.
mok_miss_summary() {
    [ "$MOK_MISS_FIRST" = true ] || return 0
    if [ "$MOK_DELIBERATE_MISS" != true ]; then
        product_fail "--mok-miss-first: MokManager never appeared, so no countdown was missed"
    elif [ "$MOK_MISS_LINUX" = true ]; then
        # Linux started without the key; mok_linux_rearm_check brings the
        # blue screen back from Linux, after the first boot settles.
        return 0
    elif [ "$MOK_MISS_RESHOWN" != true ]; then
        product_fail "--mok-miss-first: after the missed countdown the blue MokManager screen never appeared again"
    fi
}

# ── A missed countdown finished from Linux (bluefin, aurora) ────────────────
# These images boot a Fedora-signed kernel, so after the missed countdown GRUB
# starts Linux without the key: no refused kernel, no return to Windows, and
# the modules signed with the key (v4l2loopback, xone, NVIDIA) are refused.
# The deployer installed wootc-mok-rearm into /etc. On this boot it must ask
# for the key again and tell the person; a restart from Linux must show the
# blue screen again; once the key is enrolled it must remove itself.

# mok_miss_linux_offset <serial file> <from byte>: prints the offset, from
# <from>, of the first kernel start after the missed countdown, when no
# refused kernel ("bad shim") came before it. Returns 1 otherwise. The file is
# read directly: the span holds MokManager's screen, NUL bytes included.
mok_miss_linux_offset() {
    local file="$1" from="$2" at refused LC_ALL=C
    [[ "$from" =~ ^[0-9]+$ ]] || return 1
    at=$(tail -c +"$((from + 1))" "$file" 2>/dev/null | grep -abo -m1 -E 'Linux version [0-9]' | head -1 | cut -d: -f1) || true
    [[ "$at" =~ ^[0-9]+$ ]] || return 1
    refused=$(tail -c +"$((from + 1))" "$file" 2>/dev/null | head -c "$at" | grep -ac 'bad shim') || true
    [ "${refused:-0}" -eq 0 ] || return 1
    printf '%s\n' "$at"
}

# mok_miss_linux_started: the wait loop saw Linux start after the miss.
mok_miss_linux_started() {
    MOK_MISS_LINUX=true
    MOK_REARM_WANTED=false
    # shellcheck disable=SC2034 # read by run-e2e.sh: no MokManager to drive now
    MOK_PENDING=false
    product_pass mok-miss-linux "After the missed countdown Linux started without the key (a Fedora-signed kernel); the harness pressed nothing"
}

# What the installed system says about the key and the helper. The e2e user
# reads the notice decision as a person logging in would.
# shellcheck disable=SC2016 # expanded by the guest's sh
MOK_LINUX_PROBE='
echo "sb: $(mokutil --sb-state 2>&1 | head -1)"
echo "state: $(cat /run/wootc/mok-rearm.json 2>/dev/null)"
for c in /etc/pki/akmods/certs/*.der; do
    [ -f "$c" ] || continue
    echo "image-key: $(mokutil --test-key "$c" 2>&1 | head -1)"
    echo "image-sha1: $(sha1sum < "$c" | cut -d" " -f1)"
done
for c in /etc/wootc/mok/certs/*.der; do
    [ -f "$c" ] && echo "helper-key: $(mokutil --test-key "$c" 2>&1 | head -1)"
done
echo "enrolled: $(mokutil --list-enrolled 2>/dev/null | tr -d ":" | tr "A-Z" "a-z" | grep -o "sha1 fingerprint [0-9a-f]*" | cut -d" " -f3 | tr "\n" " ")"
echo "unit-file: $(test -e /etc/systemd/system/wootc-mok-rearm.service && echo present || echo absent)"
echo "helper-dir: $(test -e /etc/wootc/mok && echo present || echo absent)"
echo "autostart: $(test -e /etc/xdg/autostart/wootc-mok-rearm-notice.desktop && echo present || echo absent)"
if [ -f /etc/wootc/mok/wootc-mok-rearm ]; then
    echo "notice: $(runuser -u wootc -- /usr/bin/bash /etc/wootc/mok/wootc-mok-rearm notice --check 2>&1 | head -1)"
fi
echo "refused-modules: $(journalctl -k -b --no-pager 2>/dev/null | grep -c "unavailable key")"
echo "--- wootc-mok-rearm journal"
journalctl -b -u wootc-mok-rearm --no-pager 2>&1 | tail -20
'

# mok_linux_probe <label>: runs the probe once the helper has written this
# boot's decision (it runs before logins open), saves it as an artifact and
# leaves it in MOK_PROBE_OUT.
MOK_PROBE_OUT=""
mok_linux_probe() {
    local label="$1" out deadline
    deadline=$(deadline_in 240)
    while :; do
        out=$(WOOTC_QGA_CALL_TIMEOUT=60 qga_call exec /bin/sh -c "$MOK_LINUX_PROBE" 2>/dev/null || true)
        grep -q '^state: {' <<<"$out" && break
        past_deadline "$deadline" && break
        sleep 10
    done
    printf '%s\n' "$out" > "$ARTIFACT_DIR/mok-linux-$label.txt"
    printf '%s\n' "$out" | sed 's/^/  /'
    MOK_PROBE_OUT="$out"
}

mok_probe_field() {  # <probe output> <field>
    sed -n "s/^$2: //p" <<<"$1" | head -1
}

# mok_linux_enrolled_asserts <probe output>: the key is enrolled, the helper
# is gone, and no module was refused for its key.
mok_linux_enrolled_asserts() {
    local out="$1" sha refused
    sha=$(mok_probe_field "$out" image-sha1)
    if [[ "$(mok_probe_field "$out" image-key)" == *"is already enrolled"* ]] \
        && [ -n "$sha" ] && [[ " $(mok_probe_field "$out" enrolled) " == *" $sha "* ]]; then
        product_pass mok-linux-enrolled "mokutil: the Universal Blue key is enrolled (--test-key, and its SHA-1 is in --list-enrolled)"
    else
        product_fail "The Universal Blue key is not enrolled (image-key: '$(mok_probe_field "$out" image-key)', sha1 ${sha:-none}, enrolled: '$(mok_probe_field "$out" enrolled)')"
    fi
    if [ "$(mok_probe_field "$out" unit-file)" = absent ] && [ "$(mok_probe_field "$out" helper-dir)" = absent ] \
        && [ "$(mok_probe_field "$out" autostart)" = absent ]; then
        product_pass mok-linux-helper-removed "With the key enrolled, wootc-mok-rearm removed its unit, autostart entry and /etc/wootc/mok"
    else
        product_fail "wootc-mok-rearm is still installed with the key enrolled (unit-file $(mok_probe_field "$out" unit-file), helper-dir $(mok_probe_field "$out" helper-dir), autostart $(mok_probe_field "$out" autostart))"
    fi
    refused=$(mok_probe_field "$out" refused-modules)
    if [ "${refused:-x}" = 0 ]; then
        product_pass mok-linux-modules "No kernel module was refused for an untrusted key on this boot"
    else
        product_fail "The kernel refused ${refused:-?} module(s) for an untrusted key with the key enrolled"
    fi
}

# mok_linux_enrolled_check: a run whose blue screen was answered. The first
# boot finds the key enrolled and the helper removes itself.
mok_linux_enrolled_check() {
    local out
    step "Secure Boot key: enrolled, and the Linux helper removed itself"
    mok_linux_probe enrolled
    out="$MOK_PROBE_OUT"
    if [[ "$(mok_probe_field "$out" sb)" != *"SecureBoot enabled"* ]]; then
        info "Secure Boot is off in this guest; the key check does not apply"
        return 0
    fi
    mok_linux_enrolled_asserts "$out"
}

# mok_wait_os <budget>: sets MOK_OS to linux or windows once an agent
# identifies itself, or to nothing.
MOK_OS=""
mok_wait_os() {
    local deadline
    MOK_OS=""
    deadline=$(deadline_in "$1")
    while ! past_deadline "$deadline"; do
        if qga_linux_probe; then MOK_OS=linux; return 0; fi
        if qga_windows_probe; then MOK_OS=windows; return 0; fi
        sleep 10
    done
}

# mok_linux_rearm_check <bcd-guid> <reset-command>: called in Linux, once
# the first boot after the missed countdown has settled. Leaves the run in
# Linux, on the boot after the key was enrolled. Returns non-zero when the
# run cannot go on.
mok_linux_rearm_check() {
    local guid="$1" reset="$2" out pre cur deadline seen root disk size boot_byte
    step "Missed blue screen on a Fedora-signed kernel: the Linux helper must ask for the key again"
    mok_linux_probe requeued
    out="$MOK_PROBE_OUT"
    if [[ "$(mok_probe_field "$out" sb)" != *"SecureBoot enabled"* ]]; then
        infra_fail "Secure Boot is off in the Phase-2 guest; the missed countdown cannot be exercised"
        return 1
    fi
    info "  modules refused for the missing key on this boot: $(mok_probe_field "$out" refused-modules)"
    if [[ "$(mok_probe_field "$out" state)" =~ \"state\":\ \"(requeued|pending)\" ]] \
        && [[ "$(mok_probe_field "$out" image-key)" == *"is already in the enrollment request"* ]]; then
        product_pass mok-linux-requeued "wootc-mok-rearm asked for the key again from Linux (mokutil: in the enrollment request)"
    else
        product_fail "wootc-mok-rearm did not ask for the key again (state '$(mok_probe_field "$out" state)', image-key '$(mok_probe_field "$out" image-key)')"
    fi
    if [[ "$(mok_probe_field "$out" notice)" == notify:*"Enroll MOK"* ]]; then
        product_pass mok-linux-notice "The login notice tells the person to restart and enrol the key"
    else
        product_fail "The login notice would not show (notice: '$(mok_probe_field "$out" notice)')"
    fi

    # The restart a person makes from the notice. The helper points the next
    # boot at this system on the way down, so shim shows the blue screen.
    snapshot_serial || true
    pre=$(stat -c%s "$PTY" 2>/dev/null || echo 0)
    WOOTC_QGA_CALL_TIMEOUT=5 qga_call exec /bin/sh -c 'systemctl reboot' >/dev/null 2>&1 || true
    deadline=$(deadline_in 420)
    seen=false
    while ! past_deadline "$deadline"; do
        snapshot_serial || true
        cur=$(stat -c%s "$PTY" 2>/dev/null || echo 0)
        if mok_marker_in_span "$PTY" "$pre" "$cur" 'Press any key to perform MOK management'; then
            seen=true
            break
        fi
        sleep 1
    done
    if [ "$seen" != true ]; then
        product_fail "After a restart from Linux the blue MokManager screen did not appear (the next boot was not this system's entry, or no request was pending)"
        return 1
    fi
    MOK_MISS_RESHOWN=true
    product_pass mok-miss-reshown "After a restart from Linux the blue MokManager screen appeared again"
    if ! mok_sequence; then
        product_fail "The second MokManager screen's menu was not confirmed; the key was not enrolled"
        return 1
    fi
    MOK_SIGHTINGS=$((MOK_SIGHTINGS + 1))
    info "MokManager driven after the restart from Linux: Enroll MOK, password universalblue"
    snapshot_serial || true
    boot_byte=$(stat -c%s "$PTY" 2>/dev/null || echo 0)

    # MokManager's reboot follows the firmware default (Windows). Start Linux
    # again the way the run started it.
    mok_wait_os 900
    seen="$MOK_OS"
    if [ "$seen" = windows ]; then
        pass "Windows started after the enrolment (the firmware default)"
        # shellcheck disable=SC2034 # guest_wootc_root's cache: probe again
        WOOTC_GUEST_ROOT=""
        root=$(guest_wootc_root) || { infra_fail "After the enrolment: cannot find the unique storage volume holding \\wootc"; return 1; }
        disk="${root}\\wootc\\disks\\root.disk"
        # shellcheck disable=SC2016
        size=$(qga_powershell "(Get-Item '$disk').Length" 2>/dev/null | tr -d '\r\n' || true)
        if [[ "$size" =~ ^[0-9]+$ ]] && [ "$size" -gt 0 ]; then
            qga_powershell "fsutil file setvaliddata '$disk' $size" >/dev/null 2>&1 || true
        fi
        qga_powershell "bcdedit --% /set {fwbootmgr} bootsequence $guid /addfirst" >/dev/null 2>&1 || true
        if ! qga_powershell "bcdedit --% /enum {fwbootmgr}" 2>/dev/null | tr -d '\r' | grep -qiF "$guid"; then
            infra_fail "After the enrolment: BCD bootsequence was not set to $guid"
            return 1
        fi
        # Windows writes nothing to the serial: the Linux boot starts here.
        snapshot_serial || true
        boot_byte=$(stat -c%s "$PTY" 2>/dev/null || echo 0)
        qga_powershell 'cmd.exe /c "shutdown.exe /a >NUL 2>&1 & shutdown.exe /r /t 1 /f >NUL 2>&1"' >/dev/null 2>&1 || true
        qga_wait_down "Linux boot after the enrolment" 300 || return 1
        mok_wait_os 600
        seen="$MOK_OS"
    fi
    if [ "$seen" != linux ]; then
        product_fail "Linux did not start again after the enrolment (agent: ${seen:-none})"
        "$reset" >/dev/null 2>&1 || true
        return 1
    fi
    pass "Linux started again after the enrolment"
    mok_linux_probe after-enrolment
    out="$MOK_PROBE_OUT"
    mok_linux_enrolled_asserts "$out"
    # The serial capture of this boot can stop at the GRUB menu (proof run
    # 50210703671: every check passed over QGA in the booted system, yet the
    # capture after the restart held only GRUB). Ask the booted system for the
    # same proof-of-life lines from its own journal; Step 9 accepts either.
    # shellcheck disable=SC2034 # run-e2e.sh reads it in Step 9
    MOK_ENROLLED_BOOT_PROOF=$(WOOTC_QGA_CALL_TIMEOUT=60 qga_call exec /bin/sh -c \
        "journalctl -b -o cat --no-pager 2>/dev/null | grep -aiE '$PHASE2_PROOF_RE' | head -3" \
        2>/dev/null || true)
    # Step 9 reads the boot's own serial for its proof of life (loop attach,
    # host bind, "Reached target"), from LAST_BYTE on. Point it at the start
    # of this boot, as on a run without the restart; the end of the capture
    # is past every marker (proof run 50194598595 failed "no proof of life"
    # on a booted, enrolled system).
    # shellcheck disable=SC2034 # run-e2e.sh reads on from here
    LAST_BYTE=$boot_byte
    wootc_phase_boundary
    return 0
}
