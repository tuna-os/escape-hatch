#!/usr/bin/env bash
# test-boot-diag.sh — run the job-log diagnostics of test-bootstrap-x86_64-boot.sh
# (diag_esp, diag_root) on fixture directories. No root, no disk, no VM.
set -euo pipefail

HERE=$(cd "$(dirname "$0")" && pwd)
# The boot test runs from top to bottom, so take only the two functions.
# shellcheck source=/dev/null
source <(sed -n '/^diag_esp()/,/^}/p; /^diag_root()/,/^}/p' "$HERE/test-bootstrap-x86_64-boot.sh")

TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT

# Stubs: a fixture directory is no block device and no mount point.
blkid() { case "$3" in UUID) echo 1111-2222 ;; TYPE) echo btrfs ;; esac }
mountpoint() { return 0; }

fail=0
has() { # description pattern
	if grep -q -- "$2" <<<"$out"; then echo "ok: $1"; else printf 'FAIL: %s\n%s\n' "$1" "$out"; fail=1; fi
}
lacks() { # description pattern
	if grep -q -- "$2" <<<"$out"; then printf 'FAIL: %s\n%s\n' "$1" "$out"; fail=1; else echo "ok: $1"; fi
}
put() { # file content
	mkdir -p "$(dirname "$1")"
	echo "$2" >"$1"
}
fixture() { # name: sets root and esp
	root="$TMP/$1/root" esp="$TMP/$1/esp"
	mkdir -p "$root/boot" "$esp"
}
run_root() { out=$(diag_root /dev/fake "$root" "$esp"); }

fixture esp-files
put "$esp/EFI/fedora/grub.cfg" esp-grub-cfg-content
put "$esp/EFI/fedora/bootuuid.cfg" esp-bootuuid-content
out=$(diag_esp "$esp")
has "grub.cfg of TUNAESP is printed" esp-grub-cfg-content
has "bootuuid.cfg of TUNAESP is printed" esp-bootuuid-content

fixture esp-empty
out=$(diag_esp "$esp")
has "an ESP with no config files is reported" 'no grub.cfg or bootuuid.cfg seen'

fixture deployment-only
deploy="$root/ostree/deploy/default/deploy/abc.0"
put "$deploy/usr/lib/grub/i386-pc/btrfs.mod" mod
put "$deploy/usr/share/grub/grub-mkconfig_lib" lib
run_root
has "UUID and type of TUNAROOT are printed" 'UUID=1111-2222 TYPE=btrfs'
has "GRUB files of a deployment are no boot GRUB files" 'no GRUB files seen'
lacks "a module of a deployment is not reported" 'deploy/.*btrfs\.mod'

fixture empty-grub-dir
mkdir -p "$root/boot/grub2"
run_root
has "an empty boot/grub2 holds no GRUB files" 'no GRUB files seen'

fixture boot-module
put "$root/boot/grub2/x86_64-efi/btrfs.mod" mod
put "$root/ostree/deploy/default/deploy/abc.0/usr/lib/grub/i386-pc/btrfs.mod" mod
put "$esp/EFI/fedora/grubx64.efi" 'xx btrfs xx'
put "$esp/EFI/other/grubx64.efi" 'xx ext2 xx'
run_root
has "a module under boot/ is reported with its platform" 'btrfs\.mod.*boot/grub2/x86_64-efi/btrfs\.mod'
lacks "the module of the deployment stays out" i386-pc
has "a loader that mentions btrfs" 'EFI/fedora/grubx64.efi mentions btrfs: yes'
has "a loader that does not" 'EFI/other/grubx64.efi mentions btrfs: no'

fixture no-module
put "$root/boot/grub/grub.cfg" cfg
run_root
has "boot/grub with no module" 'btrfs\.mod.*: none'
has "no loader on TUNAESP is reported" 'no grubx64.efi seen'

# A link out of the mounted root would list the files of the host.
fixture linked-grub-dir
put "$TMP/host/grub2/x86_64-efi/btrfs.mod" mod
ln -s "$TMP/host/grub2" "$root/boot/grub2"
run_root
lacks "a linked boot/grub2 is not followed" 'x86_64-efi'

fixture unmounted
mountpoint() { return 1; }
blkid() { return 2; }
run_root
has "an unmounted TUNAROOT is reported as not checked" 'not mounted'
lacks "an unmounted TUNAROOT is not reported as without GRUB" 'no GRUB files seen'
has "an unreadable UUID and type are marked" 'UUID=unknown TYPE=unknown'

[ "$fail" -eq 0 ] || { echo "BOOT DIAGNOSTICS TEST FAILED"; exit 1; }
echo "BOOT DIAGNOSTICS TEST PASSED"
