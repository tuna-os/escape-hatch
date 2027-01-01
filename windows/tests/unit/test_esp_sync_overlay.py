"""The deployer's ESP initramfs is a wootc overlay cpio in front of the OS's
initramfs. The overlay brings the NTFS driver that mounts the Windows volume,
so wootc-esp-sync must keep it when it publishes the OS's initramfs (#948: the
restart booted the OS's file alone and never mounted root.disk)."""

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

SYNC = Path(__file__).resolve().parents[2] / "payload/migration/wootc-esp-sync"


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


class EspSyncOverlay(unittest.TestCase):
    def sync(self, on_esp, os_initramfs, cmdline="loop=/wootc/disks/root.disk wootc.host_uuid=AB",
             name="phase2-initramfs.img", runs=1):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            boot, esp = root / "boot", root / "esp"
            (boot / "loader/entries").mkdir(parents=True)
            (boot / "loader/entries/ostree-1.conf").write_text(
                "linux /vmlinuz\ninitrd /initrd\noptions root=UUID=1234 rw\n")
            (boot / "vmlinuz").write_text("kernel")
            (boot / "initrd").write_bytes(os_initramfs)
            (esp / "EFI/wootc").mkdir(parents=True)
            (esp / "EFI/wootc/grub.cfg").write_text("# wootc\n")
            (esp / "EFI/wootc" / name).write_bytes(on_esp)
            (root / "cmdline").write_text(cmdline + "\n")
            (root / "conf").write_text("PHASE2_CONSOLE=verbose\n")
            env = dict(os.environ, WOOTC_ESP_DIR=str(esp), WOOTC_ESP_CONF=str(root / "conf"),
                       WOOTC_BOOT_DIR=str(boot), WOOTC_CMDLINE=str(root / "cmdline"),
                       WOOTC_HOST_DIR=str(root / "host"), WOOTC_RW_DIR=str(root / "rw"),
                       WOOTC_ESP_CONTROL=str(root / "absent"), WOOTC_KMSG=str(root / "kmsg"))
            for _ in range(runs):
                subprocess.run(["bash", str(SYNC)], env=env, check=True, capture_output=True)
            return (esp / "EFI/wootc" / name).read_bytes()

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
