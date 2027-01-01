#!/usr/bin/env bash
# test-agent-skips.sh — a selftest may skip on a developer's machine. In CI a
# skip is a green step with nothing behind it, so it must fail there.
#
# This is separate from test-agent.sh because that one also runs inside the
# bootstrap image (macos-build-bootstrap-image.yml), without its neighbours.
#
# Needs no root: stubs on a PATH of their own decide which check is reached.
# Usage: ./test-agent-skips.sh
set -euo pipefail

HERE=$(cd "$(dirname "$0")" && pwd)
WORKFLOW="$HERE/../../../.github/workflows/macos-selftest.yml"
WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT

fail=0
check() { # description expected actual
	if [ "$2" != "$3" ]; then
		echo "FAIL: $1"
		echo "      expected: $2"
		echo "      actual:   $3"
		fail=1
	else
		echo "ok: $1"
	fi
}

stubs() { # dir uid tool...
	local d="$WORK/$1" t
	mkdir -p "$d"
	for t in bash dirname; do
		ln -sf "$(command -v "$t")" "$d/$t"
	done
	printf '#!/bin/sh\necho %s\n' "$2" >"$d/id"
	chmod +x "$d/id"
	for t in "${@:3}"; do
		printf '#!/bin/sh\nexit 0\n' >"$d/$t"
		chmod +x "$d/$t"
	done
}
tools="sgdisk blkid losetup jq podman mkfs.ext4 mkfs.vfat"
# shellcheck disable=SC2086 # the list is meant to split
{
	stubs user 1000
	stubs no-tools 0
	stubs tools 0 $tools
	stubs no-vfat 0 ${tools% mkfs.vfat}
}

# Prints "<exit code> <yes|no: the output names the missing thing>".
run() { # script stub-dir CI-value expected-word [VAR=value...]
	local rc=0 named=no
	env -u FISHERMAN_BIN -u FISHERMAN_VALIDATE_BIN CI="$3" PATH="$WORK/$2" "${@:5}" \
		bash "$HERE/$1" >"$WORK/out" 2>&1 || rc=$?
	if grep -qF -- "$4" "$WORK/out"; then named=yes; fi
	echo "$rc $named"
}

echo "==> test-agent-install.sh"
s=test-agent-install.sh
check "not root, outside CI: skip" "0 yes" "$(run $s user "" root)"
check "not root, in CI: fail" "1 yes" "$(run $s user true root)"
check "missing tool, outside CI: skip" "0 yes" "$(run $s no-tools "" sgdisk)"
check "missing tool, in CI: fail" "1 yes" "$(run $s no-tools true sgdisk)"
check "no fisherman, outside CI: skip" "0 yes" "$(run $s tools "" FISHERMAN_BIN)"
check "no fisherman, in CI: fail" "1 yes" "$(run $s tools true FISHERMAN_BIN)"
check "bootc backend never skips" "1 yes" \
	"$(run $s user "" root BOOTSAHI_INSTALL_BACKEND=bootc)"

echo "==> test-agent-disk.sh"
s=test-agent-disk.sh
check "not root, outside CI: skip" "0 yes" "$(run $s user "" root)"
check "not root, in CI: fail" "1 yes" "$(run $s user true root)"
check "missing tool, outside CI: skip" "0 yes" "$(run $s no-tools "" sgdisk)"
check "missing tool, in CI: fail" "1 yes" "$(run $s no-tools true sgdisk)"
check "no mkfs.vfat, in CI: fail" "1 yes" "$(run $s no-vfat true mkfs.vfat)"
check "no fisherman, in CI: fail" "1 yes" "$(run $s tools true FISHERMAN_VALIDATE_BIN)"

echo "==> test-agent.sh"
check "no fisherman, in CI: fail" "1 yes" "$(
	rc=0 named=no
	CI=true FISHERMAN_BIN=/nonexistent/fisherman bash "$HERE/test-agent.sh" >"$WORK/out" 2>&1 || rc=$?
	if grep -q '^FAIL: no fisherman' "$WORK/out"; then named=yes; fi
	echo "$rc $named"
)"

# sudo-rs, the sudo on Ubuntu 26.04, ignores -E: a variable reaches a script
# only when the command line names it.
echo "==> macos-selftest.yml passes variables through sudo by name"
check "no sudo -E" "" "$(grep -nE '^[^#]*sudo +(-E|--preserve-env( |$))' "$WORKFLOW" || true)"
# shellcheck disable=SC2016 # the workflow's text, not this shell's variables
check "every root selftest gets CI" "" \
	"$(grep -E '^[^#]*sudo .*test-agent-(disk|install)\.sh' "$WORKFLOW" | grep -vF 'CI="$CI"' || true)"

# One run must measure both backends, and a failure of either must fail the job.
echo "==> macos-selftest.yml runs the bootc install after a failed fisherman install"
bootc_step=$(awk '/^      - / { on = /name: Real-install selftest, bootc backend$/ } on' "$WORKFLOW")
check "bootc step runs after an earlier failure" "1" \
	"$(grep -cE '^        if: .*!cancelled\(\)' <<<"$bootc_step" || true)"
check "no real-install failure is ignored" "" \
	"$(grep -nE '^ *continue-on-error:' "$WORKFLOW" || true)"

# The bootstrap image build runs copies of these two from /tmp, so it must
# rewrite every agent file that they take from their own directory. That build
# runs only after a merge.
echo "==> macos-build-bootstrap-image.yml rewrites each agent path"
image_workflow="$HERE/../../../.github/workflows/macos-build-bootstrap-image.yml"
check "no agent path is left next to the copies" "" "$(
	grep -ohE '\$HERE/bootsahi-agent[a-z-]*\.sh' "$HERE/test-agent.sh" "$HERE/test-agent-device.sh" |
		sort -u | while read -r ref; do
		grep -qF "s#\\$ref#" "$image_workflow" || echo "$ref"
	done
)"

if [ "$fail" -ne 0 ]; then
	echo "SKIP-GUARD TEST FAILED"
	exit 1
fi
echo "SKIP-GUARD TEST PASSED"
