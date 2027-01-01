#!/bin/bash
# repair-launch.sh — the Recovery launch script of the repair pass of a prime.
#
# On macOS 13, the final stage of the macOS installer (Template Migration)
# moves the items that the Recovery stage put on the data volume into
# "/Previous Content": the first-boot LaunchDaemon of dockur, its staging
# folder and the Setup Assistant markers (run 48560700122; reported as
# dockur/macos#590). macOS then starts at Setup Assistant with no account and
# no SSH.
#
# prime.sh then starts the container again with two changes: this script over
# /run/install/recovery/launch.sh, and an OpenCore configuration that scans
# only HFS+ volumes, so OpenCore can start only the Recovery image (HFS+) and
# not the installed macOS (APFS). This script puts the first-boot files and the
# Setup Assistant markers back on the data volume and writes repair.done to the
# install-state share. prime.sh then stops the VM and starts macOS with the
# normal configuration, and the first boot makes the account and the harness.
#
# This script never erases a disk. If OpenCore starts Recovery when the data
# volume is already repaired, it makes the installed macOS the startup disk
# and restarts.
# Recovery has bash 3.2: keep this script to that.
set -u

PATH="/usr/bin:/bin:/usr/sbin:/sbin"
export PATH

LOCAL_LOG="/var/log/tunaos-repair.log"
STATE_DIR="/Volumes/installstate"
STATE_LOG="$STATE_DIR/repair.log"
ADMIN_PACKAGE="$STATE_DIR/admin.pkg"
FIRSTBOOT_SCRIPT="$STATE_DIR/firstboot.sh"
FIRSTBOOT_PLIST="$STATE_DIR/com.dockur.macos.firstboot.plist"
MARKER="private/var/db/.tunaos-e2e-repaired"

exec >> "$LOCAL_LOG" 2>&1

log() {
  echo "[repair] $1"
  [ -d "$STATE_DIR" ] && /bin/cp -f "$LOCAL_LOG" "$STATE_LOG" 2>/dev/null
  return 0
}

# The install-state share lives in the container's memory, so the VM must stay
# up until prime.sh has read repair.done and the log: wait, do not power off.
# prime.sh stops the container.
wait_for_stop() {
  /bin/sync
  log "waiting for prime.sh to stop the VM"
  while :; do sleep 60; done
}

fail() {
  log "ERROR: $1"
  [ -d "$STATE_DIR" ] && : > "$STATE_DIR/repair.failed"
  wait_for_stop
}

count=0
while [ ! -d "$STATE_DIR" ] && [ "$count" -lt 120 ]; do
  /sbin/mount_9p installstate >/dev/null 2>&1 || :
  count=$((count + 1))
  sleep 1
done
[ -d "$STATE_DIR" ] || fail "failed to mount the installation state share"
log "repair pass started"

for f in "$ADMIN_PACKAGE" "$FIRSTBOOT_SCRIPT" "$FIRSTBOOT_PLIST"; do
  [ -s "$f" ] || fail "$f is missing"
done

# volume_of ROLE: the device of the first APFS volume with that role.
volume_of() {
  /usr/sbin/diskutil apfs list 2>/dev/null |
    /usr/bin/sed -nE "s/.*APFS Volume Disk \\(Role\\): *(disk[0-9]+s[0-9]+) \\($1\\).*/\\1/p" |
    /usr/bin/head -n 1
}

# mount_point DEVICE: mount the volume and print where.
mount_point() {
  /usr/sbin/diskutil mount "$1" >/dev/null 2>&1 || :
  /usr/sbin/diskutil info "$1" 2>/dev/null |
    /usr/bin/sed -nE 's/^ *Mount Point: *(\/.*)$/\1/p' | /usr/bin/head -n 1
}

DATA_DEV=""
DATA=""
count=0
while [ "$count" -lt 300 ]; do
  DATA_DEV=$(volume_of Data)
  if [ -n "$DATA_DEV" ]; then
    DATA=$(mount_point "$DATA_DEV")
    [ -n "$DATA" ] && [ -d "$DATA/private/var/db" ] && break
  fi
  count=$((count + 5))
  sleep 5
done
if [ -z "$DATA" ] || [ ! -d "$DATA/private/var/db" ]; then
  /usr/sbin/diskutil apfs list
  fail "no mounted APFS data volume with private/var/db"
fi
log "data volume $DATA_DEV at $DATA"
/bin/ls -la "$DATA" "$DATA/Previous Content" 2>&1 | /usr/bin/head -40

if [ -e "$DATA/$MARKER" ]; then
  # Second start of Recovery: the repair is done. Start the installed macOS.
  SYSTEM_DEV=$(volume_of System)
  SYSTEM=""
  [ -n "$SYSTEM_DEV" ] && SYSTEM=$(mount_point "$SYSTEM_DEV")
  log "already repaired; making $SYSTEM_DEV (${SYSTEM:-not mounted}) the startup disk"
  if [ -n "$SYSTEM" ]; then
    /usr/sbin/bless --mount "$SYSTEM" --setBoot || log "bless failed"
  fi
  : > "$STATE_DIR/repair.done"
  /bin/sync
  /sbin/reboot
  while :; do sleep 60; done
fi

support="$DATA/Library/Application Support/macos-unattended"
daemons="$DATA/Library/LaunchDaemons"
/bin/mkdir -p "$support" "$daemons" "$DATA/Library/User Template/English.lproj" ||
  fail "failed to make the first-boot folders"
if ! /bin/cp -f "$ADMIN_PACKAGE" "$support/admin.pkg" ||
  ! /bin/cp -f "$FIRSTBOOT_SCRIPT" "$support/firstboot.sh" ||
  ! /bin/cp -f "$FIRSTBOOT_PLIST" "$daemons/com.dockur.macos.firstboot.plist"; then
  fail "failed to copy the first-boot files"
fi
/usr/sbin/chown 0:0 "$support/admin.pkg" "$support/firstboot.sh" "$daemons/com.dockur.macos.firstboot.plist"
/bin/chmod 0644 "$support/admin.pkg" "$daemons/com.dockur.macos.firstboot.plist"
/bin/chmod 0755 "$support/firstboot.sh"
/usr/bin/plutil -lint "$daemons/com.dockur.macos.firstboot.plist" || fail "the first-boot plist is invalid"

# The Setup Assistant markers of dockur's skipsetup package.
for f in "private/var/db/.AppleSetupDone" "Library/User Template/English.lproj/.skipbuddy" "$MARKER"; do
  : > "$DATA/$f" || fail "failed to write $f"
  /usr/sbin/chown 0:0 "$DATA/$f"
  /bin/chmod 0644 "$DATA/$f"
done

/bin/ls -la "$daemons" "$support" "$DATA/private/var/db/.AppleSetupDone"
log "first-boot files and Setup Assistant markers are back on the data volume"
: > "$STATE_DIR/repair.done"
wait_for_stop
