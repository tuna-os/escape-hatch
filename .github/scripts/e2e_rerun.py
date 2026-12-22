#!/usr/bin/env python3
"""The rerun policy of the Windows GUI E2E workflow (tuna-os/ci#33).

  rerun   rerun a completed red run once, only when every failed job is
          classified as an infrastructure failure or a quarantined flake
  guard   fail when this dispatch repeats a deterministic red: same commit and
          same inputs, with no new information to gain

Both read job and step results from GitHub, never a log or an artifact.
"""

import argparse
import datetime as dt
import json
import os
import re
import subprocess
import sys
from pathlib import Path

WORKFLOW = "windows-e2e-gui.yml"
GUARD_JOB = "dispatch-guard"
# run-e2e.sh note_flake writes the verdict. windows-e2e-hosted.yml runs the
# step with this prefix and the verdict only when the harness wrote it.
INFRA_VERDICTS = {"qga-channel-lost", "serial-feed-lost"}
STEP_PREFIX = "Infrastructure failure - "
RED = {"failure", "timed_out"}
FIELDS = {"job", "repo", "issue", "expires"}
QUARANTINE = Path(__file__).resolve().parents[1] / "flaky-jobs.yml"


def load_quarantine(path=QUARANTINE):
    """Read the list: YAML in JSON syntax, so that no YAML package is needed."""
    entries = json.loads(re.sub(r"(?m)^\s*#.*$", "", path.read_text()))["quarantine"]
    for entry in entries:
        if set(entry) != FIELDS or not all(isinstance(v, str) and v for v in entry.values()):
            raise ValueError(f"an entry needs exactly {sorted(FIELDS)}: {entry}")
        if not re.fullmatch(r"[\w.-]+/[\w.-]+#\d+", entry["issue"]):
            raise ValueError(f"issue must be owner/repo#number: {entry}")
        dt.date.fromisoformat(entry["expires"])
    return entries


def cause(job, entries, repo, today):
    """Why a failed job may run again, or None for a deterministic red."""
    for step in job.get("steps") or []:
        verdict = step["name"].removeprefix(STEP_PREFIX)
        if step["name"].startswith(STEP_PREFIX) and verdict in INFRA_VERDICTS and step["conclusion"] == "success":
            return verdict
    for entry in entries:
        if (entry["job"], entry["repo"]) == (job["name"], repo):
            if dt.date.fromisoformat(entry["expires"]) >= today:
                return f"quarantined flake, {entry['issue']}"
            print(f"::warning::expired quarantine entry for {entry['job']} ({entry['issue']}): remove or renew it")
    return None


def classify(jobs, entries, repo, today):
    """(may run again, one line per failed job). Every failed job needs a cause."""
    causes = [(job["name"], cause(job, entries, repo, today)) for job in jobs if job["conclusion"] in RED]
    lines = [f"{name}: {why or 'deterministic (no known cause)'}" for name, why in causes]
    return bool(causes) and all(why for _, why in causes), lines


def rerun_once(api, run_id, entries, repo, today):
    run = api.run(run_id)
    if run["status"] != "completed" or run["conclusion"] not in RED or run["run_attempt"] != 1:
        print(f"Run {run_id} is not a first red attempt: no rerun.")
        return
    transient, lines = classify(api.jobs(run), entries, repo, today)
    print("\n".join(lines))
    if not transient:
        print("Not an infrastructure failure: no rerun without a new commit.")
        return
    # All jobs, not only the failed ones: the native package jobs share keys
    # and artifact names that belong to one attempt.
    api.rerun(run_id)
    print(f"Rerun of {run_id} started. It is the only automatic one.")


def blocking_run(api, run_id, entries, repo, today):
    """The deterministic red that this dispatch would repeat, or None."""
    this = api.run(run_id)
    for run in api.runs_of_sha(this["head_sha"]):  # newest first
        # run-name holds the inputs, so an equal title means equal inputs.
        if run["id"] == run_id or run["status"] != "completed" or run["display_title"] != this["display_title"]:
            continue
        if run["conclusion"] == "success":
            return None
        if run["conclusion"] not in RED:
            continue  # cancelled: no verdict
        jobs = api.jobs(run)
        if any(job["name"] == GUARD_JOB and job["conclusion"] in RED for job in jobs):
            continue  # the guard stopped it: nothing was tested
        transient, lines = classify(jobs, entries, repo, today)
        print("\n".join(lines))
        return None if transient else run
    return None


class GitHub:
    def __init__(self, repo):
        self.base = f"repos/{repo}/actions"

    def api(self, path, *options):
        return subprocess.check_output(["gh", "api", *options, f"{self.base}/{path}"], timeout=120)

    def run(self, run_id):
        return json.loads(self.api(f"runs/{run_id}"))

    def runs_of_sha(self, sha):
        return json.loads(self.api(f"workflows/{WORKFLOW}/runs?head_sha={sha}&per_page=100"))["workflow_runs"]

    def jobs(self, run):
        path = f"runs/{run['id']}/attempts/{run['run_attempt']}/jobs?per_page=100"
        return json.loads(self.api(path))["jobs"]

    def rerun(self, run_id):
        self.api(f"runs/{run_id}/rerun", "--method", "POST")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=["rerun", "guard"])
    parser.add_argument("run_id", type=int)
    args = parser.parse_args()
    repo = os.environ["GITHUB_REPOSITORY"]
    policy = (GitHub(repo), args.run_id, load_quarantine(), repo, dt.datetime.now(dt.timezone.utc).date())
    if args.command == "rerun":
        rerun_once(*policy)
        return
    red = blocking_run(*policy)
    if red:
        sys.exit(f"::error::{red['html_url']} already failed with this commit and these inputs, "
                 "and the failure is not an infrastructure one. Push a fix first.")


if __name__ == "__main__":
    main()
