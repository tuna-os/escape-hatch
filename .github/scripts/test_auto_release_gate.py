"""Runs the gate step of auto-release.yml against a fake gh."""
import json
import os
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "auto-release.yml"
LAST_TAG = "media-writer-v0.26.2"

# FAKE_STATE holds the runs of release.yml, the answer of `release view` and
# the dispatches that the gate made.
FAKE_GH = r'''#!/usr/bin/env python3
import json, os, subprocess, sys
path = os.environ["FAKE_STATE"]
state = json.load(open(path))
args = sys.argv[1:]

def answer(value):
    expression = args[args.index("--jq") + 1]
    done = subprocess.run(["jq", "-r", expression], input=json.dumps(value), text=True)
    sys.exit(done.returncode)

if args[:2] == ["release", "view"]:
    if state["release_error"]:
        sys.exit(state["release_error"])
elif args[:2] == ["run", "list"]:
    assert args[args.index("--branch") + 1] == state["last_tag"], args
    answer(state["runs"])
elif args[:2] == ["workflow", "run"]:
    state["dispatched"].append(args[2:])
    state["runs"].insert(0, {"databaseId": 999, "status": "queued", "conclusion": "",
                             "attempt": 1, "createdAt": "9999-01-01T00:00:00Z"})
    json.dump(state, open(path, "w"))
elif args[0] == "api" and any("/git/ref/tags/" in a for a in args):
    sys.exit("gh: Not Found (HTTP 404)")
elif args[0] == "api" and any("/actions/runs?" in a for a in args):
    answer({"workflow_runs": [{"name": "CI", "status": "completed",
                               "conclusion": "success", "html_url": "u"}]})
elif args[0] == "api" and any(a.endswith("/status") for a in args):
    answer({"total_count": 0, "state": "pending"})
else:
    sys.exit(f"unexpected gh call: {args}")
'''


def step_script(name):
    step = WORKFLOW.read_text().split(f"      - name: {name}\n", 1)[1]
    body = step.split("        run: |\n", 1)[1]
    lines = []
    for line in body.splitlines():
        if line.strip() and not line.startswith(" " * 10):
            break
        lines.append(line)
    return textwrap.dedent("\n".join(lines))


def run(identifier, conclusion, attempt=1, status="completed"):
    return {"databaseId": identifier, "status": status, "conclusion": conclusion,
            "attempt": attempt, "createdAt": "2026-12-18T21:32:00Z"}


class AutoReleaseGate(unittest.TestCase):
    def gate(self, runs, release_error="release not found", dry_run="false"):
        with tempfile.TemporaryDirectory() as directory:
            tmp = Path(directory)
            for name, source in (("gh", FAKE_GH), ("sleep", "#!/bin/sh\n")):
                (tmp / name).write_text(source)
                (tmp / name).chmod(0o755)
            state = tmp / "state.json"
            state.write_text(json.dumps({"runs": runs, "release_error": release_error,
                                         "last_tag": LAST_TAG, "dispatched": []}))
            output, summary = tmp / "output", tmp / "summary"
            output.touch()
            summary.touch()
            env = {**os.environ, "PATH": f"{tmp}:{os.environ['PATH']}",
                   "FAKE_STATE": str(state), "GITHUB_OUTPUT": str(output),
                   "GITHUB_STEP_SUMMARY": str(summary), "GH_REPO": "o/r",
                   "GITHUB_SERVER_URL": "https://github.com", "GITHUB_REPOSITORY": "o/r",
                   "SHA": "abc", "LAST_TAG": LAST_TAG, "TAG": "media-writer-v0.26.3",
                   "DRY_RUN": dry_run}
            done = subprocess.run(["bash", "-e", "-c", step_script("gate")], cwd=ROOT,
                                  env=env, capture_output=True, text=True)
            self.log = done.stdout + done.stderr + summary.read_text()
            return done.returncode, output.read_text().strip(), json.loads(state.read_text())["dispatched"]

    def assert_retried(self, result):
        code, output, dispatched = result
        self.assertEqual((code, output), (0, "go=false"), self.log)
        self.assertEqual(dispatched, [["release.yml", "--ref", LAST_TAG, "-f", "dry_run=false",
                                       "-f", "version=0.26.2"]])

    def assert_stopped(self, result):
        code, output, dispatched = result
        self.assertEqual((code, output, dispatched), (1, "", []), self.log)

    def test_cancelled_release_is_started_again(self):
        self.assert_retried(self.gate([run(1, "cancelled")]))
        self.assertIn("/actions/runs/999", self.log)

    def test_release_that_never_started_is_started(self):
        self.assert_retried(self.gate([]))

    def test_second_failed_run_stops(self):
        self.assert_stopped(self.gate([run(2, "failure"), run(1, "cancelled")]))
        self.assertIn("gh run rerun 2 --failed -R o/r", self.log)

    def test_rerun_by_hand_counts_as_the_retry(self):
        self.assert_stopped(self.gate([run(1, "failure", attempt=2)]))

    def test_running_release_waits(self):
        code, output, dispatched = self.gate([run(1, "", status="in_progress")])
        self.assertEqual((code, output, dispatched), (0, "go=false", []), self.log)

    def test_dry_run_starts_nothing(self):
        code, output, dispatched = self.gate([run(1, "cancelled")], dry_run="true")
        self.assertEqual((code, output, dispatched), (0, "go=false", []), self.log)

    def test_removed_release_is_not_published_again(self):
        self.assert_stopped(self.gate([run(1, "success")]))

    def test_api_error_starts_nothing(self):
        self.assert_stopped(self.gate([run(1, "cancelled")], release_error="HTTP 502"))

    def test_published_release_passes(self):
        code, output, dispatched = self.gate([run(1, "success")], release_error="")
        self.assertEqual((code, output, dispatched), (0, "go=true", []), self.log)


if __name__ == "__main__":
    unittest.main()
