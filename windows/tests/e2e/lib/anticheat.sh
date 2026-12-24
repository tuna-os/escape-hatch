# shellcheck shell=bash
# Source-only: Easy Anti-Cheat v2 readiness of the installed Bazzite (#112).
# Uses qga_call, step, info and warn of run-e2e.sh.

anticheat_header() {
    printf 'date=%s\nimage_ref=%s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$1"
    printf 'escape_hatch_commit=%s\nescape_hatch_ref=%s\n' "${GITHUB_SHA:-unknown}" "${GITHUB_REF_NAME:-unknown}"
}

# anticheat_not_observed <image-ref> <reason> — the record of a check that
# could not be run at all. Like anticheat_observe, it never stops the run.
anticheat_not_observed() {
    {
        anticheat_header "$1"
        printf 'reason=%s\nanticheat_verdict=not_observed\n' "$2"
    } > "$ARTIFACT_DIR/anticheat.txt" || { warn "Could not write $ARTIFACT_DIR/anticheat.txt"; return 0; }
    warn "check-anticheat was not run: $2"
}

# anticheat_observe <image-ref> [<firstboot-settled>] — runs
# `ujust check-anticheat` in the booted Phase-2 Linux and keeps the full output
# in $ARTIFACT_DIR/anticheat.txt. It never stops the run: the "Show EAC
# readiness" step of windows-e2e-hosted.yml reports the verdict, which is the
# last line of the record:
#   all_passed           the recipe finished and says that every check passed
#   requirements_failed  the recipe finished; anticheat_failed= names each one
#   not_observed         no complete result, so no claim either way
# The recipe exits 0 when requirements fail, so its exit status only says
# whether it finished. The result comes from its [FAIL] and summary lines.
# <firstboot-settled> is recorded when given: "no" marks a check that ran on a
# boot that never reported settled.
# The lines before the recipe's output say why its lockdown check failed (#735):
# cmdline= (is lockdown=integrity there?), lockdown= (the active mode is in
# brackets), sb_state= (mokutil), efi_secureboot= (the firmware variable, 1 is
# on) and dmesg: (the kernel's own lockdown and Secure Boot lines). A value that
# the guest could not read is "unreadable", never an error text or an empty value.
# iommu= lists the IOMMUs that the guest kernel uses, or "none" (#734). With
# "none", the recipe's IOMMU check measured the VM and not the install.
anticheat_observe() {
    local image_ref="$1" settled="${2:-}" record="$ARTIFACT_DIR/anticheat.txt" out rc=0 failed verdict=not_observed
    step "Easy Anti-Cheat v2: ujust check-anticheat on the installed system..."
    # shellcheck disable=SC2016  # expanded in the guest
    out=$(WOOTC_QGA_CALL_TIMEOUT=300 qga_call exec /bin/sh -c '
printf "kernel=%s\n" "$(uname -r)"
v=$(cat /proc/cmdline 2>/dev/null)
printf "cmdline=%s\n" "${v:-unreadable}"
sed -n "s/^\(OSTREE_VERSION\|IMAGE_VERSION\)=/os_release_&/p" /etc/os-release
if v=$(ls /sys/class/iommu 2>/dev/null); then v=${v:-none}; else v=unreadable; fi
printf "iommu=%s\n" "$(printf %s "$v" | tr "\n" " ")"
v=$(cat /sys/kernel/security/lockdown 2>/dev/null)
printf "lockdown=%s\n" "${v:-unreadable}"
v=$(mokutil --sb-state 2>/dev/null) || v=
case "$v" in
    "SecureBoot enabled"*|"SecureBoot disabled"*) ;;
    *) v=unreadable ;;
esac
printf "sb_state=%s\n" "$(printf %s "$v" | tr "\n" " ")"
v=$(od -An -tu1 -j4 -N1 /sys/firmware/efi/efivars/SecureBoot-8be4df61-93ca-11d2-aa0d-00e098032b8c 2>/dev/null | tr -d " ")
printf "efi_secureboot=%s\n" "${v:-unreadable}"
if v=$(dmesg 2>/dev/null); then
    v=$(printf "%s\n" "$v" | grep -iE "lockdown|locked down|secure ?boot" | head -n 40)
    printf "%s\n" "${v:-no lockdown or Secure Boot line}" | sed "s/^/dmesg: /"
else
    echo "dmesg: unreadable"
fi
echo "--- ujust check-anticheat ---"
timeout 240 ujust check-anticheat </dev/null 2>&1
printf "\nujust_exit=%s\n" "$?"' 2>/dev/null) || rc=$?
    # Colour codes would hide the [PASS] and [FAIL] labels.
    out=$(printf '%s\n' "$out" | tr -d '\r' | sed -E $'s/\x1b(\\[[0-9;]*[A-Za-z]|\\(B)//g')
    # The requirement, with the first line of the recipe's explanation.
    failed=$(printf '%s\n' "$out" | awk '
        function flush() { if (name != "") print "anticheat_failed=" name; name = "" }
        name != "" && /^ +[^ ]/ { sub(/^ +/, ""); name = name ": " $0; flush(); next }
        { flush() }
        /^\[FAIL\] / { name = substr($0, 8) }
        END { flush() }')
    if [ "$rc" -eq 0 ] && grep -qx 'ujust_exit=0' <<<"$out"; then
        if [ -n "$failed" ]; then
            verdict=requirements_failed
        elif grep -qE '^All [0-9]+ checks passed' <<<"$out"; then
            verdict=all_passed
        fi
    fi
    {
        anticheat_header "$image_ref"
        [ -z "$settled" ] || printf 'firstboot_settled=%s\n' "$settled"
        printf '%s\n' "$out"
        [ "$rc" -eq 0 ] || printf 'qga_exit=%s\n' "$rc"
        [ -z "$failed" ] || printf '%s\n' "$failed"
        printf 'anticheat_verdict=%s\n' "$verdict"
    } > "$record" || { warn "Could not write $record"; return 0; }
    while IFS= read -r out; do
        info "check-anticheat: $out"
    done < "$record"
}
