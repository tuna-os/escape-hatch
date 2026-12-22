"""docs/testing.md names the E2E proof check and the workflows it accepts (#598).

Apart from test_e2e_proof_gate.py, because the gate job checks out only
.github/scripts and has no docs/. No YAML dependency: the runner image need
not ship one.
"""

import re
import unittest
from pathlib import Path

from e2e_proof_gate import E2E_WORKFLOWS

ROOT = Path(__file__).resolve().parents[2]
GATE = (ROOT / ".github/workflows/e2e-proof-gate.yml").read_text(encoding="utf-8")
DOC = (ROOT / "docs/testing.md").read_text(encoding="utf-8")


class E2EProofDocs(unittest.TestCase):
    def section(self):
        match = re.search(r"^## E2E proof gate\n(.*?)(?=^## |\Z)", DOC, re.M | re.S)
        self.assertIsNotNone(match, "docs/testing.md has no E2E proof gate section")
        return match[1]

    def test_gate_reruns_on_description_edits(self):
        types = re.search(r"^  pull_request:\n    types: \[(.*)\]", GATE, re.M)[1]
        self.assertLessEqual(
            {"opened", "synchronize", "reopened", "edited"}, set(types.split(", "))
        )

    def test_check_name_is_documented(self):
        job = re.search(r"^jobs:\n  ([\w-]+):", GATE, re.M)[1]
        self.assertIn(f"`{job}`", self.section())

    def test_accepted_workflows_are_documented(self):
        listed = re.findall(r"^\| `([\w-]+\.yml)` \|", self.section(), re.M)
        self.assertEqual(sorted(Path(w).name for w in E2E_WORKFLOWS), sorted(listed))

    def test_accepted_workflows_exist(self):
        self.assertEqual([], [w for w in E2E_WORKFLOWS if not (ROOT / w).is_file()])


if __name__ == "__main__":
    unittest.main()
