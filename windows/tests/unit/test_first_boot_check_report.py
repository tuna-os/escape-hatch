#!/usr/bin/env python3
"""Controls for the E2E arrival-check report (tests/e2e/lib/first_boot_check_report.py)."""
import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HELPER = ROOT / "tests/e2e/lib/first_boot_check_report.py"
spec = importlib.util.spec_from_file_location("first_boot_check_report", HELPER)
report = importlib.util.module_from_spec(spec)
spec.loader.exec_module(report)

RECOVERY = {"network-none": {"title": "t", "steps": ["a step"]},
            "files-missing": {"title": "t", "steps": ["a step"]},
            "windows-entry-missing": {"title": "t", "steps": ["a step"]}}


def result(**overrides):
    """A result where only the network has a problem (a VM can lack Wi-Fi)."""
    data = {"checks": [
        {"id": "network", "status": "problem", "recovery": "network-none"},
        {"id": "files", "status": "ok", "recovery": None},
        {"id": "windows-entry", "status": "ok", "recovery": None}],
        "always": ["login", "go-back", "linux-does-not-start"],
        "recovery": RECOVERY}
    data.update(overrides)
    return data


def set_check(data, identifier, status, recovery=None):
    for item in data["checks"]:
        if item["id"] == identifier:
            item.update(status=status, recovery=recovery)
    return data


def removed_windows():
    """What the tool reports once Windows is removed: no entry, no go-back."""
    data = result(always=["login", "linux-does-not-start"])
    data["checks"] = [item for item in data["checks"] if item["id"] != "windows-entry"]
    return data


class Judge(unittest.TestCase):
    def test_good_result_has_no_mismatch_and_reports_wifi_as_observed(self):
        lines, mismatches = report.judge(result())
        self.assertEqual(mismatches, [])
        self.assertIn("network\tproblem\tnetwork-none", lines)
        self.assertEqual(len(lines), 3)

    def test_files_not_ok_is_exactly_one_mismatch_with_bitlocker_off(self):
        data = set_check(result(), "files", "problem", "files-missing")
        _, mismatches = report.judge(data)
        self.assertEqual(len(mismatches), 1)
        self.assertIn("files", mismatches[0])
        self.assertIn("expected ok", mismatches[0])

    def test_files_not_ok_is_no_mismatch_with_bitlocker_on(self):
        data = set_check(result(), "files", "problem", "files-missing")
        self.assertEqual(report.judge(data, bitlocker=True)[1], [])

    def test_windows_entry_not_ok_is_exactly_one_mismatch(self):
        data = set_check(result(), "windows-entry", "problem", "windows-entry-missing")
        _, mismatches = report.judge(data)
        self.assertEqual(len(mismatches), 1)
        self.assertIn("windows-entry", mismatches[0])
        self.assertIn("expected ok", mismatches[0])

    def test_absent_files_or_windows_entry_with_go_back_present_is_a_mismatch(self):
        for gone in ("files", "windows-entry"):
            data = result()
            data["checks"] = [item for item in data["checks"] if item["id"] != gone]
            self.assertEqual(len(report.judge(data)[1]), 1, gone)

    def test_always_must_hold_both_entry_points(self):
        for lacking in ("go-back", "linux-does-not-start"):
            data = result(always=[key for key in ("login", "go-back", "linux-does-not-start") if key != lacking])
            _, mismatches = report.judge(data)
            self.assertEqual(len(mismatches), 1, lacking)
            self.assertIn(lacking, mismatches[0])

    def test_removed_windows_drops_entry_and_go_back_without_a_mismatch(self):
        self.assertEqual(report.judge(removed_windows())[1], [])

    def test_removed_windows_still_needs_linux_does_not_start(self):
        data = removed_windows()
        data["always"] = ["login"]
        self.assertEqual(len(report.judge(data)[1]), 1)

    def test_go_back_without_windows_entry_is_not_taken_as_removal(self):
        data = removed_windows()
        data["always"] = ["login", "go-back", "linux-does-not-start"]
        self.assertEqual(len(report.judge(data)[1]), 1)

    def test_windows_entry_without_go_back_is_not_taken_as_removal(self):
        data = result(always=["login", "linux-does-not-start"])
        self.assertEqual(len(report.judge(data)[1]), 1)

    def test_problem_or_unknown_without_a_recovery_step_is_a_mismatch(self):
        data = result(recovery={"network-none": {"title": "t", "steps": []}})
        data["checks"].append({"id": "sound", "status": "unknown", "recovery": "missing-id"})
        data["checks"].append({"id": "updates", "status": "unknown", "recovery": None})
        _, mismatches = report.judge(data)
        self.assertEqual(len(mismatches), 3)

    def test_ok_check_needs_no_recovery_step(self):
        data = result()
        data["checks"].append({"id": "sound", "status": "ok", "recovery": None})
        self.assertEqual(report.judge(data)[1], [])


class Load(unittest.TestCase):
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


class Main(unittest.TestCase):
    """The command line that run-e2e.sh uses."""

    def run_helper(self, data, *args):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "r.json"
            if isinstance(data, str):
                path.write_text(data)
            elif data is not None:
                path.write_text(json.dumps(data))
            done = subprocess.run([sys.executable, str(HELPER), str(path), *args],
                                  capture_output=True, text=True, timeout=30)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout.splitlines()

    def mismatches(self, lines):
        return [line for line in lines if line.startswith("mismatch:")]

    def test_bitlocker_on_and_off_are_read_from_the_command_line(self):
        data = set_check(result(), "files", "problem", "files-missing")
        self.assertEqual(len(self.mismatches(self.run_helper(data, "--bitlocker", "off"))), 1)
        self.assertEqual(len(self.mismatches(self.run_helper(data))), 1)
        self.assertEqual(self.mismatches(self.run_helper(data, "--bitlocker", "on")), [])

    def test_prints_one_line_per_check(self):
        lines = self.run_helper(result(), "--bitlocker", "off")
        self.assertEqual(lines, ["network\tproblem\tnetwork-none", "files\tok\t-", "windows-entry\tok\t-"])

    def test_unreadable_or_missing_result_prints_not_run_and_exits_zero(self):
        self.assertTrue(self.run_helper("not json")[0].startswith("not run"))
        self.assertTrue(self.run_helper(None)[0].startswith("not run"))
        self.assertTrue(self.run_helper({"checks": "x"})[0].startswith("not run"))

    def test_no_argument_prints_not_run_and_exits_zero(self):
        done = subprocess.run([sys.executable, str(HELPER)], capture_output=True, text=True, timeout=30)
        self.assertEqual(done.returncode, 0)
        self.assertTrue(done.stdout.startswith("not run"))


if __name__ == "__main__":
    unittest.main()
