#!/usr/bin/env bash
# build-boot-artifacts.sh — build the boot artifacts into wootc-files/, sign
# their manifest with the seed in WOOTC_E2E_MANIFEST_KEY, and delete the seed.
#
# windows-e2e-hosted.yml runs this in the native-engine job. The e2e job then
# runs `run-e2e.sh --skip-build` with WOOTC_E2E_PRESIGNED_PUBLIC set to the
# public half, so the seed never has to leave the job that made it.
set -Eeuo pipefail

: "${WOOTC_E2E_MANIFEST_KEY:?the signing seed is required}"
trap 'rm -f -- "$WOOTC_E2E_MANIFEST_KEY"' EXIT

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck disable=SC2034 # read by lib/boot-artifacts.sh
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
step() { printf '[STEP] %s\n' "$*"; }
info() { printf '[INFO] %s\n' "$*"; }
pass() { printf '[PASS] %s\n' "$*"; }
warn() { printf '[WARN] %s\n' "$*"; }
fail() { printf '[FAIL] %s\n' "$*" >&2; }
# shellcheck source=tests/e2e/lib/boot-artifacts.sh
source "$SCRIPT_DIR/lib/boot-artifacts.sh"

build_boot_artifacts
write_boot_manifest
sign_boot_manifest "$WOOTC_E2E_MANIFEST_KEY"
pass "Boot artifacts signed: $(wc -l < "$SCRIPT_DIR/wootc-files/SHA256SUMS") entries"
