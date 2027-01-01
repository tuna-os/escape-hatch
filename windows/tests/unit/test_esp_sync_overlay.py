"""The deployer's ESP initramfs is a wootc overlay cpio in front of the OS's
initramfs. The overlay brings the NTFS driver that mounts the Windows volume,
so wootc-esp-sync must keep it when it publishes the OS's initramfs (#948: the
restart booted the OS's file alone and never mounted root.disk)."""

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SYNC = ROOT / "payload/migration/wootc-esp-sync"
PHASE2_OVERLAY = ROOT / "payload/deployer/phase2-overlay.sh"
LOOP_CMDLINE = "loop=/wootc/disks/root.disk wootc.host_uuid=AB"
SOURCE_ROOT = "0f0f0f0f-2222-4222-8222-222222222222"
NATIVE_ROOT = "0f0f0f0f-9999-4999-8999-999999999999"
# The controller publishes through `write`; this one keeps what it was given.
CONTROLLER = """#!/usr/bin/env python3
import json, sys
from pathlib import Path
args = sys.argv[1:]
if args[0] == "prepare":
    print(json.dumps({"cfgs": ["EFI/wootc/grub.cfg"], "chainChanged": False}))
else:
    option = lambda name: args[args.index(name) + 1]
    data = Path(option("--source")).read_bytes()
    (Path(option("--esp")) / option("--destination")).write_bytes(data)
    (Path(__file__).parent / Path(option("--destination")).name).write_bytes(data)
"""


def member(name, data=b""):
    raw = name.encode() + b"\0"
    fields = [1, 0o100755, 0, 0, 1, 0, len(data), 0, 0, 0, 0, len(raw), 0]
    head = b"070701" + b"".join(b"%08X" % f for f in fields) + raw
    head += b"\0" * (-len(head) % 4)
    return head + data + b"\0" * (-len(data) % 4)


def cpio(*names):
    archive = b"".join(member(n, b"x" * 7) for n in names) + member("TRAILER!!!")
    return archive + b"\0" * (-len(archive) % 512)


OVERLAY = cpio("early_cpio", "usr/lib/wootc/wootc-attach-loop.sh", "usr/sbin/mount.ntfs-3g")
# A microcode segment and a compressed archive: an initramfs that is not ours.
OS_OLD = cpio("early_cpio", "kernel/x86/microcode/GenuineIntel.bin") + b"\x28\xb5\x2f\xfdold"
OS_NEW = b"\x28\xb5\x2f\xfdnew initramfs"


def build_deployer_initramfs(root, base):
    """What deploy.sh writes to the ESP, from its own build_phase2_initrd."""
    ovl = root / "ovl"
    units = ovl / "usr/lib/systemd/system"
    (units / "initrd-root-device.target.wants").mkdir(parents=True)
    (units / "wootc-attach.service").write_text("unit\n")
    (units / "initrd-root-device.target.wants/wootc-attach.service").symlink_to(
        "../wootc-attach.service")
    (ovl / "early_cpio").write_bytes(b"")
    for name in ("usr/lib/wootc/wootc-attach-loop.sh",
                 "usr/lib/dracut/hooks/pre-pivot/99-wootc-stage-shutdown.sh",
                 "usr/lib/dracut/hooks/shutdown/50-wootc-umount-host.sh"):
        (ovl / name).parent.mkdir(parents=True, exist_ok=True)
        (ovl / name).write_text("#!/bin/sh\n")
        (ovl / name).chmod(0o755)
    (root / "base").write_bytes(base)
    subprocess.run(
        ["bash", "-c", 'log() { :; }; err() { echo "$*" >&2; }; list_initrd_members() { :; }\n'
         'source "$1"; build_phase2_initrd "$2" "$3" "$4"', "bash",
         str(PHASE2_OVERLAY), str(ovl), str(root / "base"), str(root / "built")],
        check=True, capture_output=True)
    return (root / "built").read_bytes()


