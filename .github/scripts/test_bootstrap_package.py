"""The bootstrap build publishes where this repository may write, and the payload job reads it (#1064)."""

import re
import subprocess
import unittest
from pathlib import Path

WORKFLOWS = Path(__file__).resolve().parents[1] / "workflows"
BUILD = (WORKFLOWS / "macos-build-bootstrap-image.yml").read_text()
PAYLOAD = (WORKFLOWS / "macos-build-payload.yml").read_text()
# A package under the repository's own name, which its GITHUB_TOKEN can write.
PACKAGE = "ghcr.io/tuna-os/escape-hatch/bootsahi-bootstrap"
DIGEST = "@sha256:" + "a" * 64


class BootstrapPackage(unittest.TestCase):
    def test_build_publishes_under_the_repository(self):
        self.assertEqual(re.findall(r"BOOTSTRAP_REPO: (\S+)", BUILD), [PACKAGE])

    def test_a_change_of_the_build_workflow_starts_a_main_run(self):
        push = BUILD.split("\n  push:\n")[-1].split("\npermissions:")[0]
        self.assertIn('- ".github/workflows/macos-build-bootstrap-image.yml"', push)

    def test_payload_accepts_only_that_package_by_digest(self):
        pattern = re.search(r'"\$PAYLOAD_IMAGE" =~ (\S+) \]\]', PAYLOAD).group(1)

        def accepts(ref):
            script = f'[[ "$1" =~ {pattern} ]]'
            return subprocess.run(["bash", "-c", script, "bash", ref]).returncode == 0

        self.assertTrue(accepts(PACKAGE + DIGEST))
        self.assertFalse(accepts("ghcr.io/tuna-os/bootsahi-bootstrap" + DIGEST))
        self.assertFalse(accepts(PACKAGE + ":latest"))

    def test_payload_logs_in_before_it_verifies(self):
        before = PAYLOAD.split("- name: Verify the bootstrap signature")[0]
        # skopeo reads podman's login; cosign verify reads its own.
        for tool in ("podman", "cosign"):
            self.assertRegex(before, rf"\| {tool} login ghcr\.io ")


if __name__ == "__main__":
    unittest.main()
