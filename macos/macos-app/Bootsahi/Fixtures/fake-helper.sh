#!/bin/sh
# SPDX-License-Identifier: Apache-2.0
# Copyright TunaOS contributors.
#
# Copied from tuna-os/iso-builder desktop/macos/Fixtures/fake-helper.sh
# (b7774cf) under the Apache License, Version 2.0 (see LICENSE-APACHE-2.0 at
# the root of this Swift package). Modified in Bootsahi: `medium`, and knobs
# for a job that exits 0 without `done` or is interrupted (exit 130).
#
# Fake tunaos-media-helper speaking protocol 1 (helper/PROTOCOL.md), for the
# write-mode unit tests and `--fake-helper` development runs. It never
# touches a disk: `build` and `medium` write a few bytes to --out, `write`
# only reports progress.
#
# Knobs (environment):
#   FAKE_HELPER_DELAY=0.01      seconds between progress events
#   FAKE_HELPER_FAIL=build|medium|write|catalog|listings|moves|drives  fail that subcommand
#   FAKE_HELPER_NO_DONE=CMD     CMD exits 0 without its `done` event
#   FAKE_HELPER_INTERRUPT=CMD   CMD stops as if interrupted: `cancelled`, exit 130
#   FAKE_HELPER_MANIFEST=sha256:…   manifest `medium` reports
#   FAKE_HELPER_DRIVES=none     report no drives
#   FAKE_HELPER_PROTOCOL=1      protocol number reported by `version`
#   FAKE_HELPER_SIGNED_BY=OWNER/REPO   signer `check-image`/`build --bootables` report
#                               (default ublue-os/bazzite; `build` uses
#                               FAKE_HELPER_BUILD_SIGNED_BY when set)
#   FAKE_HELPER_INSTALLER=true|false  `installer` of the `bootables` event
#                               (default: no field, as an older helper)
#   FAKE_HELPER_SYSTEM_BYTES=N  size of the installer `system`/`systems` report
#   FAKE_HELPER_SYSTEM_VERIFIED=false   `system --out` ends unchecked
#   FAKE_HELPER_FAIL=system     refuse the system with a `usage` error
#   FAKE_HELPER_FAIL=check-image  refuse the listing with a `usage` error,
#                               or the typed image with a `signature` error
#   FAKE_HELPER_BUILD_DIGEST=D  platformDigest that `build --image` reports
#   FAKE_HELPER_ARGS_LOG=PATH   append "<subcommand> <args…>" per invocation
set -u

cmd="${1:-}"
[ $# -gt 0 ] && shift
[ -n "${FAKE_HELPER_ARGS_LOG:-}" ] && echo "$cmd $*" >>"$FAKE_HELPER_ARGS_LOG"

events="" cancel="" out="" iso="" device="" target="" request="" cell="" bootables="" id="" platform="" image="" signer=""
while [ $# -gt 0 ]; do
  case "$1" in
    --events) events="$2"; shift 2 ;;
    --cancel-file) cancel="$2"; shift 2 ;;
    --out) out="$2"; shift 2 ;;
    --iso) iso="$2"; shift 2 ;;
    --device) device="$2"; shift 2 ;;
    --target) target="$2"; shift 2 ;;
    --request) request="$2"; shift 2 ;;
    --cell) cell="$2"; shift 2 ;;
    --bootables) bootables="$2"; shift 2 ;;
    --id) id="$2"; shift 2 ;;
    --image) image="$2"; shift 2 ;;
    --signed-by) signer="${2%%@*}"; shift 2 ;;
    --platform) platform="$2"; shift 2 ;;
    --exclude | --base-url | --workdir | --flatpaks | --fd | --layout-name) shift 2 ;;
    --no-verify | --resume | --all-platforms) shift ;;
    *)
      echo "fake-helper: unknown argument $1" >&2
      printf '%s\n' '{"event":"error","kind":"usage","message":"Unknown argument."}'
      exit 2
      ;;
  esac
