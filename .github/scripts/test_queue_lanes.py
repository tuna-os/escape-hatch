"""The merge queue runs the heavy jobs that a pull request skips."""
import json
import os
import subprocess
import unittest
from pathlib import Path

import yaml

import queue_lanes

WORKFLOWS = Path(__file__).resolve().parents[1] / "workflows"


def load(name):
    return yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))


GATE = load("e2e-proof-gate.yml")
VERDICT = next(s for s in GATE["jobs"]["e2e-proof-gate"]["steps"] if s.get("name") == "Merge queue")["run"]
LANE_JOBS = {"linux": "queue-linux", "macos-move": "queue-macos-move", "winui": "queue-winui"}


def verdict(results=None, selected=()):
    needs = {name: {"result": "success", "outputs": {}}
             for name in ("queue-changes", "queue-tests", "queue-catalog")}
    needs["queue-changes"]["outputs"] = {l: "true" if l in selected else "false" for l in LANE_JOBS}
    for lane, job in LANE_JOBS.items():
        needs[job] = {"result": "success" if lane in selected else "skipped", "outputs": {}}
    for job, result in (results or {}).items():
        needs[job]["result"] = result
    return subprocess.run(["bash", "-e", "-c", VERDICT], capture_output=True,
                          env={**os.environ, "NEEDS": json.dumps(needs)}).returncode


class Gate(unittest.TestCase):
    def test_passes_when_selected_lanes_pass_and_others_are_skipped(self):
        self.assertEqual(verdict(), 0)
        self.assertEqual(verdict(selected=tuple(LANE_JOBS)), 0)

    def test_fails_when_a_lane_fails(self):
        for lane, job in LANE_JOBS.items():
            for result in ("failure", "cancelled", "skipped"):
                with self.subTest(job=job, result=result):
                    self.assertNotEqual(verdict({job: result}, selected=(lane,)), 0)

    def test_fails_when_a_required_job_does_not_succeed(self):
        for job in ("queue-changes", "queue-tests", "queue-catalog"):
            for result in ("failure", "cancelled", "skipped"):
                with self.subTest(job=job, result=result):
                    self.assertNotEqual(verdict({job: result}), 0)

    def test_the_gate_waits_for_every_queue_job(self):
        queued = {n for n in GATE["jobs"] if n.startswith("queue-")}
        self.assertEqual(set(GATE["jobs"]["e2e-proof-gate"]["needs"]), queued)


class Lanes(unittest.TestCase):
    def test_paths(self):
        self.assertEqual(queue_lanes.lanes(["docs/x.md"]), dict.fromkeys(LANE_JOBS, False))
        self.assertTrue(queue_lanes.lanes(["linux/tests/a.py"])["linux"])
        self.assertTrue(queue_lanes.lanes(["windows/payload/migration/a/b.sh"])["macos-move"])
        self.assertTrue(queue_lanes.lanes(["macos/macos-app/Bootsahi/Sources/x/MoveView.swift"])["macos-move"])
        self.assertTrue(queue_lanes.lanes(["windows/app/serve_x.go"])["winui"])
        self.assertFalse(queue_lanes.lanes(["windows/app/x/serve.go"])["winui"])

    def test_every_lane_is_a_filter_of_pr_yml(self):
        self.assertLessEqual(set(queue_lanes.LANES.values()), set(queue_lanes.filters()))


class SkippedOnPullRequest(unittest.TestCase):
    def test_each_moved_job_runs_in_the_queue(self):
        for name, job in (("macos-move.yml", "rehearsal"), ("windows-winui-preview.yml", "preview-packaging"),
                          ("windows-ci.yml", "build-deployer"), ("windows-ci.yml", "integration")):
            with self.subTest(job=job):
                condition = load(name)["jobs"][job]["if"]
                self.assertIn("github.event_name != 'pull_request'", condition)
                self.assertNotIn("merge_group", condition)
        for job in ("flatpak", "verify"):
            arch = load("linux.yml")["jobs"][job]["strategy"]["matrix"]["arch"]
            self.assertIn("""github.event_name == 'merge_group' && '["aarch64"]'""", arch)


if __name__ == "__main__":
    unittest.main()
