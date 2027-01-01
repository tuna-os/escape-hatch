"""The Try VM workflow builds pull request sources, so its actions are immutable (#1161).

A tag such as `@v6` can move. Each `uses:` of linux-try-vm.yml names a full
commit, and actions.lock lists the same commits for that workflow.
"""

import re
import unittest
from pathlib import Path

GITHUB = Path(__file__).resolve().parents[1]
WORKFLOW = "linux-try-vm.yml"
USES = re.compile(r"(?m)^\s*-?\s*uses:\s*(\S+)")
FULL_SHA = re.compile(r"^[\w.-]+/[\w.-]+(?:/[\w./-]+)?@[0-9a-f]{40}$")


def used():
    return USES.findall((GITHUB / "workflows" / WORKFLOW).read_text())


def locked():
    lock = (GITHUB / "workflows" / "actions.lock").read_text()
    block = re.search(
        rf"(?m)^    '\.github/workflows/{re.escape(WORKFLOW)}':\n((?:        - .*\n)+)", lock
    )
    return re.findall(r"'([^']+)'", block.group(1)) if block else []


class TryVmWorkflowPins(unittest.TestCase):
    def test_every_action_is_a_full_commit(self):
        uses = used()
        self.assertTrue(uses)
        self.assertEqual([u for u in uses if not FULL_SHA.match(u)], [])

    def test_lock_lists_the_same_commits(self):
        # flatpak-builder is a subdirectory of the locked repository.
        repos = sorted({re.sub(r"^([^/]+/[^/@]+)[^@]*@", r"\1@", u) for u in used()})
        self.assertEqual(sorted(locked()), repos)


if __name__ == "__main__":
    unittest.main()
