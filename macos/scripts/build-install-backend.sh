#!/usr/bin/env bash
# Assembles the installer backend that build-app.sh can put in the app: the
# pinned asahi-installer, a pinned Python for Apple Silicon, and the data files
# main.py reads.
#
#   M1N1_STAGE1=m1n1.bin INSTALLER_DATA=installer_data.json \
#     scripts/build-install-backend.sh [OUT_DIR]
#   BACKEND_DIR=OUT_DIR scripts/build-app.sh
#
# This is for development builds only. No release may contain the backend
# before the hardware checks in ROADMAP.md pass. release.yml and the app build
# workflow do not call this script.
#
# Inputs (environment):
#   M1N1_STAGE1     the m1n1 stage 1 binary (required). asahi-installer pins
#                   its m1n1 as a submodule and builds it with
#                   `make RELEASE=1 CHAINLOADING=1`.
#   INSTALLER_DATA  the installer_data.json that make-payload.sh wrote
#                   (required). Each package must be an https:// URL.
#   BACKEND_VERSION the text of version.tag (default escape-hatch-<revision>)
#   LOGO            the volume icon, .icns (default: made from the brand mark)
#   BACKEND_REPO    where to fetch the backend revision from
#   PYTHON_TARBALL  a local copy of the Python archive. The checksum still
#                   applies.
#
# OUT_DIR (default macos-app/Bootsahi/build/asahi-installer) must not exist.
# It receives:
#   src/            main.py, its modules, step2/, boot/m1n1.bin, logo.icns,
#                   installer_data.json, version.tag
#   python/         the runtime; the app runs python/bin/python3
#   LICENSE         asahi-installer's licence
#   BUILD-INFO      the revision and the checksums of all inputs
#
# The layout follows asahi-installer's own build.sh. That script takes Python
# from python.org and libffi from Homebrew. The runtime here is one archive
# from python-build-standalone, which has libffi in it and runs from any path.
set -euo pipefail

here="$(cd "$(dirname "$0")/.." && pwd)"
out="${1:-$here/macos-app/Bootsahi/build/asahi-installer}"

PYTHON_VERSION=3.13.18
PYTHON_BUILD=20261215
PYTHON_SHA256=d48c41b0e03bb060c3a87e18b00e4b1947671fb0286fa6c9066e1637f40c82c8
PYTHON_URL="https://github.com/astral-sh/python-build-standalone/releases/download/${PYTHON_BUILD}/cpython-${PYTHON_VERSION}%2B${PYTHON_BUILD}-aarch64-apple-darwin-install_only_stripped.tar.gz"

die() { echo "build-install-backend: $*" >&2; exit 1; }
sha256() { shasum -a 256 "$1" | cut -d' ' -f1; }

# The contract test holds the backend pin. Read it there, so that the app
# cannot carry a revision that the test did not check.
contract="$here/scripts/test-backend-contract.sh"
pinned_repo="$(sed -n 's/^BACKEND_REPO="${BACKEND_REPO:-\(.*\)}"$/\1/p' "$contract")"
rev="$(sed -n 's/^BACKEND_REV="${BACKEND_REV:-\(.*\)}"$/\1/p' "$contract")"
[[ "$rev" =~ ^[0-9a-f]{40}$ ]] || die "found no backend revision in $contract"
repo="${BACKEND_REPO:-$pinned_repo}"

[[ -s "${M1N1_STAGE1:-}" ]] || die "set M1N1_STAGE1 to the m1n1 stage 1 binary"
[[ -s "${INSTALLER_DATA:-}" ]] || die "set INSTALLER_DATA to make-payload.sh's installer_data.json"
jq -e '(.os_list | length > 0) and all(.os_list[]; .package // "" | startswith("https://"))' \
  "$INSTALLER_DATA" >/dev/null || die "$INSTALLER_DATA must list systems, each with an https:// package"
[[ -z "${LOGO:-}" || -s "$LOGO" ]] || die "LOGO $LOGO is missing"
[[ ! -e "$out" ]] || die "$out exists; remove it first"

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
stage="$work/stage"
mkdir -p "$stage" "$work/python"

