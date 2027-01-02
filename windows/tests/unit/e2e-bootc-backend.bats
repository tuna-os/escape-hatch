#!/usr/bin/env bats
# e2e-bootc-backend.bats — the test-only E2E switch for wootc.backend=bootc
# (docs/adr/0001): matrix opt, workflow, run-e2e.sh, guest setup.

setup() {
    REPO_ROOT="$(cd "$BATS_TEST_DIRNAME/../.." && pwd)"
    E2E="$REPO_ROOT/tests/e2e"
    T="$BATS_TEST_TMPDIR"
    LINE='[wootc] Running bootc install (wootc.backend=bootc, unproven) — fisherman is not used...'
}

# validate <value> — run-e2e.sh's own reading of WOOTC_E2E_BACKEND.
validate() {
    WOOTC_E2E_BACKEND="$1" bash -c '
        set -euo pipefail
        fail() { echo "$*"; }
        eval "$(sed -n "/^E2E_BACKEND=/,/^esac/p" "$1")"
        echo "backend=$E2E_BACKEND"
    ' _ "$E2E/run-e2e.sh"
}

@test "run-e2e.sh accepts an empty, auto or bootc backend and nothing else" {
    [ "$(validate '')" = backend=auto ]
    [ "$(validate auto)" = backend=auto ]
    [ "$(validate bootc)" = backend=bootc ]
    run validate fisherman
    [ "$status" -eq 2 ]
}

# karg <Backend> — setup-wootc.ps1 adds the karg only for an explicit bootc.
@test "the guest setup passes the switch only when the config asks for it" {
    grep -qF 'printf '\''Backend=%s\n'\'' "$E2E_BACKEND"' "$E2E/run-e2e.sh"
    grep -qF 'if ($Backend -eq "bootc") { $WootcKargs += " wootc.backend=bootc" }' "$E2E/setup-wootc.ps1"
    grep -qF '$setupArgs.Backend = $cfg.Backend' "$E2E/oem/run-wootc-e2e.ps1"
    [ "$(grep -c 'wootc\.backend=' "$E2E/setup-wootc.ps1")" -le 2 ]
}

@test "the deployer's line on the serial or in deployer.log proves the bootc path" {
    source "$E2E/lib/bootc-backend.sh"
    echo "$LINE" >"$T/serial"
    : >"$T/persisted"
    wootc_bootc_backend_ran "$T/serial" "$T/persisted"
    wootc_bootc_backend_ran "$T/persisted" "$T/serial"
    wootc_bootc_backend_ran "$T/missing" "$T/serial"
}

@test "a fisherman deploy, or no log at all, does not prove it" {
    source "$E2E/lib/bootc-backend.sh"
    echo '[wootc] Running fisherman — this pulls the image and deploys it...' >"$T/serial"
    run wootc_bootc_backend_ran "$T/serial" "$T/missing"
    [ "$status" -ne 0 ]
    run wootc_bootc_backend_ran "$T/missing"
    [ "$status" -ne 0 ]
}

@test "the line the harness wants is the one deploy.sh logs" {
    source "$E2E/lib/bootc-backend.sh"
    grep -F 'log "' "$REPO_ROOT/payload/deployer/deploy.sh" | grep -qF -- "$WOOTC_BOOTC_BACKEND_LINE"
}

@test "the workflows and run-matrix.sh carry the backend opt" {
    local wf="$REPO_ROOT/../.github/workflows"
    grep -qF 'backend: ${{ matrix.backend }}' "$wf/windows-e2e-matrix.yml"
    grep -qF 'WOOTC_E2E_BACKEND: ${{ inputs.backend }}' "$wf/windows-e2e-hosted.yml"
    grep -qF 'WOOTC_E2E_BACKEND=' "$E2E/run-matrix.sh"
}

@test "the matrix has a btrfs cell on the bootc path, in the PR smoke set" {
    local name=fedora-gnome-win11pro-btrfs-bootc-backend
    grep -Pq "^smoke\t$name\tghcr.io/tuna-os/bonito:gnome\t11\tpro\t\S+\tfilesystem=btrfs,backend=bootc$" "$E2E/matrix.tsv"
    grep -qF "'$name'," "$REPO_ROOT/../.github/workflows/windows-e2e-matrix.yml"
}

@test "the matrix has a composefs cell on the bootc path, in the PR smoke set" {
    local name=bluefin-dakota-win11pro-bootc-backend
    grep -Pq "^smoke\t$name\tghcr.io/projectbluefin/dakota:stable\t11\tpro\t\S+\tbackend=bootc$" "$E2E/matrix.tsv"
    grep -qF "'$name'," "$REPO_ROOT/../.github/workflows/windows-e2e-matrix.yml"
}

