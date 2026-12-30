#!/usr/bin/env bash
# Assembles "Escape Hatch.app" (universal arm64 + x86_64) from the
# Bootsahi Swift package and signs it.
#
#   VERSION=1.2.3 BUILD_NUMBER=45 SIGN_IDENTITY=- scripts/build-app.sh
#
# Inputs (environment):
#   HELPER_DIR     universal tunaos-media-helper, tunaos-media-engine and
#                  tunaos-media-write-medium (default
#                  macos-app/Bootsahi/build/helper, see build-media-helper.sh)
#   BACKEND_DIR    the installer backend from build-install-backend.sh. Not
#                  set by default: the app then cannot install on a Mac, and
#                  says so. Set it only for development builds. No release may
#                  contain the backend before the hardware checks in
#                  ROADMAP.md pass.
#   VERSION        CFBundleShortVersionString (default 0.0.0)
#   BUILD_NUMBER   CFBundleVersion (default 0)
#   SIGN_IDENTITY  "-" = ad-hoc (default); otherwise a "Developer ID
#                  Application: …" identity in the keychain, signed with the
#                  hardened runtime and a secure timestamp for notarization.
#   OUT            output directory (default macos-app/Bootsahi/build)
#
# Behaviour ported from tuna-os/iso-builder desktop/macos/scripts/build-app.sh
# (Apache-2.0). The Swift product stays "Bootsahi"; the bundle is named and
# displayed "Escape Hatch". Needs Xcode (multi-arch swift build).
set -euo pipefail

here="$(cd "$(dirname "$0")/.." && pwd)"
pkg="$here/macos-app/Bootsahi"
out="${OUT:-$pkg/build}"
mkdir -p "$out"
out="$(cd "$out" && pwd)"
helper_dir="${HELPER_DIR:-$out/helper}"
version="${VERSION:-0.0.0}"
build_number="${BUILD_NUMBER:-0}"
identity="${SIGN_IDENTITY:--}"
app="$out/Escape Hatch.app"
helpers=(tunaos-media-helper tunaos-media-engine tunaos-media-write-medium)

for bin in "${helpers[@]}"; do
  [[ -x "$helper_dir/$bin" ]] || { echo "missing $helper_dir/$bin (run scripts/build-media-helper.sh)" >&2; exit 1; }
done

backend_dir="${BACKEND_DIR:-}"
if [[ -n "$backend_dir" ]]; then
  for file in src/main.py src/installer_data.json src/version.tag src/boot/m1n1.bin python/bin/python3 BUILD-INFO; do
    [[ -s "$backend_dir/$file" ]] || { echo "missing $backend_dir/$file (run scripts/build-install-backend.sh)" >&2; exit 1; }
  done
  backend_dir="$(cd "$backend_dir" && pwd)"
fi

cd "$pkg"
swift_flags=(-c release --arch arm64 --arch x86_64 --product Bootsahi)
swift build "${swift_flags[@]}"
bin_dir="$(swift build "${swift_flags[@]}" --show-bin-path)"

rm -rf "$app"
mkdir -p "$app/Contents/MacOS" "$app/Contents/Resources"
cp "$bin_dir/Bootsahi" "$app/Contents/MacOS/Bootsahi"
# Bundle.main.url(forAuxiliaryExecutable:) finds the helper in
# Contents/MacOS; the helper finds both engines next to itself.
for bin in "${helpers[@]}"; do
  cp "$helper_dir/$bin" "$app/Contents/MacOS/$bin"
done

# The data files the app reads through AppResources (Bundle.main), never
# through SwiftPM's resource bundle: see Models/AppResources.swift.
for resource in catalog.json supported-models.json; do
  cp "Sources/Bootsahi/Resources/$resource" "$app/Contents/Resources/$resource"
done
cp "$here/LICENSE" "$app/Contents/Resources/LICENSE-GPL-3.0"
cp LICENSE-APACHE-2.0 "$app/Contents/Resources/LICENSE-APACHE-2.0"

