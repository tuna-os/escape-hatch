#!/usr/bin/env bash
# build-cli.sh IMAGE — build wootc-files/wootc.exe for a hosted E2E run of
# IMAGE, with a new manifest-signing key for this run.
#
# Writes WOOTC_E2E_BRAND, WOOTC_E2E_MANIFEST_KEY (the seed's path) and
# WOOTC_E2E_MANIFEST_PUBLIC to GITHUB_ENV for the later steps of the job.
set -euo pipefail
image="${1:?usage: build-cli.sh IMAGE}"
: "${RUNNER_TEMP:?}" "${GITHUB_ENV:?}"
cd "$(dirname "$0")/../.."

sudo apt-get install -y -qq librsvg2-bin
# Wear the brand that matches the image under test (see the
# script). Preload is separately forced off in the guest via
# WOOTC_PRELOAD=0 until the offline axis (#217) is green.
brand=$(bash tests/e2e/e2e-brand.sh "$image")
key_dir=$(mktemp -d "$RUNNER_TEMP/wootc-e2e-signing.XXXXXX")
(cd app && go run ./tools/signmanifest generate "$key_dir/seed" "$key_dir/public.hex")
{
    echo "WOOTC_E2E_BRAND=$brand"
    echo "WOOTC_E2E_MANIFEST_KEY=$key_dir/seed"
    echo "WOOTC_E2E_MANIFEST_PUBLIC=$key_dir/public.hex"
} >> "$GITHUB_ENV"
# Use the release build path so the walkthrough proves the same
# icon, Windows metadata, elevation manifest, and runtime brand.
# Omit --version: E2E uses the locally staged boot artifacts.
python3 packaging/build-windows.py --brand "$brand" \
    --manifest-public-key "$key_dir/public.hex" \
    --output tests/e2e/wootc-files/wootc.exe
ls -lh tests/e2e/wootc-files/wootc.exe
