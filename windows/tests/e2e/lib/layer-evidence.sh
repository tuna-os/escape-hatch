# shellcheck shell=bash
# Layer observations reuse results.sh's sole result authority. Source after
# results.sh; sourcing performs no guest call, reset, or result mutation.
# wootc_layer_qga also uses warn and wootc_safe_reason (result-runner.sh) and
# qga_call and qga_reconnect_cycle (qga-transport.sh).
WOOTC_LAYER_EVIDENCE_BACKEND="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/layer-evidence.py"

wootc_layer_record() { # <kind> <domain> <layer> <fixed observation code>
    wootc_result_record "${WOOTC_RESULT_LEDGER:?Initialize run results first}" "${RUN_ID:?}" \
        "$1" "$2" "layer-$3" "" "layer=$3 observation=$4"
}

# Every caller ends the run after this, so the reason also goes to the failure
# ledger that the run summary reads (#223). <detail> must already be redacted.
wootc_layer_failure() { # <layer> <domain> <fixed cause code> [detail]
    local entry
    case "$1:$2" in
        qga-control:infrastructure|e2e-runner:runner|windows-oem:product|windows-oem:infrastructure|deployer:product|deployer:infrastructure) ;;
        *) return 2 ;;
    esac
    [[ "$3" =~ ^[a-z0-9-]+$ ]] || return 2
    entry="layer $1 ($2): $3${4:+; $4}"
    entry="${entry//$'\n'/ }"
    printf '%b[FAIL]%b %s\n' "${RED:-}" "${NC:-}" "$entry" >&2
    if [ -n "${WOOTC_FAILURE_LEDGER:-}" ]; then
        printf '%s\n' "$entry" >> "$WOOTC_FAILURE_LEDGER" || return 1
    fi
    wootc_layer_record failure "$2" "$1" "$3"
}

# Call immediately after the runner's existing direct reset_oem_attempt call.
# Do not wrap that reset in an if/||: doing so disables its internal errexit.
wootc_layer_reset_observed() {
    wootc_layer_record assertion infrastructure fixture-reset reset-completed
}

# guest-info is read-only, so asking again replays nothing (#40). One 5 s
# try was not enough on a Windows 10 guest that had just booted from a
# months-old base image: the agent answered the identity probe and the clock
# set, then missed the 5 s guest-info window, and the cell ended inconclusive
# before any product step (runs 48738489666, 48744462617).
#
# When every try misses, the channel is reopened once and asked once more. The
# VM is never reset, and output of a call that failed is never used.
wootc_layer_qga() {
    local observed="" attempt rc=0 reason="" errors reconnect="" probe_log=/dev/null
    local tries="${WOOTC_LAYER_QGA_TRIES:-6}" per_try="${WOOTC_LAYER_QGA_TIMEOUT:-10}"
    local pause="${WOOTC_LAYER_QGA_PAUSE:-5}"
    [ -z "${ARTIFACT_DIR:-}" ] || probe_log="$ARTIFACT_DIR/guest-info-probe.txt"
    errors=$(mktemp "${TMPDIR:-/tmp}/wootc-guest-info.XXXXXX") || errors=/dev/null
    for ((attempt = 1; attempt <= tries + 1; attempt++)); do
        if [ "$attempt" -gt "$tries" ]; then
            if qga_reconnect_cycle; then
                reconnect="the channel reopened"
            else
                reconnect="the channel did not reopen"
            fi
        fi
        rc=0
        observed=$(WOOTC_QGA_CALL_TIMEOUT="$per_try" qga_call info 2>"$errors") || { rc=$?; observed=""; }
        [ -z "$observed" ] || break
        reason="exit $rc: $(wootc_safe_reason < "$errors")"
        printf 'attempt %s%s: %s\n' "$attempt" "${reconnect:+ (after the reconnect)}" "$reason" >> "$probe_log" || true
        if [ "$attempt" -lt "$tries" ] && [ "$pause" -gt 0 ]; then sleep "$pause"; fi
    done
    [ "$errors" = /dev/null ] || rm -f "$errors"
    if [ -z "$observed" ]; then
        wootc_layer_failure qga-control infrastructure guest-info-unavailable \
            "$((tries + 1)) attempts; last: $reason; reconnect: $reconnect" || return 1
        return 1
    fi
    if [ -n "$reconnect" ]; then
        warn "guest-info answered only after a guest-agent reconnect ($tries missed tries; last: $reason)"
    fi
    if ! printf '%s' "$observed" | python3 "$WOOTC_LAYER_EVIDENCE_BACKEND" qga >/dev/null; then
        wootc_layer_failure qga-control infrastructure guest-info-rejected || return 1
        return 1
    fi
    # guest-info is control-plane evidence, NOT Windows/Linux identity or a
    # successful install, so never records a product assertion.
    wootc_layer_record assertion infrastructure qga-control guest-info-observed
}

wootc_layer_oem() { # <actual e2e-setup-complete.txt content, CRLF normalized>
    [ -n "${RUN_ID:-}" ] && [ "$1" = "$RUN_ID" ] || return 1
    wootc_layer_record assertion product windows-oem current-run-staged
}

# The route names the handoff that this run must have recorded since its last
# reset: oem = layer-windows-oem, gui = gui-install (the app window), engine =
# engine-install-armed (run-e2e.sh --engine-install, which opens no window).
wootc_layer_deployer() { # <oem|gui|engine> <actual OEM marker|empty for gui and engine> <started JSON path> <lifecycle JSON path>
    local observation
    if ! observation=$(python3 "$WOOTC_LAYER_EVIDENCE_BACKEND" deployer \
        "${WOOTC_RESULT_LEDGER:?}" "${RUN_ID:?}" "$1" "$2" "${IMAGE_REF:?}" \
        "${RUN_STARTED_AT:?}" "$3" "$4"); then
        # Only a fixed code is published. A validator that died gave none.
        case "$observation" in
            no-current-handoff|image-mismatch|stale-or-misordered-time|wrong-lifecycle-writer|no-lifecycle-state) ;;
            *) observation=evidence-unreadable ;;
        esac
        wootc_layer_failure deployer infrastructure "$observation" || return 1
        return 1
    fi
    if [ "$observation" = deployer-failed ]; then
        wootc_layer_failure deployer product lifecycle-failed || return 1
        return 1
    fi
    [ "$observation" = deployer-observed ] || return 2
    wootc_layer_record assertion product deployer lifecycle-observed
}
