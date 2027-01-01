#!/usr/bin/env python3
"""The KVM stick boot accepts the marker the catalog stick prints (#1061).

bonito:gnome ships tunaos-live-ready.service, so tacklebox adds no marker unit
of its own and TUNAOS_LIVE_READY is the only line on the serial port.

No YAML dependency: the runner image need not ship one.
"""

import re
import subprocess
import unittest
from pathlib import Path

WORKFLOW = Path(__file__).resolve().parents[1] / "workflows" / "helper.yml"


def job(text, name):
    match = re.search(rf"^  {name}:\n((?:(?:   .*)?\n)+)", text + "\n", re.M)
    return match.group(1) if match else ""


class KvmBootMarker(unittest.TestCase):
    def setUp(self):
        # Every grep of the serial log: the wait loop and the evidence line.
        self.greps = re.findall(r"""grep (-\w+) '([^']*)' "\$serial\"""",
                                job(WORKFLOW.read_text(), "kvm-boot-smoke"))

    def matches(self, flags, pattern, line):
        return subprocess.run(["grep", flags, pattern], input=line,
                              text=True, capture_output=True).returncode == 0

    def test_wait_and_evidence_accept_both_markers(self):
        self.assertEqual(len(self.greps), 2)
        for flags, pattern in self.greps:
            for marker in ("TUNAOS_LIVE_READY", "TBOX_LIVE_READY"):
                with self.subTest(pattern=pattern, marker=marker):
                    self.assertTrue(self.matches(flags, pattern, f"{marker} uptime=41.2\r\n"))

    def test_other_serial_lines_do_not_pass(self):
        for flags, pattern in self.greps:
            for line in ("TUNAOS_LIVE_NET ipv4=10.0.2.15/24,\n",
                         "Tacklebox: live device did not appear within 60s\n"):
                with self.subTest(pattern=pattern, line=line):
                    self.assertFalse(self.matches(flags, pattern, line))


if __name__ == "__main__":
    unittest.main()
