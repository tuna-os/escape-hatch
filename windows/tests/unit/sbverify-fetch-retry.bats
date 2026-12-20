#!/usr/bin/env bats
# sbverify-fetch-retry.bats — a flaky network must not fail the verifier build.
#
# build-sbverify.sh fetches sbsigntools and ccan from kernel.org and GitHub.
# One dropped connection used to fail the whole job. Each fetch retries now.
# A mocked git fails the first fetches; its checkout stops the script after
# the fetch under test, so no real build runs.

setup() {
    REPO_ROOT="$(cd "$BATS_TEST_DIRNAME/../.." && pwd)"
    SCRIPT="$REPO_ROOT/packaging/build-sbverify.sh"
    MOCK_BIN="$BATS_TEST_TMPDIR/bin"
    GIT_LOG="$BATS_TEST_TMPDIR/git.log"
    mkdir -p "$MOCK_BIN"
    : > "$GIT_LOG"
    cat > "$MOCK_BIN/git" <<'MOCK'
#!/bin/bash
echo "$*" >> "$GIT_LOG"
case "$*" in
*" fetch "*)
    n=$(grep -c ' fetch ' "$GIT_LOG")
    # Fetches before MOCK_OK_FROM fail; the rest succeed.
    if [ "$n" -lt "${MOCK_OK_FROM:-1}" ]; then exit 128; fi
    ;;
*" checkout "*) exit 97 ;;
esac
exit 0
MOCK
    chmod +x "$MOCK_BIN/git"
    export GIT_LOG PATH="$MOCK_BIN:$PATH" SBVERIFY_FETCH_DELAY=0
}

@test "a failed sbsigntools fetch is retried until it succeeds" {
    MOCK_OK_FROM=3 run "$SCRIPT" "$BATS_TEST_TMPDIR/out"
    [ "$status" -eq 97 ]
    [ "$(grep -c ' fetch ' "$GIT_LOG")" -eq 3 ]
}

@test "the ccan fetch is retried too" {
    # Fetch 1 (sbsigntools) works; the checkout stop is replaced so the
    # script reaches ccan: succeed on checkout of sbsigntools only.
    cat > "$MOCK_BIN/git" <<'MOCK'
#!/bin/bash
echo "$*" >> "$GIT_LOG"
case "$*" in
*" fetch "*)
    # sbsigntools fetch is #1; ccan fails twice (#2, #3), works on #4.
    n=$(grep -c ' fetch ' "$GIT_LOG")
    if [ "$n" -eq 2 ] || [ "$n" -eq 3 ]; then exit 128; fi
    ;;
*"rev-parse HEAD"*) echo db731f0c4dd75e112e2abdfbe9443065742e58c3 ;;
*"ls-tree"*) printf '160000 commit b1f28e17227f2320d07fe052a8a48942fe17caa5\tlib/ccan.git\n' ;;
esac
case "$*" in
*"lib/ccan.git checkout"*) exit 97 ;;
esac
exit 0
MOCK
    run "$SCRIPT" "$BATS_TEST_TMPDIR/out"
    [ "$status" -eq 97 ]
    [ "$(grep -c ' fetch ' "$GIT_LOG")" -eq 4 ]
}

@test "the build fails once every fetch attempt has failed" {
    MOCK_OK_FROM=99 run "$SCRIPT" "$BATS_TEST_TMPDIR/out"
    [ "$status" -ne 0 ]
    [ "$status" -ne 97 ]
    [ "$(grep -c ' fetch ' "$GIT_LOG")" -eq 5 ]
}
