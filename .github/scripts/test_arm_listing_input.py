#!/usr/bin/env python3
"""A dispatch of helper.yml can choose the listing of the ARM stick boot (#946).

No YAML dependency: the runner image need not ship one.
"""

import re
import unittest
from pathlib import Path

WORKFLOW = Path(__file__).resolve().parents[1] / "workflows" / "helper.yml"
DEFAULT = "razorfinos-org/razorfin-arm"


def block(text, key, indent):
    """The lines under `key:` at this indent, up to the next key at or above it."""
    match = re.search(rf"^ {{{indent}}}{key}:\n((?:(?: {{{indent + 1},}}.*)?\n)+)", text, re.M)
    return match.group(1) if match else ""


class ArmListingInput(unittest.TestCase):
    def setUp(self):
        self.text = WORKFLOW.read_text()

    def test_dispatch_takes_a_listing(self):
        declared = block(self.text, "arm_listing", 6)
        self.assertRegex(declared, r"(?m)^ +type: string$")
        self.assertRegex(declared, rf"(?m)^ +default: {DEFAULT}$")

    def test_job_builds_the_chosen_listing(self):
        job = block(self.text, "arm-listing-smoke", 2)
        self.assertIn(f"LISTING: ${{{{ inputs.arm_listing || '{DEFAULT}' }}}}\n", job)
        self.assertIn('--bootables "$LISTING"', job)

    def test_input_reaches_scripts_only_through_env(self):
        uses = [line.strip() for line in self.text.splitlines()
                if re.search(r"inputs\.arm_listing\b", line)]
        self.assertEqual([u.split(":")[0] for u in uses], ["LISTING"])


if __name__ == "__main__":
    unittest.main()
