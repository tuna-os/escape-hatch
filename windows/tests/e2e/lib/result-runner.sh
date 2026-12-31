# shellcheck shell=bash
# Logging adapter: caller supplies run paths; this module starts no VM.
WOOTC_SAFE_LOG="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/safe-log.py"
wootc_report_abort() {
    local rc="$1" cmd="$2"
    # fail+exit sites have already printed their own reason.
    case "$cmd" in exit*) return 0 ;; esac
    # A bare `return $?` says nothing about where it stopped (#223).
    local where="${WOOTC_LAST_STEP:-startup}"
    printf '[FAIL] run-e2e.sh aborted: %s (exit %s) during: %s\n' "$cmd" "$rc" "$where" >&2
    if [ -n "${WOOTC_RESULT_LEDGER:-}" ]; then
        wootc_result_record "$WOOTC_RESULT_LEDGER" "$RUN_ID" failure runner "" "" "$cmd (exit $rc) during: $where" || return 1
    fi
}

wootc_report_failure() {
    local rc="${1:-1}" step="${WOOTC_LAST_STEP:-startup}"
    local first_failure="no failure ledger entry recorded" last_failure="" count=0 recorded=""
    local entry first_entry="" number=0 shown=0
    [ "$rc" -ne 0 ] || return 0
    if [ -n "${WOOTC_FAILURE_LEDGER:-}" ] && [ -r "$WOOTC_FAILURE_LEDGER" ]; then
        IFS= read -r first_failure < "$WOOTC_FAILURE_LEDGER" || true
        [ -n "$first_failure" ] || first_failure="no failure ledger entry recorded"
        count=$(wc -l < "$WOOTC_FAILURE_LEDGER" | tr -d '[:space:]') || count=0
        last_failure=$(tail -n 1 "$WOOTC_FAILURE_LEDGER") || last_failure=""
        [ "$last_failure" != "$first_failure" ] || last_failure=""
        [ "$count" -eq 0 ] || recorded="; failures recorded: $count"
    fi
    # A checklist PASS is only a notice, so a run that fails for another reason
    # names the results here too.
    recorded+=$(wootc_msix_checklist_summary || true)
    step="${step//'%'/'%25'}"
    step="${step//$'\r'/'%0D'}"
    step="${step//$'\n'/'%0A'}"
    first_failure="${first_failure//'%'/'%25'}"
    first_failure="${first_failure//$'\r'/'%0D'}"
    first_failure="${first_failure//$'\n'/'%0A'}"
    printf '::error::run-e2e.sh failed during %s; first failure: %s%s\n' "$step" "$first_failure" "$recorded"
    # The first failure can hide a second cause (#223). The next ones, at most
    # five, and the last one get their own annotations; the runner reads
    # commands from stderr too.
    if [ "$count" -gt 2 ]; then
        while [ "$shown" -lt 5 ] && IFS= read -r entry; do
            number=$((number + 1))
            [ "$number" -gt 1 ] || { first_entry="$entry"; continue; }
            [ "$number" -lt "$count" ] || break
            [ "$entry" != "$first_entry" ] && [ "$entry" != "$last_failure" ] || continue
            shown=$((shown + 1))
            printf '::error::run-e2e.sh failure (%s of %s): %s\n' "$number" "$count" "$(wootc_annotation_field "$entry")" >&2
        done < "$WOOTC_FAILURE_LEDGER"
    fi
    if [ -n "$last_failure" ]; then
        printf '::error::run-e2e.sh last failure (%s of %s): %s\n' "$count" "$count" "$(wootc_annotation_field "$last_failure")" >&2
    fi
}