done

delay="${FAKE_HELPER_DELAY:-0.01}"
fail="${FAKE_HELPER_FAIL:-}"

emit() {
  if [ -n "$events" ]; then printf '%s\n' "$1" >>"$events"; else printf '%s\n' "$1"; fi
}

cancelled() {
  echo "fake-helper: cancelled" >&2
  emit '{"event":"error","kind":"cancelled","message":"Cancelled."}'
  exit 130
}
trap cancelled TERM INT

check_cancel() {
  if [ -n "$cancel" ] && [ -f "$cancel" ]; then cancelled; fi
}

# done JSON: the job's last event, unless a knob stops it short.
done_event() {
  if [ "${FAKE_HELPER_NO_DONE:-}" = "$cmd" ]; then
    echo "fake-helper: $cmd exits 0 without a done event" >&2
    exit 0
  fi
  if [ "${FAKE_HELPER_INTERRUPT:-}" = "$cmd" ]; then cancelled; fi
  emit "$1"
}

# phase NAME STEPS UNIT TOTAL
phase() {
  i=0
  while [ "$i" -le "$2" ]; do
    check_cancel
    emit "{\"event\":\"progress\",\"phase\":\"$1\",\"current\":$(($4 * i / $2)),\"total\":$4,\"unit\":\"$3\",\"message\":\"$1 $i/$2\"}"
    i=$((i + 1))
    sleep "$delay"
  done
}

# The `signature` event of a typed image: own_signature SIGNED_BY DIGEST
own_signature() {
  ref="$image"
  case "${ref##*/}" in *:*) ;; *) ref="$ref:latest" ;; esac
  emit "{\"event\":\"signature\",\"image\":\"$ref\",\"signedBy\":\"$1\",\"method\":\"keyless\",\"platformDigest\":\"$2\",\"installer\":false}"
}

