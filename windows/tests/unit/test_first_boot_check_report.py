#!/usr/bin/env python3
"""Controls for the E2E arrival-check report (tests/e2e/lib/first_boot_check_report.py)."""
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location(
    "first_boot_check_report", ROOT / "tests/e2e/lib/first_boot_check_report.py")
report = importlib.util.module_from_spec(spec)
spec.loader.exec_module(report)


def result(**overrides):
    data = {"checks": [
        {"id": "files", "status": "ok", "recovery": None},
        {"id": "windows-entry", "status": "ok", "recovery": None},
        {"id": "network", "status": "problem", "recovery": "network-none"}],
        "always": ["login", "go-back", "linux-does-not-start"],
        "recovery": {"network-none": {"title": "t", "steps": ["a step"]}}}
    data.update(overrides)
    return data


class FirstBootCheckReport(unittest.TestCase):
    def test_good_result_has_no_mismatch_and_reports_wifi_as_observed(self):
        lines, mismatches = report.judge(result())
        self.assertEqual(mismatches, [])
        self.assertIn("network\tproblem\tnetwork-none", lines)

    def test_known_facts_that_differ_are_mismatches(self):
        data = result(always=["login"])
        data["checks"][0]["status"] = "problem"
        data["checks"][1]["status"] = "unknown"
        _, mismatches = report.judge(data)
        text = "\n".join(mismatches)
        self.assertIn("files", text)
        self.assertIn("windows-entry", text)
        self.assertIn("go-back", text)
        self.assertIn("linux-does-not-start", text)

    def test_bitlocker_does_not_expect_files_ok(self):
        data = result()
        data["checks"][0]["status"] = "problem"
        data["checks"][0]["recovery"] = "network-none"
        _, mismatches = report.judge(data, bitlocker=True)
        self.assertEqual(mismatches, [])

    def test_problem_without_a_recovery_step_is_a_mismatch(self):
        data = result(recovery={"network-none": {"title": "t", "steps": []}})
        data["checks"].append({"id": "sound", "status": "unknown", "recovery": "missing-id"})
        _, mismatches = report.judge(data)
        self.assertEqual(len(mismatches), 2)

    def test_unreadable_json_is_not_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "r.json"
            path.write_text("not json")
            data, why = report.load(str(path))
            self.assertIsNone(data)
            self.assertTrue(why)
            path.write_text(json.dumps({"checks": "x"}))
            self.assertIsNone(report.load(str(path))[0])
            self.assertIsNone(report.load(str(Path(tmp) / "absent"))[0])


if __name__ == "__main__":
    unittest.main()
