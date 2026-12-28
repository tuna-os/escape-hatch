#!/usr/bin/env bats
# compose-startup.bats — container startup must fail fast and attributably.
#
# compose.yml references localhost/wootc-e2e-windows-ssh:latest, an image that
# only exists because build-ssh-image.sh made it LOCALLY. On a host that never
# built it — a fresh GitHub hosted runner, or a laptop after
# `podman system prune -af` — compose reads "localhost/..." as a REGISTRY and
# tries to pull over HTTPS from localhost:443:
#
#   initializing source docker://localhost/wootc-e2e-windows-ssh:latest:
#   pinging container registry localhost: dial tcp [::1]:443: connection refused
#   Error: no container with name or ID "wootc-e2e-windows" found
#
# That is how the first hosted-runner E2E failed, and a kanpur run after I
# pruned its images. In BOTH cases the real error was buried: compose_up_windows
# was called with its return value ignored, so the script printed "Container
# started" and then polled 15 minutes for a QEMU that could never appear,
# finally reporting "QEMU did not start" — which points at entirely the wrong
# thing.
#
# Two fixes, both pinned here: build the image before compose needs it, and
# never claim the container started without checking that it exists.

setup() {
    REPO_ROOT="$(cd "$BATS_TEST_DIRNAME/../.." && pwd)"
    E2E="$REPO_ROOT/tests/e2e/run-e2e.sh"
    MODULE="$REPO_ROOT/tests/e2e/lib/vm-start.sh"
}

@test "run-e2e.sh is syntactically valid" {
    run bash -n "$E2E"
    [ "$status" -eq 0 ]
}

@test "the ssh image is built BEFORE compose needs it" {
    grep -q '^ensure_ssh_image()' "$MODULE"
    # called at the top of compose_up_windows, before pick_free_ports
    local body
    body=$(sed -n '/^compose_up_windows()/,/^}/p' "$MODULE")
    echo "$body" | grep -q 'ensure_ssh_image || return 1'
}

@test "a failed image build aborts instead of proceeding" {
    local body
    body=$(sed -n '/^ensure_ssh_image()/,/^}/p' "$MODULE")
    echo "$body" | grep -q 'build-ssh-image.sh failed'
    echo "$body" | grep -q 'return 1'
}

@test "the build is verified to have actually produced the image" {
    # A build script exiting 0 without producing the image is the same class of
    # lie as compose exiting 0 without creating the container.
    sed -n '/^ensure_ssh_image()/,/^}/p' "$MODULE" | grep -q 'build completed but .* still absent'
}

@test "compose_up_windows's return value is NOT ignored" {
    # `compose_up_windows` bare on its own line was the original bug.
    run grep -nE '^compose_up_windows$' "$E2E"
    [ "$status" -ne 0 ]
    grep -q 'if ! compose_up_windows; then' "$E2E"
}

@test "container existence is verified even when compose reports success" {
    # podman-compose can exit 0 without creating the container, so the exit
    # status alone is not evidence.
    grep -q 'wootc_vm_call container exists "\$CONTAINER_NAME"' "$E2E"
    grep -q 'compose reported success but' "$E2E"
}

@test "the failure message names the actual cause and the fix" {
    # "QEMU did not start within 15 minutes" sent debugging to the wrong place
    # twice. The message must name the missing image and the rebuild command.
    grep -q 'build-ssh-image.sh' "$E2E"
    grep -q "compose tried to pull 'localhost" "$E2E"
}

@test "startup failure exits rather than falling through to the QEMU wait" {
    local block
    block=$(sed -n '/if ! compose_up_windows; then/,/^fi$/p' "$E2E")
    echo "$block" | grep -q 'exit 1'
}

@test "a failed podman-compose install shows its error and falls back" {
    # The install is pinned by hash (#118). A changed package must leave a trace.
    local bash_bin
    bash_bin=$(command -v bash)
    mkdir "$BATS_TEST_TMPDIR/bin"
    printf '#!%s\necho "HASH-MISMATCH $*" >&2\nexit 1\n' "$bash_bin" > "$BATS_TEST_TMPDIR/bin/python3"
    chmod +x "$BATS_TEST_TMPDIR/bin/python3"
    {
        echo 'set -euo pipefail; info() { echo "$*"; }; warn() { echo "WARN $*"; }'
        echo 'DOCKER=podman; SCRIPT_DIR=/e2e'
        sed -n '/^# Bootstrap podman-compose/,/^\$COMPOSE /p' "$E2E" | sed '$d'
        echo 'echo "COMPOSE=$COMPOSE"'
    } > "$BATS_TEST_TMPDIR/bootstrap.sh"
    # Only the stub is on PATH: the host may have a podman-compose of its own.
    HOME="$BATS_TEST_TMPDIR" PATH="$BATS_TEST_TMPDIR/bin" run "$bash_bin" "$BATS_TEST_TMPDIR/bootstrap.sh"
    [ "$status" -eq 0 ]
    [[ "$output" == *"HASH-MISMATCH"*"--require-hashes"* ]]
    [[ "$output" == *"WARN "* ]]
    [[ "$output" == *"COMPOSE=podman compose"* ]]
}
