# shellcheck shell=bash
# The proof of a backend=bootc cell (docs/adr/0001): the deployer's own line.
# Without it a lost switch would install with fisherman and pass.

WOOTC_BOOTC_BACKEND_LINE='Running bootc install (wootc.backend=bootc'

# wootc_bootc_backend_ran <log>... — true if any readable log has the line. The
# serial feed can lose it across the reboot, so deployer.log counts as well.
wootc_bootc_backend_ran() {
    local log
    for log in "$@"; do
        if [ -r "$log" ] && grep -aqF -- "$WOOTC_BOOTC_BACKEND_LINE" "$log"; then
            return 0
        fi
    done
    return 1
}
