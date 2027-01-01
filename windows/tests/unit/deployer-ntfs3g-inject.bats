#!/usr/bin/env bats
# Run 53022970060 (#949): the Graduation boot's initramfs had ntfs-3g without
# libntfs-3g.so.93, so the Windows drive could not mount. The deployer's copy
# into the deployment must carry file contents, and a copy that cannot execute
# there must stop the deploy.

setup() {
    REPO_ROOT="$(cd "$BATS_TEST_DIRNAME/../.." && pwd)"
    DEPLOY="$REPO_ROOT/payload/deployer/deploy.sh"
    T="$BATS_TEST_TMPDIR"
    DEPLOY_ROOT="$T/root" HOST="$T/host" KVER=6.12.0-test
    mkdir -p "$HOST/bin" "$HOST/lib64" "$DEPLOY_ROOT/usr/lib/modules/$KVER"
    log() { echo "$*"; }
    err() { echo "$*"; }
    # shellcheck disable=SC1090
    source <(sed -n '/^inject_ntfs3g_closure()/,/^}/p;/^inject_deployer_ntfs3g()/,/^}/p;/^deployment_has_ntfs3()/,/^}/p;/^check_phase2_ntfs3g()/,/^}/p' "$DEPLOY")
}

@test "a symlinked library and binary arrive as files, not dangling links" {
    printf 'binary\n' > "$HOST/bin/ntfs-3g.real"
    chmod +x "$HOST/bin/ntfs-3g.real"
    ln -s ntfs-3g.real "$HOST/bin/ntfs-3g"
    printf 'library\n' > "$HOST/lib64/libntfs-3g.so.93.0.0"
    ln -s libntfs-3g.so.93.0.0 "$HOST/lib64/libntfs-3g.so.93"
    dso_closure() { echo "$HOST/lib64/libntfs-3g.so.93"; }
    PATH="$HOST/bin:$PATH" inject_deployer_ntfs3g
    local copy
    for copy in "$DEPLOY_ROOT/usr/local/sbin/ntfs-3g" "$DEPLOY_ROOT$HOST/lib64/libntfs-3g.so.93"; do
        [ -f "$copy" ]
        [ ! -L "$copy" ]
    done
    [ "$(cat "$DEPLOY_ROOT$HOST/lib64/libntfs-3g.so.93")" = library ]
}

@test "a dangling library link in the deployment is replaced" {
    printf '#!/bin/sh\n' > "$HOST/bin/ntfs-3g"
    chmod +x "$HOST/bin/ntfs-3g"
    printf 'library\n' > "$HOST/lib64/libntfs-3g.so.93"
    mkdir -p "$DEPLOY_ROOT$HOST/lib64"
    ln -s libntfs-3g.so.93.0.0 "$DEPLOY_ROOT$HOST/lib64/libntfs-3g.so.93"
    dso_closure() { echo "$HOST/lib64/libntfs-3g.so.93"; }
    PATH="$HOST/bin:$PATH" inject_deployer_ntfs3g
    [ "$(cat "$DEPLOY_ROOT$HOST/lib64/libntfs-3g.so.93")" = library ]
}

# A chroot that runs the deployment's binary by its path under the root.
stub_chroot() {
    mkdir -p "$T/bin" "$DEPLOY_ROOT/usr/local/sbin"
    printf '#!/bin/sh\nr=$1; shift; b=$1; shift; exec "$r$b" "$@"\n' > "$T/bin/chroot"
    chmod +x "$T/bin/chroot"
    PATH="$T/bin:$PATH"
}

deployed_ntfs3g() {
    printf '#!/bin/sh\n%s\n' "$1" > "$DEPLOY_ROOT/usr/local/sbin/ntfs-3g"
    chmod +x "$DEPLOY_ROOT/usr/local/sbin/ntfs-3g"
}

@test "an ntfs-3g that cannot execute in the deployment fails with the loader error" {
    stub_chroot
    deployed_ntfs3g 'echo "ntfs-3g: error while loading shared libraries: libntfs-3g.so.93" >&2; exit 127'
    run check_phase2_ntfs3g /usr/local/sbin/ntfs-3g
    [ "$status" -eq 1 ]
    [[ "$output" == *"[FAIL]"*"/usr/local/sbin/ntfs-3g"*"libntfs-3g.so.93"* ]]
}

