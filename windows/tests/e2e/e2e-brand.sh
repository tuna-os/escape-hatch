#!/usr/bin/env bash
# Print the brand whose installer a real user of IMAGE downloads.
#
# A bluefin run drives the Bluefin-branded installer, exactly what a real user
# downloads, so the walkthrough shows that installer and not the generic one.
# An image can belong to a brand's catalog without a brand of its own (dakota
# ships inside the Bluefin installer), so a brand whose catalog lists the
# image id claims it too. No claim: the generic build.
#
# A brand claims an image only when the brand's installer offers it: the
# brand's catalog lists the image's catalog id (or the brand has no catalog
# list, so it offers the whole catalog). Without this check
# ghcr.io/ublue-os/bluefin:lts went to the Bluefin brand by its repository
# name, but that installer offers only bluefin and dakota, so the drive loop
# found no bluefin-lts card (run 49731253095).
#
# Usage: e2e-brand.sh IMAGE_REF   (prints the brand id on stdout, notes on stderr)
set -euo pipefail
image="${1:?usage: e2e-brand.sh IMAGE_REF}"
root=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
name=$(basename "${image%:*}")

# The image's catalog id: the entry with this exact ref, else the only entry
# from the same repository, else the repository name.
id=$(python3 - "$root/app/data/images.json" "$image" "$name" <<'PY'
import json, sys
path, ref, name = sys.argv[1:]
try:
    catalog = json.load(open(path, encoding="utf-8"))
except (OSError, ValueError):
    catalog = []
exact = [e["id"] for e in catalog if e.get("imageRef") == ref]
repo = ref.rsplit(":", 1)[0]
same_repo = [e["id"] for e in catalog if e.get("imageRef", "").rsplit(":", 1)[0] == repo]
print(exact[0] if exact else same_repo[0] if len(same_repo) == 1 else name)
PY
)

# 0 when the brand's installer offers catalog id $2: its catalog list names
# the id, or (with --any-catalog) it has no list and offers the whole catalog.
brand_offers() {  # <brand.json> <id> [--any-catalog]
    python3 - "$@" <<'PY'
import json, sys
try:
    ids = json.load(open(sys.argv[1], encoding="utf-8")).get("catalog")
except (OSError, ValueError):
    sys.exit(1)
whole = len(sys.argv) > 3 and sys.argv[3] == "--any-catalog"
sys.exit(0 if (ids and sys.argv[2] in ids) or (whole and not ids) else 1)
PY
}

if [ -n "$name" ] && [ -d "$root/app/branding/$name" ]; then
    if brand_offers "$root/app/branding/$name/brand.json" "$id" --any-catalog; then
        echo "branded installer: $name" >&2
        printf '%s\n' "$name"
        exit 0
    fi
    echo "brand '$name' does not offer catalog id '$id'" >&2
fi
for b in "$root"/app/branding/*/; do
    if brand_offers "$b/brand.json" "$id"; then
        echo "branded installer: $(basename "$b") (its catalog carries '$id')" >&2
        basename "$b"
        exit 0
    fi
done
echo "no brand claims '$id': generic installer" >&2
printf '%s\n' wootc
