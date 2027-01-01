#!/usr/bin/env bash
# Build the stick of one Bootables listing, boot it in a VM with no network,
# install with the installer on it to an empty virtual disk, boot that disk,
# and check that it runs the listed image (tuna-os/escape-hatch#1000).
#
# Usage: install-proof.sh HELPER LISTING WORKDIR OUTDIR EVIDENCE
# LISTING is a Bootables listing, or catalog:VARIANT:FLAVOR for a plain TunaOS
# stick, whose installed image is not checked against a request.
# Needs KVM, /dev/vhost-vsock, qemu, OVMF, socat, jq and ssh. It touches only
# files under the three folders.
set -euo pipefail

helper=$1 listing=$2 work=$3 out=$4 ev=$5
here=$(cd "$(dirname "$0")" && pwd)
cid=$((100 + RANDOM % 900))
mon="$ev/monitor.sock"
qemu=""
trap '[ -z "$qemu" ] || kill "$qemu" 2>/dev/null || true' EXIT

catalog=""
case $listing in
  catalog:*) catalog=1 what=(--target "${listing#catalog:}:linux/amd64") ;;
  *) what=(--bootables "$listing") ;;
esac
"$helper" build "${what[@]}" --out "$out/stick.iso" --workdir "$work" \
  --events "$ev/build.jsonl" 2> "$ev/build.log" ||
  { tail -n 30 "$ev/build.log"; tail -n 1 "$ev/build.jsonl"; exit 1; }