@test "an ntfs-3g that runs passes, and a kernel ntfs3 needs none" {
    stub_chroot
    deployed_ntfs3g 'exit 0'
    run check_phase2_ntfs3g /usr/local/sbin/ntfs-3g
    [ "$status" -eq 0 ]
    deployed_ntfs3g 'exit 127'
    mkdir -p "$DEPLOY_ROOT/usr/lib/modules/$KVER/kernel/fs/ntfs3"
    : > "$DEPLOY_ROOT/usr/lib/modules/$KVER/kernel/fs/ntfs3/ntfs3.ko.xz"
    run check_phase2_ntfs3g /usr/local/sbin/ntfs-3g
    [ "$status" -eq 0 ]
}

# CONFIG_NTFS3_FS=y ships no ntfs3.ko file; either record of it is enough.
@test "a built-in ntfs3 listed in modules.builtin needs no runnable ntfs-3g" {
    stub_chroot
    deployed_ntfs3g 'exit 127'
    echo kernel/fs/ntfs3/ntfs3.ko > "$DEPLOY_ROOT/usr/lib/modules/$KVER/modules.builtin"
    run check_phase2_ntfs3g /usr/local/sbin/ntfs-3g
    [ "$status" -eq 0 ]
}

@test "a built-in ntfs3 shown only by the kernel config needs no runnable ntfs-3g" {
    stub_chroot
    deployed_ntfs3g 'exit 127'
    echo CONFIG_NTFS3_FS=y > "$DEPLOY_ROOT/usr/lib/modules/$KVER/config"
    run check_phase2_ntfs3g /usr/local/sbin/ntfs-3g
    [ "$status" -eq 0 ]
}

@test "a module that the config promises but the deployment lacks is not ntfs3" {
    echo CONFIG_NTFS3_FS=m > "$DEPLOY_ROOT/usr/lib/modules/$KVER/config"
    echo kernel/fs/ext4/ext4.ko > "$DEPLOY_ROOT/usr/lib/modules/$KVER/modules.builtin"
    run deployment_has_ntfs3
    [ "$status" -eq 1 ]
}

@test "with no ntfs-3g at all, only a kernel ntfs3 lets the deploy go on" {
    run check_phase2_ntfs3g ""
    [ "$status" -eq 1 ]
    [[ "$output" == *"[FAIL]"* ]]
    echo kernel/fs/ntfs3/ntfs3.ko > "$DEPLOY_ROOT/usr/lib/modules/$KVER/modules.builtin"
    run check_phase2_ntfs3g ""
    [ "$status" -eq 0 ]
}

# The deployer's libc is newer than the deployment's: a binary copied into
# /usr/local/sbin loads the deployment's libc and dies, so the closure must
# run through its own loader.
@test "an injected ntfs-3g runs through its own loader, not the deployment's libc" {
    stub_chroot
    # Re-root the wrapper's absolute paths, as a real chroot would.
    printf '#!/bin/sh\nr=$1; shift; b=$1; shift; exec sh -c "$(sed "s#/usr/local#$r/usr/local#g" "$r$b")" sh "$@"\n' > "$T/bin/chroot"
    printf 'real\n' > "$HOST/bin/ntfs-3g"
    chmod +x "$HOST/bin/ntfs-3g"
    printf '#!/bin/sh\n[ "$1" = --library-path ] || { echo "GLIBC_2.42 not found" >&2; exit 1; }\nshift 2; exit 0\n' > "$HOST/lib64/ld-linux-test.so.2"
    printf 'libc\n' > "$HOST/lib64/libc.so.6"
    dso_closure() { printf '%s\n' "$HOST/lib64/libc.so.6" "$HOST/lib64/ld-linux-test.so.2"; }
    PATH="$HOST/bin:$PATH" inject_deployer_ntfs3g
    [ -x "$DEPLOY_ROOT/usr/local/lib/wootc-ntfs3g/ld-linux-test.so.2" ]
    [ -f "$DEPLOY_ROOT/usr/local/lib/wootc-ntfs3g/libc.so.6" ]
    run check_phase2_ntfs3g /usr/local/sbin/ntfs-3g
    [ "$status" -eq 0 ]
}