class EspSyncOverlay(unittest.TestCase):
    def sync(self, on_esp, os_initramfs, cmdline=LOOP_CMDLINE,
             name="phase2-initramfs.img", runs=1, conf="", controller=False, graduated=False):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            boot, esp = root / "boot", root / "esp"
            (boot / "loader/entries").mkdir(parents=True)
            (boot / "loader/entries/ostree-1.conf").write_text(
                "linux /vmlinuz\ninitrd /initrd\noptions root=UUID=1234 rw\n")
            (boot / "vmlinuz").write_text("kernel")
            (boot / "initrd").write_bytes(os_initramfs)
            (esp / "EFI/wootc").mkdir(parents=True)
            # A native boot keeps the Phase 2 entry that is on the menu.
            (esp / "EFI/wootc/grub.cfg").write_text(
                '# wootc\nmenuentry "Linux" {\n    linux /EFI/wootc/phase2-vmlinuz\n}\n')
            (esp / "EFI/wootc" / name).write_bytes(on_esp)
            (root / "cmdline").write_text(cmdline + "\n")
            (root / "conf").write_text("PHASE2_CONSOLE=verbose\n" + conf)
            control = root / ("control" if controller else "absent")
            if controller:
                control.write_text(CONTROLLER)
                control.chmod(0o755)
            if graduated:
                record = root / "host/wootc/install/linux-graduation.json"
                record.parent.mkdir(parents=True)
                record.write_text(json.dumps({"state": "graduated",
                                              "sourceRootUuid": SOURCE_ROOT,
                                              "nativeRootUuid": NATIVE_ROOT}))
            env = dict(os.environ, WOOTC_ESP_DIR=str(esp), WOOTC_ESP_CONF=str(root / "conf"),
                       WOOTC_BOOT_DIR=str(boot), WOOTC_CMDLINE=str(root / "cmdline"),
                       WOOTC_HOST_DIR=str(root / "host"), WOOTC_RW_DIR=str(root / "rw"),
                       WOOTC_ESP_CONTROL=str(control), WOOTC_ESP_UUID="fixture",
                       WOOTC_KMSG=str(root / "kmsg"))
            for _ in range(runs):
                subprocess.run(["bash", str(SYNC)], env=env, check=True, capture_output=True)
            # With a controller: the source it was given, not what is on the ESP.
            return ((root if controller else esp / "EFI/wootc") / name).read_bytes()

    def test_the_controller_is_given_the_overlay_with_the_updated_os_initramfs(self):
        self.assertEqual(self.sync(OVERLAY + OS_OLD, OS_NEW, controller=True), OVERLAY + OS_NEW)

    def test_a_native_boot_keeps_the_overlay_of_the_native_initramfs(self):
        self.assertEqual(
            self.sync(OVERLAY + OS_OLD, OS_NEW, name="native-initramfs.img", graduated=True,
                      cmdline=f"root=UUID={NATIVE_ROOT}"),
            OVERLAY + OS_NEW)

    def test_the_systemd_boot_route_keeps_the_overlay(self):
        self.assertEqual(self.sync(OVERLAY + OS_OLD, OS_NEW, conf="BOOTLOADER=systemd\n"),
                         OVERLAY + OS_NEW)

    def test_the_overlay_that_the_deployer_builds_survives_an_update(self):
        if not shutil.which("cpio"):
            self.skipTest("cpio is missing: the deployer's overlay cannot be built here")
        with tempfile.TemporaryDirectory() as tmp:
            built = build_deployer_initramfs(Path(tmp), OS_OLD)
        self.assertTrue(built.endswith(OS_OLD))
        overlay = built[:-len(OS_OLD)]
        self.assertTrue(overlay.startswith(b"070701"))
        self.assertEqual(self.sync(built, OS_NEW), overlay + OS_NEW)

    def test_the_overlay_stays_in_front_of_the_same_os_initramfs(self):
        self.assertEqual(self.sync(OVERLAY + OS_OLD, OS_OLD), OVERLAY + OS_OLD)

    def test_the_overlay_moves_in_front_of_an_updated_os_initramfs(self):
        self.assertEqual(self.sync(OVERLAY + OS_OLD, OS_NEW, runs=2), OVERLAY + OS_NEW)

    def test_an_initramfs_without_the_overlay_is_replaced_whole(self):
        self.assertEqual(self.sync(OS_OLD, OS_NEW), OS_NEW)

    def test_a_whole_initramfs_with_the_attach_script_is_not_an_overlay(self):
        whole = cpio("early_cpio", "init", "usr/lib/wootc/wootc-attach-loop.sh")
        self.assertEqual(self.sync(whole, OS_NEW), OS_NEW)


if __name__ == "__main__":
    unittest.main()