echo "==> Python $PYTHON_VERSION ($PYTHON_BUILD)"
tarball="${PYTHON_TARBALL:-}"
if [[ -z "$tarball" ]]; then
  tarball="$work/python.tar.gz"
  curl --fail --silent --show-error --location --proto '=https' --proto-redir '=https' \
    --output "$tarball" "$PYTHON_URL"
fi
# Check a private copy, so that the checked file is the file that is used.
cp "$tarball" "$work/checked.tar.gz"
actual="$(sha256 "$work/checked.tar.gz")"
[[ "$actual" == "$PYTHON_SHA256" ]] || die "Python archive checksum is $actual, expected $PYTHON_SHA256"
tar -xzf "$work/checked.tar.gz" -C "$work/python"
mv "$work/python/python" "$stage/python"

# Remove what the backend does not use: build files, tests, Tk, pip, and the
# shared libpython (python3.13 has it linked in).
(
  cd "$stage/python"
  rm -rf include share lib/pkgconfig lib/tcl* lib/tk* lib/itcl* lib/thread* lib/libtcl* lib/libtk* lib/libpython*
  find bin -mindepth 1 ! -name python3 ! -name python3.13 -exec rm -rf {} +
  cd lib/python3.13
  rm -rf test idlelib ensurepip tkinter turtledemo turtle.py config-* site-packages/*
  rm -f lib-dynload/_tkinter* lib-dynload/_test*
  find . -name __pycache__ -type d -prune -exec rm -rf {} +
)

echo "==> asahi-installer $rev"
git init --quiet "$work/backend"
git -C "$work/backend" fetch --quiet --depth=1 "$repo" "$rev"
git -C "$work/backend" checkout --quiet FETCH_HEAD
got="$(git -C "$work/backend" rev-parse HEAD)"
[[ "$got" == "$rev" ]] || die "$repo gave revision $got, expected $rev"

mkdir -p "$stage/src/boot"
cp "$work/backend/src/"*.py "$stage/src/"
rm -f "$stage/src/"test_*.py
cp -R "$work/backend/src/step2" "$stage/src/step2"
# src/asahi_firmware is a symlink out of src/; copy the package itself.
cp -R "$work/backend/asahi_firmware" "$stage/src/asahi_firmware"
cp "$work/backend/LICENSE" "$stage/LICENSE"
cp "$M1N1_STAGE1" "$stage/src/boot/m1n1.bin"
cp "$INSTALLER_DATA" "$stage/src/installer_data.json"
echo "${BACKEND_VERSION:-escape-hatch-${rev:0:12}}" >"$stage/src/version.tag"
if [[ -n "${LOGO:-}" ]]; then
  cp "$LOGO" "$stage/src/logo.icns"
else
  sips -z 128 128 -s format icns "$here/../brand/icon-192.png" --out "$stage/src/logo.icns" >/dev/null
fi

cat >"$stage/BUILD-INFO" <<INFO
asahi-installer $rev
python $PYTHON_VERSION+$PYTHON_BUILD sha256:$PYTHON_SHA256
m1n1.bin sha256:$(sha256 "$stage/src/boot/m1n1.bin")
installer_data.json sha256:$(sha256 "$stage/src/installer_data.json")
logo.icns sha256:$(sha256 "$stage/src/logo.icns")
INFO

# Import main.py and all its modules with this runtime. main.py starts work
# only when it runs as a script, so an import changes nothing.
if [[ "$(uname -s)" == Darwin && "$(sysctl -n hw.optional.arm64 2>/dev/null)" == 1 ]]; then
  echo "==> Import check"
  (cd "$stage/src" && "$stage/python/bin/python3" -E -s -B -c 'import sys; sys.path.insert(0, "."); import main') ||
    die "the bundled Python cannot import the backend"
else
  echo "SKIP: the import check needs a Mac with Apple Silicon"
fi

mkdir -p "$(dirname "$out")"
mv "$stage" "$out"
cat "$out/BUILD-INFO"
echo "built $out ($(du -sh "$out" | cut -f1 | tr -d ' '))"
