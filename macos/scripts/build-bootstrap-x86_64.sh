#!/usr/bin/env bash
# build-bootstrap-x86_64.sh — build the Intel Mac bootstrap (D4 on #141) and
# extract the files that the macOS app copies onto TUNAESP.
#
# Usage:
#   ./scripts/build-bootstrap-x86_64.sh OUT_DIR [tag]
# Output in OUT_DIR, the TUNAESP tree:
#   EFI/BOOT/BOOTX64.EFI  bootsahi/vmlinuz  bootsahi/initramfs.img
#   bootsahi/bootstrap-release
# Env:
#   FISHERMAN_REPO/REV   which fisherman to build (pinned by default)
#   SKIP_FISHERMAN_BUILD =1 to reuse an already-staged binary
set -euo pipefail

OUT="${1:?usage: $0 OUT_DIR [tag]}"
TAG="${2:-localhost/bootsahi-bootstrap-x86_64:dev}"
HERE=$(cd "$(dirname "$0")/.." && pwd)
CTX="$HERE/bootstrap-x86_64"

FISHERMAN_REPO="${FISHERMAN_REPO:-https://github.com/tuna-os/fisherman}"
FISHERMAN_REV="${FISHERMAN_REV:-$("$HERE/scripts/fisherman-rev.sh")}"
SOURCE_REV=$(git -C "$HERE" rev-parse HEAD 2>/dev/null || echo unknown)

echo "==> fisherman: $FISHERMAN_REPO @ ${FISHERMAN_REV:0:12}"
echo "==> output:    $OUT ($TAG)"

install -m 0755 "$HERE/components/bootsahi-agent/bootsahi-agent.sh" "$CTX/bootsahi-agent"
for f in bootsahi-agent-recipe.sh bootsahi-agent-policy.sh bootsahi-agent-device.sh \
	bootsahi-agent-bootc.sh install-config.schema.json trusted-signers.json; do
	install -m 0644 "$HERE/components/bootsahi-agent/$f" "$CTX/$f"
done

# The wootc migration helpers that the installed system runs on the moving
# box (decision D16 on #141: built from windows/payload/migration), with their
# libraries, plugins, the app map and the app catalog (D13). The initramfs
# carries them in /usr/lib/wootc/migration; after the install, bootsahi-intel
# copies them to /var/usrlocal/bin and /var/usrlocal/lib/wootc.
REPO=$(cd "$HERE/.." && pwd)
MIGRATION_HELPERS="wootc-mount-user-dirs wootc-umount-user-dirs wootc-convert-dir wootc-folder-flags
	wootc-copy-windows-documents wootc-import-browser wootc-wifi-bridge wootc-apply-look wootc-identity
	wootc-detect-apps wootc-office-bridge wootc-selection wootc-steam-bridge wootc-games-bridge
	wootc-developer-bridge"
rm -rf "$CTX/migration"
mkdir -p "$CTX/migration/bin" "$CTX/migration/lib"
for f in $MIGRATION_HELPERS; do
	install -m 0755 "$REPO/windows/payload/migration/$f" "$CTX/migration/bin/$f"
done
install -m 0644 "$REPO"/windows/payload/migration/lib/*.py "$CTX/migration/lib/"
cp -a "$REPO/windows/payload/migration/plugins.d" "$REPO/windows/payload/migration/schemas" "$CTX/migration/lib/"
install -m 0644 "$REPO/windows/app/data/app-flatpaks.json" "$CTX/migration/lib/app-flatpaks.json"
install -m 0644 "$REPO/bootc-migrate/catalog/apps.json" "$CTX/migration/lib/app-catalog.json"
printf '%s\n' $MIGRATION_HELPERS >"$CTX/migration/helpers.txt"

if [ "${SKIP_FISHERMAN_BUILD:-0}" = "1" ] && [ -f "$CTX/fisherman" ]; then
	echo "==> Reusing the staged fisherman"
else
	command -v go >/dev/null || { echo "ERROR: go is needed to build fisherman" >&2; exit 1; }
	SRC=$(mktemp -d)
	trap 'rm -rf "$SRC"' EXIT
	git clone --quiet "$FISHERMAN_REPO" "$SRC/fisherman"
	git -C "$SRC/fisherman" checkout --quiet "$FISHERMAN_REV"
	(cd "$SRC/fisherman/fisherman" && CGO_ENABLED=0 GOOS=linux GOARCH=amd64 go build -trimpath \
		-o "$CTX/fisherman" ./cmd/fisherman)
	chmod 0755 "$CTX/fisherman"
fi
"$HERE/scripts/fisherman-rev.sh" --check "$CTX/fisherman"

podman build --platform linux/amd64 \
	--build-arg "FISHERMAN_REVISION=$FISHERMAN_REV" \
	--build-arg "BOOTSTRAP_REVISION=$SOURCE_REV" \
	-t "$TAG" "$CTX"

rm -rf "$OUT"
mkdir -p "$OUT"
cid=$(podman create "$TAG" /bin/true)
podman cp "$cid:/out/." "$OUT/"
podman rm -f "$cid" >/dev/null
for f in EFI/BOOT/BOOTX64.EFI bootsahi/vmlinuz bootsahi/initramfs.img bootsahi/bootstrap-release; do
	[ -s "$OUT/$f" ] || { echo "ERROR: $f missing from $OUT" >&2; exit 1; }
done
(cd "$OUT" && find . -type f -print0 | sort -z | xargs -0 sha256sum) >"$OUT.sums"
mv "$OUT.sums" "$OUT/bootsahi/SHA256SUMS"
du -sh "$OUT"/bootsahi/* "$OUT"/EFI/BOOT/BOOTX64.EFI
echo "==> Built the Intel bootstrap in $OUT"
