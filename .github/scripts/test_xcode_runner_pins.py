"""Renovate does not move a job that needs Xcode 16 to a newer macOS runner (#1197).

The pre-Tahoe jobs select an installed Xcode 16.x. The macos-26 image has only
Xcode 26.x, so a major bump of their runner cannot pass.
"""

import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def held_files():
    """The files in which Renovate proposes no major macOS runner update."""
    rules = json.loads((ROOT / "renovate.json").read_text())["packageRules"]
    return {
        name
        for rule in rules
        if rule.get("enabled") is False
        and rule.get("matchDatasources") == ["github-runners"]
        and rule.get("matchPackageNames") == ["macos"]
        and rule.get("matchUpdateTypes") == ["major"]
        for name in rule.get("matchFileNames", [])
    }


class XcodeRunnerPins(unittest.TestCase):
    def test_xcode_16_workflows_hold_the_runner(self):
        needed = {
            path.relative_to(ROOT).as_posix()
            for path in (ROOT / ".github" / "workflows").glob("*.y*ml")
            if "/Applications/Xcode_16" in path.read_text()
        }
        self.assertTrue(needed, "no workflow needs Xcode 16: drop the hold and this test")
        self.assertEqual(needed - held_files(), set())


if __name__ == "__main__":
    unittest.main()
