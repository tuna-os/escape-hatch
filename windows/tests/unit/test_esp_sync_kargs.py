"""wootc-esp-sync rebuilds the ESP menu from the OS's boot entry. The deployer's
own arguments are only in the menu it wrote, so the sync must carry them over
(#948: the second Linux boot had no agent request and no serial console)."""

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

SYNC = Path(__file__).resolve().parents[2] / "payload/migration/wootc-esp-sync"
AGENT = "systemd.wants=qemu-guest-agent.service"
SERIAL = "console=ttyS0,115200"


class EspSyncKargs(unittest.TestCase):
    def synced_linux_line(self, cmdline):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            boot, esp = root / "boot", root / "esp"
            (boot / "loader/entries").mkdir(parents=True)
            (boot / "loader/entries/ostree-1.conf").write_text(
                "linux /vmlinuz\ninitrd /initrd\noptions root=UUID=1234 rw\n")
            (boot / "vmlinuz").write_text("kernel")
            (boot / "initrd").write_text("initrd")
            (esp / "EFI/wootc").mkdir(parents=True)
            (esp / "EFI/wootc/grub.cfg").write_text("# wootc\n")
            (root / "cmdline").write_text(cmdline + "\n")
            (root / "conf").write_text("PHASE2_CONSOLE=verbose\n")
            env = dict(os.environ, WOOTC_ESP_DIR=str(esp), WOOTC_ESP_CONF=str(root / "conf"),
                       WOOTC_BOOT_DIR=str(boot), WOOTC_CMDLINE=str(root / "cmdline"),
                       WOOTC_HOST_DIR=str(root / "host"), WOOTC_RW_DIR=str(root / "rw"),
                       WOOTC_ESP_CONTROL=str(root / "absent"), WOOTC_KMSG=str(root / "kmsg"))
            subprocess.run(["bash", str(SYNC)], env=env, check=True, capture_output=True)
            text = (esp / "EFI/wootc/grub.cfg").read_text()
            return next(line.split() for line in text.splitlines()
                        if line.strip().startswith("linux "))

    def test_the_agent_request_and_the_serial_console_survive_a_sync(self):
        line = self.synced_linux_line(
            f"loop=/wootc/disks/root.disk wootc.host_uuid=AB {SERIAL} {AGENT}")
        self.assertIn(AGENT, line)
        self.assertIn(SERIAL, line)

    def test_nothing_is_added_that_the_running_boot_did_not_have(self):
        line = self.synced_linux_line("loop=/wootc/disks/root.disk wootc.host_uuid=AB")
        self.assertNotIn(AGENT, line)
        self.assertNotIn(SERIAL, line)


if __name__ == "__main__":
    unittest.main()