case "$cmd" in
  version)
    emit "{\"event\":\"version\",\"helper\":\"0.0.0-fake\",\"engine\":\"fake\",\"protocol\":${FAKE_HELPER_PROTOCOL:-1}}"
    ;;
  catalog)
    if [ "$fail" = catalog ]; then
      emit '{"event":"error","kind":"network","message":"Could not reach iso.tunaos.org."}'
      exit 1
    fi
    emit '{"event":"log","level":"info","message":"fake catalog"}'
    emit '{"event":"catalog","snapshotDigest":"sha256:fake","defaultTarget":"yellowfin:gnome:linux/amd64","desktops":[{"id":"gnome","label":"GNOME","description":"A clean, focused desktop with big, simple controls."},{"id":"kde","label":"KDE Plasma","description":"A familiar, highly customisable desktop with a taskbar and start menu."},{"id":"niri","label":"Niri","description":"A scrollable tiling desktop for keyboard-driven work."},{"id":"xfce","label":"XFCE","description":"A light, traditional desktop."}],"bases":[{"id":"yellowfin","label":"AlmaLinux Kitten 10 (flagship)"},{"id":"albacore","label":"AlmaLinux 10"},{"id":"skipjack","label":"CentOS Stream 10"}],"targets":[{"id":"yellowfin:gnome:linux/amd64","base":"yellowfin","desktop":"gnome","platform":"linux/amd64","edition":"standard","hardware":"generic","image":"ghcr.io/tuna-os/yellowfin:gnome","compressedSize":1625549436,"browserQualified":false,"tested":"passed","testNote":"This system passed its installation test on 21 December 2026."},{"id":"yellowfin:gnome-nvidia:linux/amd64","base":"yellowfin","desktop":"gnome","platform":"linux/amd64","edition":"standard","hardware":"nvidia","image":"ghcr.io/tuna-os/yellowfin:gnome-nvidia","compressedSize":2625549436,"browserQualified":false,"tested":"passed","testNote":"This system passed its installation test on 21 December 2026.","variant":"NVIDIA"},{"id":"yellowfin:gnome:linux/arm64","base":"yellowfin","desktop":"gnome","platform":"linux/arm64","edition":"standard","hardware":"generic","image":"ghcr.io/tuna-os/yellowfin:gnome","compressedSize":1525549436,"browserQualified":false,"tested":"passed","testNote":"This system passed its installation test on 21 December 2026.","variant":"ARM64"},{"id":"albacore:gnome:linux/amd64","base":"albacore","desktop":"gnome","platform":"linux/amd64","edition":"standard","hardware":"generic","image":"ghcr.io/tuna-os/albacore:gnome","compressedSize":1600000000,"browserQualified":true,"tested":"passed","testNote":"This system passed its installation test on 21 December 2026."},{"id":"yellowfin:kde:linux/amd64","base":"yellowfin","desktop":"kde","platform":"linux/amd64","edition":"standard","hardware":"generic","image":"ghcr.io/tuna-os/yellowfin:kde","compressedSize":1800000000,"browserQualified":false,"tested":"passed","testNote":"This system passed its installation test on 21 December 2026."},{"id":"skipjack:kde:linux/amd64","base":"skipjack","desktop":"kde","platform":"linux/amd64","edition":"standard","hardware":"generic","image":"ghcr.io/tuna-os/skipjack:kde","compressedSize":1700000000,"browserQualified":false,"tested":"passed","testNote":"This system passed its installation test on 21 December 2026."},{"id":"skipjack:niri:linux/amd64","base":"skipjack","desktop":"niri","platform":"linux/amd64","edition":"standard","hardware":"generic","image":"ghcr.io/tuna-os/skipjack:niri","compressedSize":1400000000,"browserQualified":false,"tested":"passed","testNote":"This system passed its installation test on 21 December 2026."},{"id":"albacore:gnome-nvidia:linux/amd64","base":"albacore","desktop":"gnome","platform":"linux/amd64","edition":"standard","hardware":"nvidia","image":"ghcr.io/tuna-os/albacore:gnome-nvidia","compressedSize":1500000000,"browserQualified":false,"tested":"untested","testNote":"No test has installed this system with the NVIDIA driver. The same system without the driver passed on 21 December 2026.","variant":"NVIDIA"},{"id":"albacore:gnome:linux/arm64","base":"albacore","desktop":"gnome","platform":"linux/arm64","edition":"standard","hardware":"generic","image":"ghcr.io/tuna-os/albacore:gnome","compressedSize":1500000000,"browserQualified":false,"tested":"untested","testNote":"No test has installed this system on ARM computers.","variant":"ARM64"},{"id":"skipjack:xfce:linux/amd64","base":"skipjack","desktop":"xfce","platform":"linux/amd64","edition":"standard","hardware":"generic","image":"ghcr.io/tuna-os/skipjack:xfce","compressedSize":1500000000,"browserQualified":false,"tested":"untested","testNote":"No test has installed this system."}],"generatedAt":"2026-12-22T06:00:00Z","withheld":[{"id":"skipjack:gnome:linux/amd64","note":"It failed its installation test on 21 December 2026."}]}'
    ;;
  drives)
    if [ "$fail" = drives ]; then
      emit '{"event":"error","kind":"permission","message":"Could not list drives."}'
      exit 1
    fi
    if [ "${FAKE_HELPER_DRIVES:-}" = none ]; then
      emit '{"event":"drives","drives":[]}'
    else
      emit '{"event":"drives","drives":[{"id":"fake-usb-0001","path":"/dev/disk9","name":"SanDisk Ultra","sizeBytes":32010928128,"bus":"usb","removable":true,"mounted":["/Volumes/SANDISK"],"systemDisk":false},{"id":"fake-sd-0002","path":"/dev/disk8","name":"Kingston DataTraveler","sizeBytes":15938355200,"bus":"usb","removable":true,"mounted":[],"systemDisk":false}]}'
    fi
    ;;
  check-image)
    if [ -n "$image" ]; then
      if [ "$fail" = check-image ]; then
        emit '{"event":"error","kind":"signature","message":"The image has no signature of that repository."}'
        exit 1
      fi
      own_signature "${FAKE_HELPER_SIGNED_BY:-$signer}" sha256:own
      exit 0
    fi
    if [ -z "$bootables" ]; then
      emit '{"event":"error","kind":"usage","message":"check-image needs --bootables."}'
      exit 2
    fi
    if [ "$fail" = check-image ]; then
      emit '{"event":"error","kind":"usage","reason":"not-listed","listing":"'"$bootables"'","message":"Bootables does not list that system."}'
      exit 2
    fi
    emit "{\"event\":\"bootables\",\"listing\":\"$bootables\",\"name\":\"Fake\",\"displayName\":\"Fake $bootables\",\"image\":\"ghcr.io/ublue-os/bazzite:stable\",\"digest\":\"sha256:fake\"${FAKE_HELPER_INSTALLER:+,\"installer\":$FAKE_HELPER_INSTALLER}}"
    emit "{\"event\":\"signature\",\"image\":\"ghcr.io/ublue-os/bazzite:stable\",\"signedBy\":\"${FAKE_HELPER_SIGNED_BY:-ublue-os/bazzite}\",\"method\":\"keyless\"}"
    ;;
  build)
    if [ -z "$out" ] || { [ -z "$target" ] && [ -z "$request" ] && [ -z "$bootables" ] && [ -z "$image" ]; }; then
      echo "fake-helper: build needs --out and --target or --request" >&2
      emit '{"event":"error","kind":"usage","message":"Missing arguments."}'
      exit 2
    fi
    echo "fake-helper: building ${target:-${request:-${bootables:-$image}}} ${platform} into $out" >&2
    phase download 8 bytes 1625549436
    if [ "$fail" = build ]; then
      echo "fake-helper: pretend the network dropped" >&2
      emit '{"event":"error","kind":"network","message":"The download was interrupted. Check your internet connection and try again."}'
      exit 1
    fi
    for p in unpack overlay erofs esp iso; do phase "$p" 2 steps 2; done
    if [ -n "$bootables" ]; then
      emit "{\"event\":\"signature\",\"image\":\"ghcr.io/ublue-os/bazzite:stable\",\"signedBy\":\"${FAKE_HELPER_BUILD_SIGNED_BY:-${FAKE_HELPER_SIGNED_BY:-ublue-os/bazzite}}\",\"method\":\"keyless\"}"
    fi
    if [ -n "$image" ]; then
      own_signature "${FAKE_HELPER_BUILD_SIGNED_BY:-$signer}" "${FAKE_HELPER_BUILD_DIGEST:-sha256:own}"
    fi
    printf 'FAKE-ISO %s\n' "${target:-${request:-${bootables:-$image}}}" >"$out"
    done_event "{\"event\":\"done\",\"path\":\"$out\",\"bytes\":24,\"sha256\":\"0000\"}"
    ;;
  listings)
    if [ "$fail" = listings ]; then
      emit '{"event":"error","kind":"network","message":"Could not reach the Bootables catalog."}'
      exit 1
    fi
    emit '{"event":"listings","listings":[{"base":"AlmaLinux Kitten 10","color":"#2f9e8f","desktop":"gnome","desktopName":"GNOME","displayName":"Yellowfin GNOME","experimental":false,"family":"tunaos","familyName":"TunaOS","familySummary":"One set of desktops on many bases, from AlmaLinux and CentOS to Debian, Ubuntu and Arch.","listing":"tuna-os/yellowfin-gnome","logo":"https://raw.githubusercontent.com/tuna-os/tunaOS/d12a9bc6b393793ade6caffdf4616086c916cf78/installer-medium/frontends/gnome/app-icon/fish.svg","logoDark":"","name":"Yellowfin","recommended":false,"summary":"Modern GNOME desktop with long-term support. Stable and reliable.","variant":"GNOME","variantNote":"","architectures":["amd64","arm64"]},{"base":"AlmaLinux Kitten 10","color":"#2f9e8f","desktop":"kde","desktopName":"KDE Plasma","displayName":"Yellowfin KDE Plasma","experimental":false,"family":"tunaos","familyName":"TunaOS","familySummary":"One set of desktops on many bases, from AlmaLinux and CentOS to Debian, Ubuntu and Arch.","listing":"tuna-os/yellowfin-kde","logo":"https://raw.githubusercontent.com/tuna-os/tunaOS/d12a9bc6b393793ade6caffdf4616086c916cf78/installer-medium/frontends/gnome/app-icon/fish.svg","logoDark":"","name":"Yellowfin","recommended":false,"summary":"KDE Plasma desktop with long-term support.","variant":"KDE Plasma","variantNote":"","architectures":["amd64"]},{"base":"Fedora","color":"#2eb9df","desktop":"kde","desktopName":"KDE Plasma","displayName":"Aurora","experimental":false,"family":"universal-blue","familyName":"Universal Blue","familySummary":"Bluefin Classic, Aurora, Bazzite and the base images they are built from.","listing":"ublue-os/aurora","logo":"https://raw.githubusercontent.com/ublue-os/aurora-docs/deea4b76ed2bed2afecce872a242959dc5890cc1/static/img/aurora-logo.svg","logoDark":"","name":"Aurora","recommended":false,"summary":"A clean, reliable KDE Plasma desktop for everyone, from Universal Blue.","variant":"","variantNote":"","architectures":["amd64"]},{"base":"Fedora","color":"#8a2be2","desktop":"kde","desktopName":"KDE Plasma","displayName":"Bazzite","experimental":false,"family":"universal-blue","familyName":"Universal Blue","familySummary":"Bluefin Classic, Aurora, Bazzite and the base images they are built from.","listing":"ublue-os/bazzite","logo":"https://raw.githubusercontent.com/ublue-os/bazzite/90e2611e76215e414593646712c655e1b0fe5392/system_files/desktop/shared/usr/share/ublue-os/bazzite/logo.svg","logoDark":"","name":"Bazzite","recommended":true,"summary":"A gaming desktop with Steam and game-ready drivers out of the box.","variant":"","variantNote":"Start here. Works on almost any PC and has the Steam gaming setup ready; pick another version only for NVIDIA cards, a handheld, or developer tools.","architectures":["amd64","arm64"]},{"base":"Fedora","color":"#8a2be2","desktop":"gnome","desktopName":"GNOME","displayName":"Bazzite GNOME","experimental":false,"family":"universal-blue","familyName":"Universal Blue","familySummary":"Bluefin Classic, Aurora, Bazzite and the base images they are built from.","listing":"ublue-os/bazzite-gnome","logo":"https://raw.githubusercontent.com/ublue-os/bazzite/90e2611e76215e414593646712c655e1b0fe5392/system_files/desktop/shared/usr/share/ublue-os/bazzite/logo.svg","logoDark":"","name":"Bazzite","recommended":false,"summary":"The Bazzite gaming desktop with GNOME instead of KDE Plasma.","variant":"GNOME","variantNote":"Pick this if you prefer the GNOME look over KDE Plasma. Otherwise start with the standard Bazzite.","architectures":["amd64"]},{"base":"Fedora","color":"#3550ec","desktop":"gnome","desktopName":"GNOME","displayName":"Bluefin Classic","experimental":false,"family":"universal-blue","familyName":"Universal Blue","familySummary":"Bluefin Classic, Aurora, Bazzite and the base images they are built from.","listing":"ublue-os/bluefin","logo":"https://raw.githubusercontent.com/projectbluefin/common/cc74c4edd754ab269c6be49e6265a42f690e30e7/system_files/bluefin/usr/share/pixmaps/fedora-logo-icon.png","logoDark":"","name":"Bluefin Classic","recommended":false,"summary":"A GNOME workstation for developers and everyday use, from Universal Blue.","variant":"","variantNote":"","architectures":["amd64"]},{"base":"AlmaLinux 10","color":"","desktop":"cosmic","desktopName":"COSMIC","displayName":"AlmaLinux Atomic COSMIC","experimental":false,"family":"almalinux","familyName":"AlmaLinux Atomic","familySummary":"AlmaLinux 10 desktops, and a base for your own Atomic AlmaLinux image.","listing":"almalinux/atomic-desktop-cosmic","logo":"","logoDark":"","name":"AlmaLinux Atomic","recommended":false,"summary":"AlmaLinux 10 with the COSMIC desktop, and a good base for your own Atomic AlmaLinux image.","variant":"COSMIC","variantNote":"Pick this to try System76’s new COSMIC desktop; it is newer and less polished.","architectures":["amd64"]},{"base":"AlmaLinux 10","color":"","desktop":"gnome","desktopName":"GNOME","displayName":"AlmaLinux Atomic GNOME","experimental":false,"family":"almalinux","familyName":"AlmaLinux Atomic","familySummary":"AlmaLinux 10 desktops, and a base for your own Atomic AlmaLinux image.","listing":"almalinux/atomic-desktop-gnome","logo":"","logoDark":"","name":"AlmaLinux Atomic","recommended":false,"summary":"AlmaLinux 10 with the GNOME desktop, and a good base for your own Atomic AlmaLinux image.","variant":"GNOME","variantNote":"Start here if you are unsure: GNOME is the simplest, most familiar-looking desktop.","architectures":["amd64"]},{"base":"Arch Linux","color":"","desktop":"none","desktopName":"No desktop","displayName":"Arch Linux bootc","experimental":true,"family":"bootcrew","familyName":"bootcrew","familySummary":"Small bootc base images for distributions that don’t publish their own.","listing":"bootcrew/arch-bootc","logo":"","logoDark":"","name":"Arch Linux bootc","recommended":false,"summary":"A small Arch Linux base image that boots with bootc. Build your own image on top of it.","variant":"","variantNote":"","architectures":["amd64"]},{"base":"Fedora","color":"","desktop":"cosmic","desktopName":"COSMIC","displayName":"Razorfin ARM","experimental":false,"family":"razorfin","familyName":"Razorfin","familySummary":"","listing":"razorfinos-org/razorfin-arm","logo":"","logoDark":"","name":"Razorfin","recommended":false,"summary":"Razorfin for ARM computers.","variant":"ARM","variantNote":"","architectures":["arm64"]}]}'
    ;;
  moves)
    if [ "$fail" = moves ]; then
      emit '{"event":"error","kind":"network","message":"Could not reach the Bootables catalog."}'
      exit 1
    fi
    emit '{"event":"moves","moves":[{"id":"bonito-gnome","listing":"tuna-os/bonito-gnome","noListing":"","platforms":{"macos-arm64":{"imageRef":"ghcr.io/tuna-os/bonito:gnome-asahi","verified":true}},"listed":{"displayName":"Bonito GNOME","logo":"","logoDark":"","color":"#2f9e8f","signer":"","architectures":["amd64","arm64"],"preview":false}},{"id":"grouper-gnome","listing":"tuna-os/grouper-gnome","noListing":"","platforms":{"macos-arm64":{"imageRef":"ghcr.io/tuna-os/grouper:gnome-asahi","verified":true}},"listed":{"displayName":"Grouper GNOME","logo":"","logoDark":"","color":"#e95420","signer":"","architectures":["amd64","arm64"],"preview":true}}]}'
    ;;
  systems)
    emit "{\"event\":\"systems\",\"systems\":[{\"id\":\"vanilla-os\",\"name\":\"Vanilla OS\",\"summary\":\"\",\"desktop\":\"gnome\",\"base\":\"Debian\",\"experimental\":false,\"note\":\"\",\"from\":\"github.com/Vanilla-OS/live-iso\",\"file\":\"Vanilla-OS.iso\",\"bytes\":${FAKE_HELPER_SYSTEM_BYTES:-1756446720},\"logo\":\"\",\"logoDark\":\"\"},{\"id\":\"shanios\",\"name\":\"Shanios\",\"summary\":\"\",\"desktop\":\"gnome\",\"base\":\"Arch Linux\",\"experimental\":false,\"note\":\"Turn off Secure Boot first.\",\"from\":\"shani.dev\",\"file\":\"shanios.iso\",\"bytes\":8303345664,\"logo\":\"\",\"logoDark\":\"\"}]}"
    ;;
  system)
    if [ "$fail" = system ] || [ -z "$id" ]; then
      emit '{"event":"error","kind":"usage","reason":"unknown","listing":"'"$id"'","message":"The catalog has no such system."}'
      exit 2
    fi
    emit "{\"event\":\"system\",\"id\":\"$id\",\"name\":\"Fake $id\",\"note\":\"\",\"from\":\"example.org/$id\",\"file\":\"$id.iso\",\"bytes\":${FAKE_HELPER_SYSTEM_BYTES:-1756446720},\"logo\":\"\",\"logoDark\":\"\"}"
    if [ -n "$out" ]; then
      phase download 8 bytes 1756446720
      printf 'FAKE-INSTALLER %s\n' "$id" >"$out"
      done_event "{\"event\":\"done\",\"path\":\"$out\",\"bytes\":24,\"sha256\":\"0000\",\"verified\":${FAKE_HELPER_SYSTEM_VERIFIED:-true}}"
    fi
    ;;
  medium)
    if [ -z "$cell" ] || [ -z "$out" ]; then
      echo "fake-helper: medium needs --cell and --out" >&2
      emit '{"event":"error","kind":"usage","message":"medium needs --cell and --out."}'
      exit 2
    fi
    echo "fake-helper: fetching $cell into $out" >&2
    phase download 8 bytes 3221225472
    if [ "$fail" = medium ]; then
      emit '{"event":"error","kind":"network","message":"The installer image could not be downloaded."}'
      exit 1
    fi
    printf 'FAKE-MEDIUM %s\n' "$cell" >"$out"
    manifest="${FAKE_HELPER_MANIFEST:-sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa}"
    done_event "{\"event\":\"done\",\"path\":\"$out\",\"bytes\":24,\"sha256\":\"0000\",\"manifest\":\"$manifest\",\"verified\":true}"
    ;;
  write)
    if [ -z "$iso" ] || [ -z "$device" ]; then
      emit '{"event":"error","kind":"usage","message":"Missing arguments."}'
      exit 2
    fi
    if [ ! -f "$iso" ]; then
      emit '{"event":"error","kind":"storage","message":"The ISO file is missing."}'
      exit 1
    fi
    echo "fake-helper: writing $iso to $device (simulated)" >&2
    phase write 6 bytes 3221225472
    if [ "$fail" = write ]; then
      emit '{"event":"error","kind":"device-changed","message":"The USB stick was unplugged or changed. Plug it in again and retry."}'
      exit 1
    fi
    phase verify 4 bytes 3221225472
    done_event "{\"event\":\"done\",\"device\":\"$device\",\"bytes\":3221225472,\"verified\":true}"
    ;;
  *)
    echo "usage: fake-helper version|catalog|drives|check-image|build|listings|moves|system|systems|medium|write" >&2
    emit '{"event":"error","kind":"usage","message":"Unknown command."}'
    exit 2
    ;;
esac
exit 0
