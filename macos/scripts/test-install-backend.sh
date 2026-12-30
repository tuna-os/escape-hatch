#!/usr/bin/env bash
# test-install-backend.sh — the installer backend gets into the app only when
# someone asks for it, and only from checked inputs. Needs no Mac, no network
# and no Swift: each case must stop before a download or a build.
set -euo pipefail

here="$(cd "$(dirname "$0")/.." && pwd)"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
fail=0

# refuses DESCRIPTION EXPECTED-WORD COMMAND...: the command must fail, and its
# output must name the cause, so that another failure does not count.
refuses() {
	local what="$1" word="$2"
	shift 2
	if "$@" >"$work/log" 2>&1; then
		echo "FAIL: $what was accepted"
		fail=1
	elif ! grep -q -- "$word" "$work/log"; then
		echo "FAIL: $what stopped for another reason:"
		sed 's/^/      | /' "$work/log"
		fail=1
	else
		echo "ok: refused: $what"
	fi
}

echo m1n1 >"$work/m1n1.bin"
echo '{"os_list":[{"package":"https://example.invalid/a.zip"}]}' >"$work/good.json"
echo '{"os_list":[{"package":"http://example.invalid/a.zip"}]}' >"$work/http.json"
echo '{"os_list":[]}' >"$work/empty.json"
echo junk >"$work/python.tar.gz"

build() { env -u M1N1_STAGE1 -u INSTALLER_DATA -u LOGO "$@" "$here/scripts/build-install-backend.sh" "$work/out"; }
refuses "a backend with no m1n1" M1N1_STAGE1 build INSTALLER_DATA="$work/good.json"
refuses "a backend with no installer data" INSTALLER_DATA build M1N1_STAGE1="$work/m1n1.bin"
for data in http empty; do
	refuses "$data.json" "$data.json" \
		build M1N1_STAGE1="$work/m1n1.bin" INSTALLER_DATA="$work/$data.json"
done
refuses "a Python archive with another checksum" checksum \
	build M1N1_STAGE1="$work/m1n1.bin" INSTALLER_DATA="$work/good.json" PYTHON_TARBALL="$work/python.tar.gz"
if [[ -e "$work/out" ]]; then
	echo "FAIL: a refused build left an output directory"
	fail=1
fi

mkdir -p "$work/helper" "$work/incomplete/src"
for bin in tunaos-media-helper tunaos-media-engine tunaos-media-write-medium; do
	printf '#!/bin/sh\n' >"$work/helper/$bin"
	chmod +x "$work/helper/$bin"
done
echo pass >"$work/incomplete/src/main.py"
refuses "an incomplete BACKEND_DIR" "$work/incomplete" \
	env OUT="$work/app" HELPER_DIR="$work/helper" BACKEND_DIR="$work/incomplete" "$here/scripts/build-app.sh"

# ROADMAP.md: no install for users before the hardware checks pass. Remove
# this check in the change that passes that gate.
if grep -rnE 'BACKEND_DIR|build-install-backend' "$here/../.github/workflows"; then
	echo "FAIL: a workflow puts the installer backend in an app"
	fail=1
else
	echo "ok: no workflow puts the installer backend in an app"
fi

[[ "$fail" -eq 0 ]] || exit 1
echo "INSTALL BACKEND TEST PASS"
