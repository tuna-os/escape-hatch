#!/usr/bin/env python3
"""Tests for the E2E rerun policy: classify first, rerun once, no blind dispatch."""

import datetime as dt
import importlib.util
import json
import re
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
WORKFLOWS = HERE.parent / "workflows"
spec = importlib.util.spec_from_file_location("e2e_rerun", HERE / "e2e_rerun.py")
rerun = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rerun)

REPO = "tuna-os/escape-hatch"
TODAY = dt.date(2026, 12, 22)
ENTRY = {"job": "run / e2e", "repo": REPO, "issue": "tuna-os/escape-hatch#1", "expires": "2026-12-31"}


def job(name="run / e2e", conclusion="failure", verdict=None):
    steps = [{"name": rerun.STEP_PREFIX + v, "conclusion": "success" if v == verdict else "skipped"}
             for v in sorted(rerun.INFRA_VERDICTS)]
    return {"name": name, "conclusion": conclusion, "steps": steps}


def run(number, conclusion="failure", attempt=1, title="a", status="completed"):
    return {"id": number, "conclusion": conclusion, "run_attempt": attempt, "display_title": title,
            "status": status, "head_sha": "a" * 40}


class FakeGitHub:
    def __init__(self, runs, jobs):
        self.runs, self.jobs_by_run, self.reruns = runs, jobs, []

    def run(self, run_id):
        return next(r for r in self.runs if r["id"] == run_id)

    def runs_of_sha(self, sha):
        return [r for r in self.runs if r["head_sha"] == sha]

    def jobs(self, run):
        return self.jobs_by_run[run["id"]]

    def rerun(self, run_id):
        self.reruns.append(run_id)


class Classify(unittest.TestCase):
    def classify(self, jobs, entries=()):
        return rerun.classify(jobs, list(entries), REPO, TODAY)[0]

    def test_a_harness_verdict_is_infra(self):
        for verdict in rerun.INFRA_VERDICTS:
            with self.subTest(verdict):
                self.assertTrue(self.classify([job(verdict=verdict), job("publish", "skipped")]))

    def test_an_unclassified_failure_is_deterministic(self):
        self.assertFalse(self.classify([job()]))
        self.assertFalse(self.classify([job(conclusion="timed_out")]))

    def test_every_failed_job_needs_a_cause(self):
        self.assertFalse(self.classify([job(verdict="qga-channel-lost"), job("native-proof / x")]))

    def test_a_red_without_a_failed_job_is_deterministic(self):
        self.assertFalse(self.classify([job(conclusion="cancelled")]))

    def test_quarantine_counts_only_for_its_job_and_repo_until_it_expires(self):
        self.assertTrue(self.classify([job()], [ENTRY]))
        self.assertTrue(self.classify([job()], [{**ENTRY, "expires": "2026-12-22"}]))
        for change in ({"expires": "2026-12-21"}, {"job": "run"}, {"repo": "tuna-os/other"}):
            with self.subTest(change):
                self.assertFalse(self.classify([job()], [{**ENTRY, **change}]))


class RerunOnce(unittest.TestCase):
    def rerun(self, one, jobs):
        api = FakeGitHub([one], {one["id"]: jobs})
        rerun.rerun_once(api, one["id"], [], REPO, TODAY)
        return api.reruns

    def test_a_first_infra_red_is_rerun(self):
        self.assertEqual(self.rerun(run(7), [job(verdict="serial-feed-lost")]), [7])

    def test_every_red_conclusion_is_classified(self):
        for red in sorted(rerun.RED):
            with self.subTest(red):
                known = [job(conclusion=red, verdict="serial-feed-lost")]
                self.assertEqual(self.rerun(run(7, red), known), [7])
                self.assertEqual(self.rerun(run(7, red), [job(conclusion=red)]), [])

    def test_nothing_else_is(self):
        flake = [job(verdict="serial-feed-lost")]
        self.assertEqual(self.rerun(run(7, attempt=2), flake), [])
        self.assertEqual(self.rerun(run(7, conclusion="success"), flake), [])
        self.assertEqual(self.rerun(run(7, conclusion="cancelled"), flake), [])
        self.assertEqual(self.rerun(run(7, status="in_progress"), flake), [])
        self.assertEqual(self.rerun(run(7), [job()]), [])


