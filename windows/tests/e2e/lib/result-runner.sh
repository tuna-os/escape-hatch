# shellcheck shell=bash
# Logging adapter: caller supplies run paths; this module starts no VM.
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
    # The first failure can hide a second cause (#223). It gets its own
    # annotation; the runner reads commands from stderr too.
    if [ -n "$last_failure" ]; then
        printf '::error::run-e2e.sh last failure (%s of %s): %s\n' "$count" "$count" "$(wootc_annotation_field "$last_failure")" >&2
    fi
}

# "; MSIX checklist: 4=PASS 6=FAIL" from the lines that msix_item recorded
# (lib/msix.sh), or nothing. A FAIL stays when an item is recorded again.
wootc_msix_checklist_summary() {
    [ -f "${WOOTC_MSIX_CHECKLIST:-}" ] || return 0
    awk -F= '
        /^[1-9][0-9]?=(PASS|FAIL|NOT_RUN)$/ { if (seen[$1] != "FAIL") seen[$1] = $2 }
        END {
            for (i = 1; i < 100; i++) if (i in seen) out = out " " i "=" seen[i]
            if (out != "") printf "; MSIX checklist:%s", out
        }' "$WOOTC_MSIX_CHECKLIST" 2>/dev/null || true
}

# Serial text on stdin as printable ASCII lines: no CR, ANSI escape or other
# control byte.
wootc_serial_clean() {
    LC_ALL=C sed -E $'s/\x1b\\[[0-9;?]*[A-Za-z]//g; s/\x1b\\][^\x07\x1b]*(\x07|\x1b\\\\)//g; s/\x1b\\(B//g; s/\t/ /g' \
        | LC_ALL=C tr -cd '\n -~'
}

# The first line of the serial text $1 that matches the ERE $2, for a failure
# message: at most 200 characters, from at most 60 before the match. The text
# is a here-string and no reader stops early in a pipe, so pipefail sees no
# SIGPIPE.
wootc_serial_excerpt() {
    local line part
    line=$(grep -a -m1 -iE -- "$2" <<< "$1" | wootc_serial_clean || true)
    part=$(grep -m1 -oiE -- ".{0,60}($2).*" <<< "$line" || true)
    line="${part:-$line}"
    printf '%s' "${line:0:200}"
}

# For the log: every line of the serial text $1 that matches the ERE $2, then
# the lines around the first one (at most 31).
wootc_serial_matches() {
    local first from
    first=$(grep -a -m1 -niE -- "$2" <<< "$1" | LC_ALL=C cut -d: -f1 || true)
    [ -n "$first" ] || return 0
    { grep -a -iE -- "$2" <<< "$1" || true; } | wootc_serial_clean | sed 's/^/    /' || true
    from=$(( first > 10 ? first - 10 : 1 ))
    printf '  serial lines around the first match:\n'
    sed -n "${from},$(( first + 20 ))p" <<< "$1" | wootc_serial_clean | sed 's/^/    /' || true
}

# Removes the fixture administrator's password from $1.
wootc_redact_fixture_password() {
    local pw="${STANDARD_USER_ADMIN_PASSWORD:-${WOOTC_E2E_ADMIN_PASSWORD:-wootc-test-123!}}"
    printf '%s' "${1//"$pw"/(removed)}"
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
