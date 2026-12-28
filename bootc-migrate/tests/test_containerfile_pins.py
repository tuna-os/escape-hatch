"""Digest pins in the Containerfiles must carry the tag Renovate follows.

A pin written as ``image@sha256:...`` with no ``:tag`` does not say which
channel it came from, so Renovate cannot follow ``stable`` to a new digest.
The build resolves the digest, so the tag before ``@`` changes nothing at
build time.
"""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

UNTAGGED_PIN = re.compile(r"ghcr\.io/projectbluefin/dakota@sha256:")
STABLE_PIN = re.compile(r"ghcr\.io/projectbluefin/dakota:stable@sha256:[0-9a-f]{64}\b")


class ContainerfilePins(unittest.TestCase):
    def test_no_containerfile_pins_dakota_without_a_tag(self):
        for path in sorted(ROOT.glob("Containerfile*")):
            with self.subTest(containerfile=path.name):
                self.assertNotRegex(path.read_text(), UNTAGGED_PIN)

    def test_migration_containerfiles_pin_the_stable_channel(self):
        for name in ("Containerfile.lvm", "Containerfile.xfs"):
            with self.subTest(containerfile=name):
                self.assertRegex((ROOT / name).read_text(), STABLE_PIN)


if __name__ == "__main__":
    unittest.main()