rm -rf "${work:?}"/*
if [ -z "$catalog" ]; then
# What the helper checked and put on the stick: the image the stick starts,
# or the payload of a stick that starts the TunaOS installer.
sed -n '/^request:$/,/^}/p' "$ev/build.log" | grep -v '^request:$' |
  jq -s 'last | if .payload then .payload else {image, platformManifestDigest: .resolvedInputs.platformManifestDigest, indexDigest: .resolvedInputs.indexDigest} end' > "$ev/payload.json"
jq -e '.image and .platformManifestDigest' "$ev/payload.json"
image=$(jq -r .image "$ev/payload.json")
digest=$(jq -r .platformManifestDigest "$ev/payload.json")
index=$(jq -r '.indexDigest // ""' "$ev/payload.json")
fi

ssh-keygen -q -t ed25519 -N '' -f "$ev/key"
pubkey=$(cat "$ev/key.pub")
cred=$(base64 -w0 < "$ev/key.pub")
# The ephemeral credential alone did not let the key in on the Fedora atomic
# sticks (run 52860541002). This is the second route that tunaOS's installer
# harness uses: sshd reads one key file for every account.
extra=$(base64 -w0 <<CONF
f+ /etc/ssh/proof_authorized_keys 0644 root root - $pubkey
f+ /etc/ssh/sshd_config.d/00-proof.conf 0600 root root - AuthorizedKeysFile /etc/ssh/proof_authorized_keys .ssh/authorized_keys
f+ /etc/ssh/sshd_config.d/02-proof.conf 0600 root root - AuthorizedKeysCommand /usr/bin/cat /etc/ssh/proof_authorized_keys
f+ /etc/ssh/sshd_config.d/03-proof.conf 0600 root root - AuthorizedKeysCommandUser root
CONF
)
cp /usr/share/OVMF/OVMF_VARS_4M.fd "$ev/vars.fd"
qemu-img create -q -f qcow2 "$out/disk.qcow2" 64G

# boot NAME [stick]: start the VM with the empty or installed disk.
boot() {
  local name=$1 stick=() extra_args=() vsock=(-device "vhost-vsock-pci,guest-cid=$cid")
  [ $# -le 2 ] || extra_args=("${@:3}")
  if [ "${2:-}" = stick ]; then
    # A boot with -kernel takes boot index 0 itself.
    local index=,bootindex=0
    # The debug boot also leaves out the vsock device, which no computer
    # has, to show if it is what holds up the initramfs.
    [ "$name" != debug ] || { index=""; vsock=(); }
    stick=(-drive "if=none,id=stick,format=raw,snapshot=on,file=$out/stick.iso"
      -device "usb-storage,drive=stick,removable=on$index")
  fi
  rm -f "$mon"
  qemu-system-x86_64 -machine q35 -enable-kvm -cpu host -smp 4 -m 8192 \
    -drive if=pflash,format=raw,readonly=on,file=/usr/share/OVMF/OVMF_CODE_4M.fd \
    -drive "if=pflash,format=raw,file=$ev/vars.fd" \
    -drive "if=none,id=disk,format=qcow2,file=$out/disk.qcow2" \
    -device virtio-blk-pci,drive=disk,bootindex=1 \
    -device qemu-xhci "${stick[@]}" -nic none -device virtio-vga -display none \
    "${vsock[@]}" \
    -smbios "type=11,value=io.systemd.credential.binary:ssh.authorized_keys.root=$cred" \
    -smbios "type=11,value=io.systemd.credential.binary:ssh.ephemeral-authorized_keys-all=$cred" \
    -smbios "type=11,value=io.systemd.credential.binary:tmpfiles.extra=$extra" \
    -serial "file:$ev/serial-$name.log" \
    -monitor "unix:$mon,server=on,wait=off" "${extra_args[@]}" 2> "$ev/qemu-$name.log" &
  qemu=$!
}

guest() {
  ssh -i "$ev/key" -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null \
    -o LogLevel=ERROR -o ConnectTimeout=10 \
    -o "ProxyCommand=socat - VSOCK-CONNECT:$cid:22" root@vm "$@"
}

shot() {
  echo "screendump $ev/$1.png -f png" | socat -t 30 - "UNIX-CONNECT:$mon" > /dev/null || true
}

wait_guest() {
  local end=$((SECONDS + $1))
  until guest true 2>/dev/null; do
    if [ "$SECONDS" -ge "$end" ] || ! kill -0 "$qemu" 2>/dev/null; then
      shot "$2-unreachable"
      guest -v true > "$ev/$2-ssh.log" 2>&1 || true
      tail -n 30 "$ev/$2-ssh.log"
      tail -n 40 "$ev/serial-$2.log" "$ev/qemu-$2.log" || true
      return 1
    fi
    sleep 10
  done
}

# why_no_live: boot the stick once more with the kernel log on the serial port,
# to show what the initramfs saw of the USB stick.
why_no_live() {
  command -v xorriso > /dev/null || return 0
  local kernel initrd args
  xorriso -osirrox on -indev "$out/stick.iso" -extract /EFI/BOOT/grub.cfg "$ev/grub.cfg" 2>/dev/null || return 0
  kernel=$(awk '$1 == "linux" { print $2; exit }' "$ev/grub.cfg")
  args=$(awk '$1 == "linux" { $1 = $2 = ""; print; exit }' "$ev/grub.cfg")
  initrd=${kernel%/*}/initrd.img
  [ -n "$kernel" ] || return 0
  xorriso -osirrox on -indev "$out/stick.iso" -extract "$kernel" "$ev/vmlinuz" -extract "$initrd" "$ev/initrd.img" 2>/dev/null || return 0
  kill "$qemu" 2>/dev/null || true
  wait "$qemu" 2>/dev/null || true
  boot debug stick -kernel "$ev/vmlinuz" -initrd "$ev/initrd.img" -append "${args//quiet/} ignore_loglevel"
  sleep 100
  grep -a -i -e usb -e scsi -e xhci -e ' sd[a-z]' -e TUNAOS "$ev/serial-debug.log" | tail -n 80 || true
  rm -f "$ev/vmlinuz" "$ev/initrd.img"
}

boot live stick
wait_guest 900 live || { why_no_live; echo "::error::$listing: the stick gave no live system"; exit 1; }
# ssh joins its words into one line for the shell there, so quote each one.
as_user() { guest "$(printf '%q ' systemd-run --user -M liveuser@ --quiet "$@")"; }
end=$((SECONDS + 600))
until as_user --wait true 2>/dev/null; do
  [ "$SECONDS" -lt "$end" ] || { echo "::error::no desktop session for liveuser"; exit 1; }
  sleep 10
done
sleep 60
shot live-desktop
guest cat /etc/bootc-installer/recipe.json > "$ev/live-recipe.json" || true
guest cat /etc/bootc-installer/images.json > "$ev/live-images.json" || true

app=org.bootcinstaller.Installer
# The sandbox does not see every host path, so the scripts go in on stdin and
# the recipe goes to the cache path that the sandbox itself names.
sandbox() { as_user --wait --pipe flatpak run --command="$1" "$app" "${@:2}"; }
sandbox python3 - < "$here/install-recipe.py" > "$ev/recipe.json"
jq 'del(.user.password)' "$ev/recipe.json"
cache=$(sandbox sh -c 'printf %s "$XDG_CACHE_HOME"' < /dev/null)
sandbox sh -c 'cat > "$XDG_CACHE_HOME/proof.json"' < "$ev/recipe.json"
# install: run the installer on the recipe until fisherman has ended.
install() {
local started="" n=0 end=$((SECONDS + 3600)) since
since=$(guest date +%s)
as_user --wait flatpak kill "$app" 2>/dev/null || true
as_user --unit="$1" flatpak run "$app" --autoinstall "$cache/proof.json"
while [ "$SECONDS" -lt "$end" ]; do
  if guest pgrep -x fisherman > /dev/null 2>&1; then
    started=1
  elif [ -n "$started" ]; then
    break
  fi
  n=$((n + 1))
  [ $((n % 6)) != 0 ] || shot "installing-$((n / 6))"
  sleep 20
done
sleep 15
shot installed
guest "journalctl -b --since=@$since --no-pager | grep -i -e fisherman -e installer | tail -n 400" > "$ev/$1.log" || true
[ -n "$started" ] || { tail -n 40 "$ev/$1.log"; echo "::error::the install never started"; exit 1; }
}
# failed LOG: the installer logs this when fisherman does not finish.
failed() { grep -q -e 'fisherman reported an error' -e 'fisherman exited with code [1-9]' "$ev/$1.log"; }

install install
if failed install; then
  grep -a -e 'Installer::Progress ERROR' "$ev/install.log" | tail -n 30
  # What a fix needs: the policy state, its denials and the full installer log.
  guest getenforce | tee "$ev/getenforce.txt" || true
  guest "journalctl -b --no-pager | grep -i -e 'avc:' -e chpasswd -e pam_ | tail -n 100" | tee "$ev/denials.log" || true
  guest cat /var/log/bootc-installer.log > "$ev/installer-full.log" || true
  # Try again with the policy permissive, only to learn whether it is the cause.
  # The run fails either way.
  guest setenforce 0 || true
  install install-permissive
  if failed install-permissive; then
    echo "the install also fails with the security policy permissive"
  else
    echo "the install works with the security policy permissive"
  fi
  echo "::error::$listing: the installer reported an error"
  exit 1
fi
guest systemctl poweroff || true
timeout 300 tail --pid="$qemu" -f /dev/null || kill "$qemu"
qemu=""

boot installed
wait_guest 900 installed ||
  { tail -n 40 "$ev/install.log"; echo "::error::$listing: the installed disk gave no system"; exit 1; }
sleep 90
shot installed-boot
guest bootc status --format json > "$ev/bootc-status.json"
# The stick boots permissive; the installed system must not. Debian has no
# SELinux, so there is nothing to check there.
! guest command -v getenforce > /dev/null || [ "$(guest getenforce)" = Enforcing ] ||
  { echo "::error::the installed system does not enforce its security policy"; exit 1; }
guest getent passwd proof
guest "getent shadow proof | grep -q '^proof:[$]'" ||
  { echo "::error::the account on the installed system has no password"; exit 1; }
jq '.status.booted.image' "$ev/bootc-status.json"
got=$(jq -r .status.booted.image.imageDigest "$ev/bootc-status.json")
tracks=$(jq -r .status.booted.image.image.image "$ev/bootc-status.json")
if [ -n "$catalog" ]; then
  image=$tracks
else
  [ "$tracks" = "$image" ] || { echo "::error::installed system tracks $tracks, not $image"; exit 1; }
  [ "$got" = "$digest" ] || [ "$got" = "$index" ] ||
    { echo "::error::installed system is $got, not $digest"; exit 1; }
fi
guest systemctl poweroff || true
echo "$listing: installed $image at $got, offline" | tee "$ev/result.txt"
rm -f "$ev/key" "$ev/key.pub" "$ev/vars.fd" "$mon"
