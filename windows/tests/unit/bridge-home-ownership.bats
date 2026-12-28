#!/usr/bin/env bats
# Issue #73: wootc-mount-user-dirs runs as root. On a home with no ~/.config
# (an image whose /etc/skel has none), its Windows-drive bookmark did
# `mkdir -p ~/.config/gtk-3.0` and chowned only gtk-3.0, so ~/.config stayed
# root-owned. Every per-user import after it then failed: apps, Office, fonts,
# SSH, picture, browsers and apply-look. Each directory the unit creates in a
# home must belong to the home's owner. The owner must create it: a chown by
# root in a home that the account controls can be sent to another file.
#
# The test runs unprivileged, so stubs record each chown in the home, and
# whether each directory was created through setpriv. The Windows profile name
# (Docker) differs from the Linux account, as in the E2E run that found the
# bug.

setup() {
    ROOT="$(cd "$BATS_TEST_DIRNAME/../.." && pwd)"
    T="$BATS_TEST_TMPDIR"
    STUBDIR="$T/bin"; mkdir -p "$STUBDIR"
    printf '#!/bin/sh\ntrue\n' >"$STUBDIR/.probe"; chmod +x "$STUBDIR/.probe"
    if ! "$STUBDIR/.probe" 2>/dev/null; then
        STUBDIR="$HOME/.cache/wootc-bats-home-owner.$$"; mkdir -p "$STUBDIR"
        printf '#!/bin/sh\ntrue\n' >"$STUBDIR/.probe"; chmod +x "$STUBDIR/.probe"
        "$STUBDIR/.probe" 2>/dev/null || { echo "FATAL: no executable stub dir" >&2; return 1; }
    fi
    ME=$(id -un)
    export CHOWNED="$T/chowned" ME
    export WOOTC_HOST="$T/private/wootc-host" WOOTC_HOME_ROOT="$T/home"
    export WOOTC_PROFILE_MAP="$T/profile-map.tsv"
    HOMEDIR="$WOOTC_HOME_ROOT/$ME"; export HOMEDIR
    mkdir -p "$WOOTC_HOST/Users/Docker/Documents" "$HOMEDIR"
    printf 'Docker\t%s\n' "$ME" >"$WOOTC_PROFILE_MAP"
    printf '#!/bin/bash\n' >"$STUBDIR/mount"
    printf '#!/bin/bash\n' >"$STUBDIR/umount"
    printf '#!/bin/bash\n[[ "${*: -1}" == */wootc-host ]]\n' >"$STUBDIR/mountpoint"
    printf '#!/bin/bash\n[[ "$1 $2" == "passwd $ME" ]] && echo "$ME:x:$(id -u):$(id -g)::$HOMEDIR:/bin/bash"\n' >"$STUBDIR/getent"
    # Record every path in the home that the unit changes the owner of.
    cat >"$STUBDIR/chown" <<'EOF'
#!/bin/bash
for a in "$@"; do
    case "$a" in --) ;; -*) ;; *) [[ "$a" == "$HOMEDIR"/* ]] && printf '%s\n' "$a" >>"$CHOWNED" ;; esac
done
exit 0
EOF
    chmod +x "$STUBDIR"/*
    export PATH="$STUBDIR:$PATH"
}

teardown() {
    chmod -R u+rwx "$T" 2>/dev/null || true
    [[ "$STUBDIR" == "$HOME"/.cache/* ]] && rm -rf "$STUBDIR"
    return 0
}

# The bookmark files are in the home, and the account can put a symlink at
# their path. The unit is root. So the unit must not write or chown them as
# root: it writes them with the account's own uid, where a symlink gives the
# account nothing new.

# Report <uid>:<gid> as the owner of every home, and record what setpriv is
# asked to do before it runs the command.
other_owner() {
    local real_stat
    real_stat=$(PATH="${PATH#"$STUBDIR":}" command -v stat)
    cat >"$STUBDIR/stat" <<STUB
#!/bin/bash
[[ "\$1 \$2" == "-c %u:%g" ]] && { echo "$1"; exit 0; }
exec "$real_stat" "\$@"
STUB
    cat >"$STUBDIR/setpriv" <<'STUB'
#!/bin/bash
opts=()
while [[ "$1" == --* && "$1" != -- ]]; do opts+=("$1"); shift; done
shift
printf '%s\n' "${opts[*]} $1" >>"$SETPRIV_LOG"
AS_OWNER=1 exec "$@"
STUB
    # Record each directory that is created with the owner's uid.
    cat >"$STUBDIR/mkdir" <<STUB
#!/bin/bash
[[ -z "\${AS_OWNER:-}" ]] || printf '%s\n' "\${*: -1}" >>"\$OWNER_MKDIR_LOG"
exec "$(PATH="${PATH#"$STUBDIR":}" command -v mkdir)" "\$@"
STUB
    chmod +x "$STUBDIR/stat" "$STUBDIR/setpriv" "$STUBDIR/mkdir"
    export OWNER_MKDIR_LOG="$T/owner-mkdir.log"
    export SETPRIV_LOG="$T/setpriv.log"
}

@test "the home's owner creates every directory in a home without ~/.config" {
    [ "$(id -u)" -ge 1000 ] || skip "needs a uid >= 1000 account"
    [ ! -e "$HOMEDIR/.config" ]
    other_owner 4242:4343
    run bash "$ROOT/payload/migration/wootc-mount-user-dirs"
    [ "$status" -eq 0 ]
    # The bookmark parents exist, so the bookmark code ran.
    [ -d "$HOMEDIR/.config" ]
    [ -d "$HOMEDIR/.local/share" ]
    local d rel missing=""
    while IFS= read -r d; do
        rel="${d#"$HOMEDIR"/}"
        # The known folders are bind-mount points: the Windows folder covers them.
        case "$rel" in Documents|Pictures|Downloads|Music|Videos|Desktop) continue ;; esac
        grep -qxF "$d" "$OWNER_MKDIR_LOG" 2>/dev/null || missing+=" $rel"
    done < <(find "$HOMEDIR" -mindepth 1 -type d)
    [ -z "$missing" ] || { echo "not created by the home's owner:$missing"; return 1; }
}

@test "the unit never runs chown on a path in the home" {
    [ "$(id -u)" -ge 1000 ] || skip "needs a uid >= 1000 account"
    run bash "$ROOT/payload/migration/wootc-mount-user-dirs"
    [ "$status" -eq 0 ]
    [ -d "$HOMEDIR/.config/gtk-3.0" ]
    [ ! -s "$CHOWNED" ] || { echo "chown ran on:"; cat "$CHOWNED"; return 1; }
}

@test "the bookmark files are written in a home without ~/.config" {
    [ "$(id -u)" -ge 1000 ] || skip "needs a uid >= 1000 account"
    run bash "$ROOT/payload/migration/wootc-mount-user-dirs"
    [ "$status" -eq 0 ]
    [ -s "$HOMEDIR/.config/gtk-3.0/bookmarks" ]
    [ -s "$HOMEDIR/.local/share/user-places.xbel" ]
}

@test "the bookmarks are written with the uid and gid of the home's owner and no other group" {
    [ "$(id -u)" -ge 1000 ] || skip "needs a uid >= 1000 account"
    other_owner 4242:4343
    run bash "$ROOT/payload/migration/wootc-mount-user-dirs"
    [ "$status" -eq 0 ]
    [ "$(wc -l <"$SETPRIV_LOG")" -eq 1 ]
    grep -qxF -- "--reuid=4242 --regid=4343 --clear-groups bash" "$SETPRIV_LOG"
    # The command that setpriv ran is the one that wrote them.
    [ -s "$HOMEDIR/.config/gtk-3.0/bookmarks" ]
    [ -s "$HOMEDIR/.config/gtk-4.0/bookmarks" ]
    [ -s "$HOMEDIR/.local/share/user-places.xbel" ]
}

@test "no bookmark is written when the privilege drop is not available" {
    [ "$(id -u)" -ge 1000 ] || skip "needs a uid >= 1000 account"
    other_owner 4242:4343
    printf '#!/bin/bash\nexit 127\n' >"$STUBDIR/setpriv"
    run bash "$ROOT/payload/migration/wootc-mount-user-dirs"
    [ "$status" -eq 0 ]
    [ ! -e "$HOMEDIR/.config" ]
    [ ! -e "$HOMEDIR/.local" ]
}

@test "no bookmark is written in a home that root owns" {
    [ "$(id -u)" -ge 1000 ] || skip "needs a uid >= 1000 account"
    other_owner 0:0
    run bash "$ROOT/payload/migration/wootc-mount-user-dirs"
    [ "$status" -eq 0 ]
    [ ! -e "$SETPRIV_LOG" ]
    [ ! -e "$HOMEDIR/.config" ]
    [ ! -e "$HOMEDIR/.local" ]
}
