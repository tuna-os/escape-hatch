"""GitHub's `latest` release is always an app release (media-writer-v*).

This repository also releases the Windows installers (v*) and bootc-migrate
(bootc-migrate-v*), but it has one `latest`. iso.tunaos.org, README.md and the
app pages link releases/latest/download/<app file>. When another release is
`latest`, each of these links is a 404. windows/tests/unit/release-pipeline.bats
runs the step that gives `latest` back after a Windows release.
"""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"
APP_RELEASE = "release.yml"


def code(source):
    """The text without its comment lines, and with continued lines joined."""
    return re.sub(r"(?m)^[ \t]*#[^\n]*\n", "", source).replace("\\\n", " ")


class LatestRelease(unittest.TestCase):
    def test_only_the_app_release_asks_for_latest(self):
        creators = set()
        for path in sorted(WORKFLOWS.glob("*.yml")):
            source = code(path.read_text())
            with self.subTest(workflow=path.name):
                for command in re.findall(r"\bgh release create\b[^\n]*", source):
                    creators.add(path.name)
                    # Without the flag, GitHub decides by date and version.
                    wanted = r"--latest(?!=)" if path.name == APP_RELEASE else r"--latest=false\b"
                    self.assertRegex(command, wanted)
                for step in re.split(r"(?m)^ *- (?=\w+:)", source):
                    if "uses: softprops/action-gh-release@" in step:
                        creators.add(path.name)
                        self.assertRegex(step, r"(?m)^ *make_latest: false$")
        # The scan sees the three release lines of this repository.
        self.assertLessEqual({APP_RELEASE, "bootc-migrate-release.yml", "windows-release.yml"}, creators)


if __name__ == "__main__":
    unittest.main()