@test "the matrix has a LUKS cell on the bootc path, in the PR smoke set" {
    local name=el10-gnome-win11pro-luks-bootc-backend
    local wf="$REPO_ROOT/../.github/workflows/windows-e2e-matrix.yml"
    grep -Pq "^smoke\t$name\tghcr.io/tuna-os/yellowfin:gnome\t11\tpro\t\S+\tluks=on,backend=bootc$" "$E2E/matrix.tsv"
    grep -qF "'$name'," "$wf"
    grep -qF 'luks_passphrase: ${{ matrix.luks_passphrase }}' "$wf"
    grep -qF "*luks=on*) echo '--luks-passphrase'" "$E2E/run-matrix.sh"
}

@test "the guest setup passes the scripted passphrase to the deployer" {
    grep -qF '$setupArgs.LuksPassphrase = $cfg.LuksPassphrase' "$E2E/oem/run-wootc-e2e.ps1"
    grep -qF 'wootc.luks=luks-passphrase wootc.luks-passphrase=$LuksPassphrase' "$E2E/setup-wootc.ps1"
}

# config <LUKS_INSTALL> <GUI_INSTALL> — run-e2e.sh's own config block.
config() {
    LUKS_INSTALL="$1" GUI_INSTALL="$2" SCRIPT_DIR="$E2E" PYTHON_BIN=python3 bash -c '
        set -euo pipefail
        eval "$(sed -n "/# The scripted passphrase/,/^    fi/p" "$1")"
    ' _ "$E2E/run-e2e.sh"
}

@test "only a script-mode passphrase run writes the passphrase into the guest config" {
    [ "$(config true false)" = "LuksPassphrase=$(python3 "$E2E/gui-drive-directive.py" --luks-passphrase)" ]
    [ -z "$(config true true)" ]
    [ -z "$(config false false)" ]
}

# graduate_validate <value> [phase3] — run-e2e.sh's reading of WOOTC_E2E_GN_BACKEND.
graduate_validate() {
    WOOTC_E2E_GN_BACKEND="$1" RUN_PHASE3="${2:-false}" bash -c '
        set -euo pipefail
        fail() { echo "$*"; }
        eval "$(sed -n "/^E2E_GN_BACKEND=/,/^fi$/p" "$1")"
        echo "gn=$E2E_GN_BACKEND"
    ' _ "$E2E/run-e2e.sh"
}

@test "run-e2e.sh takes an empty, auto or bootc Graduate backend and nothing else" {
    [ "$(graduate_validate '')" = gn=auto ]
    [ "$(graduate_validate auto)" = gn=auto ]
    [ "$(graduate_validate bootc true)" = gn=bootc ]
    run graduate_validate fisherman true
    [ "$status" -eq 2 ]
}

@test "the Graduate bootc switch without --phase3 fails early" {
    run graduate_validate bootc false
    [ "$status" -eq 2 ]
}

@test "the harness knows the line Graduate logs for the bootc path" {
    source "$E2E/lib/bootc-backend.sh"
    printf '[wootc-go-native] Installing img onto /dev/sdb as xfs (wipes /dev/sdb only) via bootc…\n' >"$T/p"
    printf '[wootc-go-native] Installing img onto /dev/sdb as xfs (wipes /dev/sdb only) via fisherman…\n' >"$T/f"
    wootc_gn_bootc_backend_ran "$T/p"
    run wootc_gn_bootc_backend_ran "$T/f"
    [ "$status" -ne 0 ]
    run wootc_gn_bootc_backend_ran "$T/missing"
    [ "$status" -ne 0 ]
    grep -qF 'Installing $img onto $target as $filesystem' "$REPO_ROOT/payload/migration/wootc-go-native"
}

@test "the workflows pass the Graduate backend through env" {
    local wf="$REPO_ROOT/../.github/workflows"
    grep -qF 'WOOTC_E2E_GN_BACKEND: ${{ inputs.graduate_backend }}' "$wf/windows-e2e-hosted.yml"
    grep -qF 'graduate_backend: ${{ github.event.inputs.graduate_backend' "$wf/windows-e2e-nightly.yml"
}

