#!/usr/bin/env bats
# copy-windows-documents.bats — the BitLocker Documents copy
# (payload/migration/wootc-copy-windows-documents) run for real as the
# invoking user: bytes and modification times must survive the copy.

setup() {
    REPO_ROOT="$(cd "$BATS_TEST_DIRNAME/../.." && pwd)"
    COPY="$REPO_ROOT/payload/migration/wootc-copy-windows-documents"
    SOURCE="$BATS_TEST_TMPDIR/windows/Users/alice/Documents"
    HOME_DIR="$BATS_TEST_TMPDIR/home"
    mkdir -p "$SOURCE/Projekte 2025/deep" "$HOME_DIR"
    printf 'quarterly report\n' > "$SOURCE/Projekte 2025/deep/report.txt"
    printf 'notes\n' > "$SOURCE/notes.txt"
    touch -d '2019-03-14 15:09:26 UTC' "$SOURCE/Projekte 2025/deep/report.txt"
    touch -d '2020-07-01 08:00:00 UTC' "$SOURCE/notes.txt"
}

@test "copied documents keep their Windows bytes and modification times" {
    [ "$(id -u)" != 0 ] || skip "runs as its non-root owner"
    run bash "$COPY" "$SOURCE" "$HOME_DIR" "$(id -un)"
    [ "$status" -eq 0 ]
    copy="$HOME_DIR/Documents/From Windows"
    cmp "$SOURCE/Projekte 2025/deep/report.txt" "$copy/Projekte 2025/deep/report.txt"
    [ "$(stat -c %Y "$copy/Projekte 2025/deep/report.txt")" = "$(date -d '2019-03-14 15:09:26 UTC' +%s)" ]
    [ "$(stat -c %Y "$copy/notes.txt")" = "$(date -d '2020-07-01 08:00:00 UTC' +%s)" ]
    [ "$(stat -c %a "$copy/notes.txt")" = 600 ]
}

# --final (Remove Windows, #35 stage 4): just before C: goes, every Windows
# document must have an identical copy in Linux. The first copy is made
# once; what changed in Windows after it goes to a new folder.
@test "--final copies only what changed in Windows and keeps Linux edits" {
    [ "$(id -u)" != 0 ] || skip "runs as its non-root owner"
    run bash "$COPY" "$SOURCE" "$HOME_DIR" "$(id -un)"
    [ "$status" -eq 0 ]
    copy="$HOME_DIR/Documents/From Windows"
    # The person edits the copy in Linux, then changes and adds files in Windows.
    printf 'edited in Linux\n' > "$copy/notes.txt"
    printf 'quarterly report, revised in Windows\n' > "$SOURCE/Projekte 2025/deep/report.txt"
    printf 'new in Windows\n' > "$SOURCE/later.txt"
    run bash "$COPY" --final "$SOURCE" "$HOME_DIR" "$(id -un)"
    [ "$status" -eq 0 ]
    final="$HOME_DIR/Documents/From Windows (before Windows was removed)"
    cmp "$SOURCE/later.txt" "$final/later.txt"
    cmp "$SOURCE/Projekte 2025/deep/report.txt" "$final/Projekte 2025/deep/report.txt"
    # notes.txt in Windows is the original, which the Linux copy no longer
    # holds: it is copied too, and the Linux edit stays.
    cmp "$SOURCE/notes.txt" "$final/notes.txt"
    [ "$(cat "$copy/notes.txt")" = "edited in Linux" ]
    grep -qx 'kind=final' "$final/.wootc-import-complete"
    # Run again: everything has an identical copy now, nothing new is made.
    run bash "$COPY" --final "$SOURCE" "$HOME_DIR" "$(id -un)"
    [ "$status" -eq 0 ]
    [[ "$output" == *"already has an identical copy"* ]]
    [ ! -e "$final (2)" ]
}

@test "--final makes the first copy when the bridge never finished it" {
    [ "$(id -u)" != 0 ] || skip "runs as its non-root owner"
    run bash "$COPY" --final "$SOURCE" "$HOME_DIR" "$(id -un)"
    [ "$status" -eq 0 ]
    cmp "$SOURCE/notes.txt" "$HOME_DIR/Documents/From Windows/notes.txt"
    [ ! -e "$HOME_DIR/Documents/From Windows (before Windows was removed)" ]
}

@test "--final without the first copy's state still compares, and refuses a failed copy" {
    [ "$(id -u)" != 0 ] || skip "runs as its non-root owner"
    run bash "$COPY" "$SOURCE" "$HOME_DIR" "$(id -un)"
    [ "$status" -eq 0 ]
    printf 'new in Windows\n' > "$SOURCE/later.txt"
    chmod 000 "$SOURCE/later.txt"
    run bash "$COPY" --final "$SOURCE" "$HOME_DIR" "$(id -un)"
    chmod 644 "$SOURCE/later.txt"
    [ "$status" -ne 0 ]
    [ ! -e "$HOME_DIR/Documents/From Windows (before Windows was removed)" ]
    ! compgen -G "$HOME_DIR/Documents/.wootc-import-*" >/dev/null
}