class Guard(unittest.TestCase):
    def blocked(self, older, jobs):
        api = FakeGitHub([run(9, None, status="in_progress"), *older], jobs)
        found = rerun.blocking_run(api, 9, [], REPO, TODAY)
        return found and found["id"]

    def test_a_deterministic_red_of_the_same_inputs_blocks(self):
        for red in sorted(rerun.RED):
            with self.subTest(red):
                self.assertEqual(self.blocked([run(8, red)], {8: [job(conclusion=red)]}), 8)

    def test_only_the_last_verdict_counts(self):
        self.assertIsNone(self.blocked([run(8, "success"), run(7)], {7: [job()]}))
        self.assertEqual(self.blocked([run(8, "cancelled"), run(7)], {7: [job()]}), 7)

    def test_an_infra_red_other_inputs_or_no_history_pass(self):
        self.assertIsNone(self.blocked([run(8)], {8: [job(verdict="qga-channel-lost")]}))
        self.assertIsNone(self.blocked([run(8, title="b")], {8: [job()]}))
        self.assertIsNone(self.blocked([], {}))

    def test_a_refused_dispatch_is_not_a_verdict(self):
        refused = [job(rerun.GUARD_JOB)]
        self.assertEqual(self.blocked([run(8), run(7)], {8: refused, 7: [job()]}), 7)
        self.assertIsNone(self.blocked([run(8)], {8: refused}))


class Quarantine(unittest.TestCase):
    def load(self, text):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "flaky-jobs.yml"
            path.write_text(text)
            return rerun.load_quarantine(path)

    def test_the_shipped_list_is_valid(self):
        self.assertIsInstance(rerun.load_quarantine(HERE.parent / "flaky-jobs.yml"), list)

    def test_an_entry_needs_every_field(self):
        self.assertEqual(self.load("# note\n" + json.dumps({"quarantine": [ENTRY]})), [ENTRY])
        bad = [{k: v for k, v in ENTRY.items() if k != field} for field in ENTRY]
        bad += [{**ENTRY, "expires": "soon"}, {**ENTRY, "issue": "later"}, {**ENTRY, "extra": "x"}]
        for entry in bad:
            with self.subTest(entry), self.assertRaises(ValueError):
                self.load(json.dumps({"quarantine": [entry]}))


class Wiring(unittest.TestCase):
    """The names that the workflows and the script must share."""

    def test_the_e2e_workflow_does_not_dispatch_itself(self):
        source = (WORKFLOWS / "windows-e2e-gui.yml").read_text()
        self.assertNotIn("gh workflow run", source)
        self.assertNotIn("flake_retry", source)
        self.assertNotIn("actions: write", source)

    def test_each_verdict_has_its_step(self):
        source = (WORKFLOWS / "windows-e2e-hosted.yml").read_text()
        steps = re.findall(r"- name: '?" + re.escape(rerun.STEP_PREFIX) + r"([\w-]+)'?\n"
                           r" +if: \$\{\{ always\(\) && steps\.flake\.outputs\.verdict == '([\w-]+)' \}\}", source)
        self.assertEqual(sorted(steps), [(v, v) for v in sorted(rerun.INFRA_VERDICTS)])

    def test_the_guard_runs_before_both_lanes(self):
        source = (WORKFLOWS / "windows-e2e-gui.yml").read_text().split("\njobs:\n", 1)[1]

        def job_text(name):
            return re.split(r"(?m)^  \S", f"\n{source}".split(f"\n  {name}:\n", 1)[1])[0]

        # A skipped guard would also skip publish, which needs both lanes.
        self.assertNotRegex(job_text(rerun.GUARD_JOB), r"(?m)^    if:")
        for lane in ("run", "native-proof"):
            body = job_text(lane)
            with self.subTest(lane):
                self.assertIn(f"needs: {rerun.GUARD_JOB}\n", body)

    def test_the_rerun_listens_to_the_e2e_workflow(self):
        gui = re.search(r"(?m)^name: (.+)$", (WORKFLOWS / "windows-e2e-gui.yml").read_text())[1]
        source = (WORKFLOWS / "windows-soak-ledger.yml").read_text()
        self.assertIn(f"workflows: ['{gui}']", source)
        self.assertIn("e2e_rerun.py rerun", source)

    def test_every_red_conclusion_reaches_the_classifier(self):
        source = (WORKFLOWS / "windows-soak-ledger.yml").read_text()
        condition = re.search(r"(?m)^  rerun-infra-failures:\n    if: (.+)$", source)[1]
        listed = re.search(r"contains\(fromJSON\('(\[[^']*\])'\), github\.event\.workflow_run\.conclusion\)", condition)
        self.assertIsNotNone(listed, condition)
        self.assertEqual(set(json.loads(listed[1])), rerun.RED)
        # A second, narrower comparison would bring the gap back.
        self.assertEqual(condition.count("workflow_run.conclusion"), 1)

    def test_a_queued_ledger_run_cannot_drop_the_rerun(self):
        # A group keeps one pending run and cancels the older ones. Only the
        # job that writes the ledger may wait in it.
        head, body = (WORKFLOWS / "windows-soak-ledger.yml").read_text().split("\njobs:\n", 1)
        self.assertNotRegex(head, r"(?m)^concurrency:")
        before_record, record = body.split("\n  record:\n", 1)
        self.assertNotIn("concurrency:", before_record)
        self.assertIn("    concurrency:\n      group: native-soak-ledger\n      cancel-in-progress: false\n", record)


if __name__ == "__main__":
    unittest.main()
