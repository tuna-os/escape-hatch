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