# "; MSIX checklist: 4=PASS 6=PASS 6 boot=FAIL" from the lines that msix_item
# recorded (lib/msix.sh), or nothing. A FAIL stays when an item is recorded
# again. "6 boot" is the boot claim of item 6, apart from its write claims; "N gui" is
# the check of item N on the VM desktop.
wootc_msix_checklist_summary() {
    [ -f "${WOOTC_MSIX_CHECKLIST:-}" ] || return 0
    awk -F= '
        /^[1-9][0-9]?( boot| gui)?=(PASS|FAIL|NOT_RUN)$/ { if (seen[$1] != "FAIL") seen[$1] = $2 }
        END {
            for (i = 1; i < 100; i++) {
                if (i in seen) out = out " " i "=" seen[i]
                if ((i " gui") in seen) out = out " " i " gui=" seen[i " gui"]
                if ((i " boot") in seen) out = out " " i " boot=" seen[i " boot"]
            }
            if (out != "") printf "; MSIX checklist:%s", out
        }' "$WOOTC_MSIX_CHECKLIST" 2>/dev/null || true
}

# Removes the fixture administrator's password from $1.
wootc_redact_fixture_password() {
    local pw="${STANDARD_USER_ADMIN_PASSWORD:-${WOOTC_E2E_ADMIN_PASSWORD:-wootc-test-123!}}"
    printf '%s' "${1//"$pw"/(removed)}"
}

# Raw diagnostic text on stdin becomes one short line without passwords. Text
# that cannot be redacted is withheld.
wootc_safe_reason() {
    local text
    text=$(python3 "$WOOTC_SAFE_LOG" 2>/dev/null) || { printf '(text withheld: redaction failed)'; return 0; }
    text=$(wootc_redact_fixture_password "$text")
    text=$(printf '%s' "$text" | tr -s '\r\n\t ' ' ')
    text="${text# }"
    text="${text% }"
    printf '%s' "${text:0:300}"
}

# One free-text field for a ::warning:: line: no password, at most $2 (300)
# characters, escaped as in wootc_report_failure.
wootc_annotation_field() {
    local text max="${2:-300}"
    text=$(wootc_redact_fixture_password "$1")
    [ "${#text}" -le "$max" ] || text="${text:0:max}..."
    text="${text//'%'/'%25'}"
    text="${text//$'\r'/'%0D'}"
    text="${text//$'\n'/'%0A'}"
    printf '%s' "$text"
}

# Boot output on stdin, readable: no ANSI escape, no control or non-ASCII byte,
# no password.
wootc_clean_boot_text() {
    local text esc=$'\e' bel=$'\a'
    text=$(LC_ALL=C sed -e "s,${esc}\[[0-?]*[ -/]*[@-~],,g" \
        -e "s,${esc}\][^${bel}${esc}]*\(${bel}\|${esc}\\\\\),,g" -e "s,${esc}[ -/]*[0-~],,g" \
        | LC_ALL=C tr '\t' ' ' | LC_ALL=C tr -cd '\n\040-\176') || true
    wootc_redact_fixture_password "$text"
}

# Lines on stdin as one line, joined by " | ": each cut to 200 characters, at
# most $1 distinct ones.
wootc_join_lines() {
    local max="$1" line out="" count=0
    while IFS= read -r line || [ -n "$line" ]; do
        [ "${#line}" -le 200 ] || line="${line:0:200}..."
        case " | $out | " in *" | $line | "*) continue ;; esac
        count=$((count + 1))
        [ "$count" -le "$max" ] || continue
        out+="${out:+ | }$line"
    done
    printf '%s' "$out"
}

# The functions below only describe a failure. They give no verdict and
# always return 0, so that they cannot hide it under set -e and the ERR trap.

# The first distinct lines of the boot output $1 that match the pattern $2, as
# one line. Each starts at most 60 characters before its match, so that the cut
# keeps a match far into a long line. Not escaped: wootc_report_failure escapes
# the ledger entry.
wootc_boot_fatal_summary() {
    local text part
    text=$(wootc_serial_matches "$1" "$2")
    part=$(grep -oiE -- ".{0,60}($2).*" <<<"$text" || true)
    wootc_join_lines 3 <<<"${part:-$text}" || true
}