if [[ -n "$backend_dir" ]]; then
  echo "BACKEND_DIR is set: this app contains the installer backend. Do not release it."
  # -R keeps the symlink python3 -> python3.13.
  cp -R "$backend_dir" "$app/Contents/Resources/asahi-installer"
fi

# The root helper that runs the backend. Only with a real identity: app and
# helper know each other by Team ID, and an ad-hoc signature has none. Without
# it the app keeps the install choice off (docs/adr/0002).
install_helper=""
if [[ -n "$backend_dir" && "$identity" != "-" ]]; then
  install_helper=EscapeHatchInstallHelper
  swift build -c release --arch arm64 --arch x86_64 --product "$install_helper"
  cp "$bin_dir/$install_helper" "$app/Contents/MacOS/$install_helper"
fi

cp Packaging/Info.plist "$app/Contents/Info.plist"
plutil -replace CFBundleShortVersionString -string "$version" "$app/Contents/Info.plist"
plutil -replace CFBundleVersion -string "$build_number" "$app/Contents/Info.plist"
plutil -lint "$app/Contents/Info.plist"

# Icon from the shared product mark (brand/README.md).
iconset="$out/AppIcon.iconset"
rm -rf "$iconset"
mkdir -p "$iconset"
mark="$here/../brand/icon-192.png"
for size in 16 32 128 256 512; do
  sips -z "$size" "$size" "$mark" --out "$iconset/icon_${size}x${size}.png" >/dev/null
  double=$((size * 2))
  sips -z "$double" "$double" "$mark" --out "$iconset/icon_${size}x${size}@2x.png" >/dev/null
done
iconutil -c icns "$iconset" -o "$app/Contents/Resources/AppIcon.icns"
rm -rf "$iconset"

# Inner executables first, then the bundle (no --deep: it is deprecated and
# hides which binary failed).
if [[ "$identity" == "-" ]]; then
  sign=(codesign --force --sign -)
else
  sign=(codesign --force --options runtime --timestamp --sign "$identity")
fi
for bin in "${helpers[@]}"; do
  "${sign[@]}" "$app/Contents/MacOS/$bin"
done
if [[ -n "$backend_dir" ]]; then
  # The bundle's signature seals these files as resources, but the hardened
  # runtime and notarization also need a signature on each Mach-O file.
  while IFS= read -r -d '' file; do
    [[ "$(file -b "$file")" == Mach-O* ]] || continue
    "${sign[@]}" "$file"
  done < <(find "$app/Contents/Resources/asahi-installer/python" -type f ! -name '*.py' -print0)
fi
if [[ -n "$install_helper" ]]; then
  helper_id=org.tunaos.MediaWriter.InstallHelper
  "${sign[@]}" --identifier "$helper_id" "$app/Contents/MacOS/$install_helper"
  team="$(codesign -dv "$app/Contents/MacOS/$install_helper" 2>&1 | sed -n 's/^TeamIdentifier=//p')"
  [[ "$team" =~ ^[A-Z0-9]{10}$ ]] || { echo "SIGN_IDENTITY has no Team ID; the install helper needs a Developer ID" >&2; exit 1; }
  plist="$app/Contents/Library/LaunchDaemons/$helper_id.plist"
  mkdir -p "$(dirname "$plist")"
  cp "Packaging/$helper_id.plist" "$plist"
  # macOS 14 and later: launchd starts only our signed helper.
  plutil -insert SpawnConstraint -json \
    "{\"team-identifier\":\"$team\",\"signing-identifier\":\"$helper_id\"}" "$plist"
  plutil -lint "$plist"
fi
"${sign[@]}" --identifier org.tunaos.MediaWriter "$app"
codesign --verify --strict --verbose=2 "$app"

for bin in Bootsahi "${helpers[@]}"; do
  lipo -info "$app/Contents/MacOS/$bin"
done
echo "built $app"