# dispatch <request content> — the dispatcher on a copy whose /run and
# /var/usrlocal paths point into $T, with wootc-go-native stubbed.
dispatch() {
    local d="$T/d"; mkdir -p "$d/bin"
    sed -e "s#/run/#$d/#g" -e "s#/var/usrlocal/bin#$d/bin#g" -e 's#\[\[ -b "\$target" \]\]#true#' \
        "$REPO_ROOT/payload/migration/wootc-e2e-phase3-dispatch" >"$d/dispatch"
    printf '#!/bin/bash\n[[ "$1" == migrate ]] || exit 0\necho "migrate $* backend=${WOOTC_GN_BACKEND:-unset}" >>%q\n' "$d/migrated" >"$d/bin/wootc-go-native"
    printf '#!/bin/bash\n' >"$d/bin/lsblk"
    chmod +x "$d/bin/wootc-go-native" "$d/bin/lsblk"
    printf '%b' "$1" >"$d/wootc-e2e-phase3.request"
    PATH="$d/bin:$PATH" run bash "$d/dispatch"
}

@test "the dispatcher with no second line runs the migration as it always did" {
    dispatch '/dev/sdb\n'
    [ "$status" -eq 0 ]
    grep -q 'migrate --to-disk /dev/sdb --execute backend=unset' "$T/d/migrated"
    grep -q '^EXIT=0$' "$T/d/wootc-e2e-phase3.result"
}

@test "the dispatcher treats backend=fisherman as no second line" {
    dispatch '/dev/sdb\nbackend=fisherman\n'
    [ "$status" -eq 0 ]
    grep -q 'backend=unset' "$T/d/migrated"
}

@test "the dispatcher sets WOOTC_GN_BACKEND=bootc for the migrate call on backend=bootc" {
    dispatch '/dev/sdb\nbackend=bootc\n'
    [ "$status" -eq 0 ]
    grep -q 'migrate --to-disk /dev/sdb --execute backend=bootc' "$T/d/migrated"
    grep -q 'bootc' "$T/d/wootc-e2e-phase3.progress"
}

@test "the dispatcher refuses any other request before it starts a migration" {
    local req
    for req in '/dev/sdb\nbackend=composefs\n' '/dev/sdb\nbackend=bootc\nx\n' '/dev/sdb\n\nbackend=bootc\n' '/dev/sdb\nbackend=bootc extra\n' '/dev/sdb\n\n' '/dev/sdb\n\n\n\nbackend=bootc\n' '/dev/sdb\nbackend=bootc\n\n'; do
        rm -rf "$T/d"
        dispatch "$req"
        [ "$status" -eq 67 ]
        [ ! -e "$T/d/migrated" ]
        grep -q '^ERROR=' "$T/d/wootc-e2e-phase3.result"
    done
}

@test "the dispatcher answers an empty or missing request instead of crashing" {
    dispatch ''
    [ "$status" -ne 0 ]
    [ ! -e "$T/d/migrated" ]
    grep -q '^ERROR=' "$T/d/wootc-e2e-phase3.result"
    grep -q '^EXIT=' "$T/d/wootc-e2e-phase3.result"
    [ ! -e "$T/d/wootc-e2e-phase3.request" ]
    rm -rf "$T/d"
    dispatch ''
    rm -f "$T/d/wootc-e2e-phase3.request" "$T/d/wootc-e2e-phase3.result"
    PATH="$T/d/bin:$PATH" run bash "$T/d/dispatch"
    [ "$status" -ne 0 ]
    [ ! -e "$T/d/migrated" ]
    grep -q '^EXIT=' "$T/d/wootc-e2e-phase3.result"
}

@test "the harness writes the request atomically, with the backend line only for bootc" {
    local f="$E2E/run-e2e.sh"
    grep -qF "P3_BACKEND_LINE=\"'backend=bootc'\"" "$f"
    grep -F 'wootc-e2e-phase3.request.tmp' "$f" | grep -qF 'mv -f /run/wootc-e2e-phase3.request.tmp /run/wootc-e2e-phase3.request'
    ! grep -E '> /run/wootc-e2e-phase3\.request"' "$f"
}

@test "the harness checks the migration exit before the bootc path proof" {
    local f="$E2E/run-e2e.sh" exit_ln proof_ln
    exit_ln=$(grep -n "grep -q '^EXIT=0\$'" "$f" | head -1 | cut -d: -f1)
    proof_ln=$(grep -n 'wootc_gn_bootc_backend_ran "\$ARTIFACT_DIR/phase3-progress.log"' "$f" | head -1 | cut -d: -f1)
    [ -n "$exit_ln" ] && [ -n "$proof_ln" ]
    [ "$exit_ln" -lt "$proof_ln" ]
}
