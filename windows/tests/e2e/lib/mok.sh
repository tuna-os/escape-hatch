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
# without the key and never returns to Windows.
MOK_MISS_FIRST="${MOK_MISS_FIRST:-false}"
MOK_DELIBERATE_MISS=false   # the first countdown was left to run out
MOK_DELIBERATE_MISS_AT=0
# shellcheck disable=SC2034 # read by run-e2e.sh for the serial span
MOK_DELIBERATE_MISS_BYTE=0
MOK_MISS_RESHOWN=false      # MokManager appeared again after Continue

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
    elif [ "$MOK_MISS_RESHOWN" != true ]; then
        product_fail "--mok-miss-first: after the missed countdown the blue MokManager screen never appeared again"
    fi
}
