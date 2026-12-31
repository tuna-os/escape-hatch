"""The interruption matrix stays complete and honest (#1134)."""

import copy
import unittest

import interruption_matrix as m

MATRIX = m.load()
RUN = "https://github.com/tuna-os/escape-hatch/actions/runs/1"


class Matrix(unittest.TestCase):
    def test_matrix_is_valid(self):
        self.assertEqual([], m.problems(MATRIX))

    def test_page_matches_the_matrix(self):
        self.assertEqual(m.render(MATRIX), m.PAGE.read_text(encoding="utf-8"))

    def test_ci_runs_when_a_named_file_changes(self):
        workflow = (m.ROOT / ".github/workflows/pr.yml").read_text(encoding="utf-8")
        filters = workflow.split("        actionlint:\n")[1].split("        actions-security:")[0]
        named = {t.split("::")[0] for c in MATRIX["cells"] for t in c.get("tests", [])}
        named |= {"docs/interruption-matrix.json", "docs/interruption-matrix.md"}
        for path in sorted(p for p in named if not p.startswith(".github/")):
            self.assertIn(f"- '{path}'\n", filters)


class Rules(unittest.TestCase):
    def broken(self, change):
        matrix = copy.deepcopy(MATRIX)
        change(matrix)
        return "\n".join(m.problems(matrix))

    def cell(self, matrix, status):
        return next(c for c in matrix["cells"] if c["status"] == status)

    def test_missing_combination(self):
        self.assertIn("missing", self.broken(lambda x: x["cells"].pop()))

    def test_duplicate_combination(self):
        self.assertIn("twice", self.broken(lambda x: x["cells"].append(x["cells"][0])))

    def test_proven_needs_a_run(self):
        change = lambda x: self.cell(x, "unproven").update(status="proven")
        self.assertIn("run URL", self.broken(change))

    def test_named_test_must_exist(self):
        prefix = "windows/app/boot_txn_test.go::TestBootTxnPowerCut"
        for ref in ("no/such/file::x", "docs/migrators.md::no-such-test-name", prefix):
            change = lambda x: self.cell(x, "unproven").update(tests=[ref])
            self.assertIn(ref, self.broken(change))

    def test_unproven_needs_a_test(self):
        change = lambda x: self.cell(x, "unproven").update(tests=[])
        self.assertIn("needs an entry in `tests`", self.broken(change))

    def test_not_run_has_no_test(self):
        def change(x):
            self.cell(x, "unproven").update(status="not run")

        self.assertIn("cannot have `tests`", self.broken(change))

    def test_not_applicable_needs_a_reason(self):
        change = lambda x: self.cell(x, "not applicable").pop("note")
        self.assertIn("reason", self.broken(change))

    def test_recommended_path_needs_every_cell_proven(self):
        change = lambda x: x["paths"]["linux-keep"].update(newcomer_recommended=True)
        self.assertIn("recommended", self.broken(change))

        def prove_all(x):
            change(x)
            for c in x["cells"]:
                if c["path"] == "linux-keep" and c["status"] != "not applicable":
                    c.update(status="proven", run=RUN)

        self.assertEqual("", self.broken(prove_all))


if __name__ == "__main__":
    unittest.main()