# The first line of the serial output $1 that matches the pattern $2 (with its
# case), readable and at most 300 characters. Empty when there is none.
wootc_first_serial_match() {
    local line
    line=$({ grep -aE -m1 -- "$2" <<<"$1" || true; } | wootc_clean_boot_text) || true
    printf '%s' "${line:0:300}"
}

# Every line of the boot output $1 that matches the pattern $2, readable.
wootc_serial_matches() {
    local text
    text=$({ grep -aiE -- "$2" <<<"$1" || true; } | wootc_clean_boot_text) || true
    [ -z "$text" ] || printf '%s\n' "$text"
}

# The first line of $1 that matches $2, with 5 lines before and 60 after it.
wootc_boot_fatal_context() {
    local at from
    at=$(grep -naiE -m1 -- "$2" <<<"$1" || true)
    at="${at%%:*}"
    [ -n "$at" ] || return 0
    from=$((at > 5 ? at - 5 : 1))
    { sed -n "${from},$((at + 60))p" <<<"$1" | wootc_clean_boot_text; echo; } || true
}

# The first Comm and RIP lines of the context $1 and the start of its call
# trace, as one line. Empty when there are none.
wootc_boot_trace_summary() {
    { awk '/Call Trace:/ && !trace { trace = 1; left = 5 }
        left > 0 { left--; print; next }
        /RIP:/ && !rip { rip = 1; print; next }
        /Comm:/ && !comm { comm = 1; print }' <<<"$1" | wootc_join_lines 7; } || true
}

# The ESP sync refusals in the journal query $1 of run-e2e.sh, as one line: each
# distinct line once with its boots, controller refusals before outcomes (#733).
# Without one: the state of the units and the last lines of each boot.
wootc_esp_refusal_summary() {
    local text refusals
    text=$(wootc_clean_boot_text <<<"$1") || true
    refusals=$(awk '
        function keep(kind, line) {
            if (!(line in boots)) { boots[line] = boot; order[kind, ++count[kind]] = line }
            else if (index(boots[line], boot) == 0) boots[line] = boots[line] " and " boot
        }
        /^--- .* ---$/ { boot = substr($0, 5, length($0) - 8); next }
        match($0, /\[wootc-esp-control\] refusing refresh: .*/) { keep(1, substr($0, RSTART)); next }
        match($0, /signed chain NOT refreshed; .*/) { keep(2, substr($0, RSTART)) }
        END {
            for (kind = 1; kind <= 2; kind++) for (i = 1; i <= count[kind]; i++) {
                line = order[kind, i]
                printf "%s%s: %s", (out++ ? " | " : ""), boots[line], line
            }
        }' <<<"$text") || true
    if [ -n "$refusals" ]; then
        printf '%s' "$refusals"
        return 0
    fi
    printf 'the journal has no refusal line; unit state: %s; last lines of this boot: %s; of the previous boot: %s' \
        "$(wootc_section_tail "$text" 'unit state' 12)" \
        "$(wootc_section_tail "$text" 'this boot' 6)" \
        "$(wootc_section_tail "$text" 'previous boot' 4)"
}

# The last $3 lines of the section "--- $2 ---" of $1 as one line, without the
# time and host that journalctl puts first.
wootc_section_tail() {
    { awk -v want="--- $2 ---" '/^--- .* ---$/ { on = ($0 == want); next } on && NF' <<<"$1" \
        | sed -E 's/^\[ *[0-9.]+\] [^ ]+ //' | tail -n "$3" | wootc_join_lines "$3"; } || true
}

# Why the first-boot record check failed, as ": <reason>" on one line, or
# nothing. $1 is the last line of the check's stderr, $2 is FIRSTBOOT_DIAG of
# run-e2e.sh: the product unit's own result and error, and after a failed wootc
# unit the last ESP sync error too. At most about 400 characters; a long $1
# leaves room for the rest.
wootc_firstboot_record_reason() {
    local why unit max=400
    why=$(wootc_clean_boot_text <<<"${1:-}") || true
    unit=$(wootc_clean_boot_text <<<"${2:-}" | awk -v esp="$([[ "$why" != *"wootc units failed"* ]] || echo 1)" '
        # The JSON files before a header can end without a newline.
        /--- [^-].* ---$/ {
            section = ($0 ~ /--- unit journal ---$/) ? "unit" : (($0 ~ /--- esp-sync unit .*---$/) ? "esp" : "other")
            next
        }
        section == "" && /^Result=/ && $0 != "Result=success" { result = $0 }
        section != "unit" && section != "esp" { next }
        / systemd\[[0-9]+\]: / { next }
        # Without the time, host and process that journalctl puts first.
        { if (match($0, /\[[0-9]+\]: /)) $0 = substr($0, RSTART + RLENGTH) }
        section == "unit" && (/^first-boot (evidence unavailable|summary refused): / ||
                              /^[A-Za-z_][A-Za-z_.]*(Error|Exception|Expired)(:|$)/) { error = $0; at = NR; next }
        # The ERROR line right after an exception only says that there was one.
        section == "unit" && /\[wootc-firstboot\] ERROR/ && !(at && NR == at + 1) { error = $0 }
        section == "esp" && /refusing refresh: / { refusal = $0 }
        section == "esp" && /NOT refreshed|[Ee]rror|ERROR|[Cc]annot |missing |failed/ { other = $0 }
        END {
            if (result != "") out = "wootc-firstboot-evidence.service " result
            if (error != "") out = out (out == "" ? "" : "; ") substr(error, 1, 160)
            if (refusal == "") refusal = other
            if (esp && refusal != "") out = out (out == "" ? "" : "; ") substr(refusal, 1, 160)
            print substr(out, 1, 240)
        }') || true
    [ -z "$unit" ] || max=$((max - ${#unit} - 2))
    [ "${#why}" -le "$max" ] || why="${why:0:max-3}..."
    why+="${why:+${unit:+; }}$unit"
    printf '%s' "${why:+: $why}"
}

# Field $2 of the GUI drive report $1, as an annotation field.
wootc_drive_report_field() {
    local value="<no report>"
    if [ -n "$1" ]; then
        # The trailing dot keeps newlines that $() would drop.
        value=$(printf '%s' "$1" | python3 -c 'import json,sys
value = json.load(sys.stdin)[sys.argv[1]]
print(value if isinstance(value, str) else json.dumps(value), end=".")' "$2" 2>/dev/null) || value="<unreadable>."
        value="${value%.}"
    fi
    wootc_annotation_field "$value"
}

# The error of the GUI drive report $1 as one line of at most 500 characters,
# for a failure message: guest text, so no control characters and no password.
wootc_drive_error_line() {
    local text
    text=$(printf '%s' "$1" | python3 -c 'import json,sys
value = str(json.load(sys.stdin)["error"])
print(" ".join("".join(c if c.isprintable() else " " for c in value).split()))' 2>/dev/null \
        | python3 "$WOOTC_SAFE_LOG" 2>/dev/null) || { printf '(error text unreadable)'; return 0; }
    text=$(wootc_redact_fixture_password "$text")
    printf '%s' "${text:0:500}"
}

# The GUI drive loop reached its deadline: one ::warning:: line that says where
# it stopped (run 51002955863 did not). It gives no verdict.
# $1 last screen, $2 install clicked, $3 last readable report, $4 last hint
# before the click, $5 unreadable reads, $6 rejected bytes, $7 why.
wootc_report_drive_timeout() {
    local line field
    line="screen=$(wootc_annotation_field "${1:-<none>}"); clicked=$2"
    for field in progressStep hint installBtnDisabled error; do
        line+="; $field=$(wootc_drive_report_field "$3" "$field")"
    done
    line+="; hint before the click=$(wootc_annotation_field "${4:-<none>}"); unreadable reads=$5"
    if [ "$6" -gt 0 ]; then
        line+="; rejected=$6 bytes, $(wootc_annotation_field "${7:-unknown reason}")"
    fi
    if [ "${STANDARD_USER:-false}" = true ]; then
        line+="; UAC prompts=${STANDARD_USER_PROMPTS:-0}; shell-medium=${GUI_NATIVE_SHELL_UNELEVATED_PROVEN:-false}; engine-elevated=${GUI_NATIVE_ENGINE_ELEVATED_PROVEN:-false}"
    fi
    line+="; engine exit record ${GUI_NATIVE_EXIT_RECORD:-not read}"
    printf '::warning::GUI drive timeout: %s\n' "$line"
}

pass() { printf '%b[PASS]%b %s\n' "$GREEN" "$NC" "$*"; }
warn() { printf '%b[WARN]%b %s\n' "$YELLOW" "$NC" "$*"; }
# Every fail() is RECORDED, and the final banner is gated on the ledger being
# empty. Until now fail() only echoed: a fail site that did not itself `exit 1`
# was decorative, and the run sailed on to "ALL TESTS PASSED".
#
# That is not hypothetical. el10-gnome-win11pro-bitlocker (20260727T004500Z)
# printed ALL TESTS PASSED with BOTH of these in its log:
#     [FAIL] Passthrough: errors detected in boot output:
#     [FAIL] User data NOT visible in Phase 2 $HOME (expected RUN_ID ...)
# The second is the North Star itself — the whole product claim is that the
# user's data survives — and the matrix recorded the case as PASS. Both sites
# set PASSTHROUGH_OK=false, but nothing anywhere gated on that variable.
#
# The ledger is a FILE, not a variable: fail() is called from inside command
# substitutions and pipelines, whose variable writes are lost with the subshell.
fail() {
    # printf '%b' the COLOURS, '%s' the MESSAGE. `echo -e` interpreted escapes
    # in the message too, so any Windows path was corrupted in the one place it
    # mattered most: "C:\\OEM\\run-wootc-e2e.ps1" printed as
    # "C:\\OEMun-wootc-e2e.ps1" because \r became a carriage return. \t, \n and
    # \b mangle just as silently.
    printf '%b[FAIL]%b %s\n' "$RED" "$NC" "$*" >&2
    # One line for each failure: the ledger is counted and read by line.
    local entry="$*"
    printf '%s\n' "${entry//$'\n'/ }" >> "$WOOTC_FAILURE_LEDGER" || return 1
    wootc_result_record "$WOOTC_RESULT_LEDGER" "$RUN_ID" failure "${WOOTC_FAILURE_DOMAIN:-runner}" "" "${WOOTC_CURRENT_PHASE_ID:-}" "$*" || return 1
    if [ -n "${WOOTC_PHASE_LEDGER:-}" ] && [ -n "${WOOTC_CURRENT_PHASE_ID:-}" ]; then
        if [ "${WOOTC_FAILURE_DOMAIN:-runner}" = product ]; then wootc_phase_record failed "$WOOTC_CURRENT_PHASE_ID" "$*" || return 1; fi
    fi
}
infra_fail() { WOOTC_FAILURE_DOMAIN=infrastructure fail "$@"; }
product_fail() { WOOTC_FAILURE_DOMAIN=product fail "$@"; }
product_pass() {
    local assertion="$1"; shift
    wootc_result_record "$WOOTC_RESULT_LEDGER" "$RUN_ID" assertion product "$assertion" "${WOOTC_CURRENT_PHASE_ID:-}" "$*" || return 1
    pass "$@"
}
infra_pass() {
    local assertion="$1"; shift
    wootc_result_record "$WOOTC_RESULT_LEDGER" "$RUN_ID" assertion infrastructure "$assertion" "" "$*" || return 1
    pass "$@"
}
info() { printf '%b[INFO]%b %s\n' "$YELLOW" "$NC" "$*"; }
