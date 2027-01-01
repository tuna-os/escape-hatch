#!/usr/bin/env python3
"""Block merge of a PR that offers a flow before its named E2E run passed.

A PR needs proof when it carries the `e2e-proof-required` or `needs-e2e`
label, when its body states in plain prose that the flow is not proven (text
inside `code spans`, fenced code blocks and "double quotes" is ignored, so a
PR may quote the phrase), or when it changes a file in
PROOF_FILES. Proof is a line `E2E proof: <run url>` in the PR body, naming a
completed, successful run of this repository's E2E workflow (see
E2E_WORKFLOWS), started by a schedule or manual dispatch.

Inputs (environment): PR_LABELS (JSON list), PR_BODY, PR_FILES (one path per
line), GITHUB_REPOSITORY, GH_TOKEN (to look the run up with `gh`).
"""
import json
import os
import re
import subprocess
import sys

LABELS = {"e2e-proof-required", "needs-e2e"}
PROOF_FILES = {
    "windows/app/install_policy.go",
    "windows/app/native_install_plan.go",
}
# Workflow files whose runs count as E2E proof, and the events that may start them.
E2E_WORKFLOWS = {
    ".github/workflows/windows-e2e-nightly.yml",
    ".github/workflows/windows-e2e-matrix.yml",
    ".github/workflows/windows-e2e-kvm.yml",
    ".github/workflows/windows-e2e-gui.yml",
    ".github/workflows/bootc-migrate-e2e-tests.yml",
    ".github/workflows/bootc-migrate-e2e-single.yml",
    ".github/workflows/helper.yml",
}
# Workflows that prove a flow only when an optional job ran: the start of that
# job's name. A green run that skipped it proves nothing.
PROOF_JOBS = {".github/workflows/helper.yml": "install proof ("}
E2E_EVENTS = {"schedule", "workflow_dispatch"}
PROOF_RE = re.compile(
    r"^\s*E2E proof:\s*https://github\.com/([\w.-]+/[\w.-]+)/actions/runs/(\d+)",
    re.IGNORECASE | re.MULTILINE,
)


QUOTED_RE = re.compile(r"```.*?```|`[^`\n]*`|\"[^\"\n]*\"", re.DOTALL)


def reasons(labels, body, files):
    out = [f"label `{l}`" for l in sorted(LABELS & set(labels))]
    if re.search(r"not\s+proven", QUOTED_RE.sub(" ", body or ""), re.IGNORECASE):
        out.append('the body says "not proven"')
    out += [f"it changes `{f}`" for f in sorted(PROOF_FILES & set(files))]
    return out


def proof_runs(body, repo):
    return list(dict.fromkeys(
        m.group(2) for m in PROOF_RE.finditer(body or "") if m.group(1).lower() == repo.lower()
    ))


def run_info(repo, run_id):
    """Return the run's facts as a dict, or {} when it cannot be read."""
    r = subprocess.run(
        ["gh", "api", f"repos/{repo}/actions/runs/{run_id}"],
        capture_output=True, text=True,
    )
    if r.returncode != 0:
        return {}
    try:
        info = json.loads(r.stdout)
    except ValueError:
        return {}
    if workflow(info) in PROOF_JOBS:
        info["passed_jobs"] = passed_jobs(repo, run_id)
    return info


def workflow(info):
    return (info.get("path") or "").split("@")[0]


def passed_jobs(repo, run_id):
    """Return the names of the run's successful jobs."""
    r = subprocess.run(
        ["gh", "api", f"repos/{repo}/actions/runs/{run_id}/jobs?per_page=100",
         "--jq", '.jobs[] | select(.conclusion == "success") | .name'],
        capture_output=True, text=True,
    )
    return r.stdout.splitlines() if r.returncode == 0 else []


def run_problem(info):
    """Return why a run is not valid proof, or "" when it is."""
    if not info:
        return "unknown"
    path = workflow(info)
    if path not in E2E_WORKFLOWS:
        return f"not an E2E workflow ({path or 'unknown'})"
    if info.get("event") not in E2E_EVENTS:
        return f"event `{info.get('event')}` is not one of {', '.join(sorted(E2E_EVENTS))}"
    if info.get("status") != "completed":
        return f"status {info.get('status') or 'unknown'}"
    if info.get("conclusion") != "success":
        return f"conclusion {info.get('conclusion') or 'unknown'}"
    job = PROOF_JOBS.get(path)
    if job and not any(n.startswith(job) for n in info.get("passed_jobs", [])):
        return f"no passed `{job}...)` job"
    return ""


def check(labels, body, files, repo, lookup=run_info):
    """Return (ok, message).

    Limit: proof is not tied to the PR head commit. Nightly and dispatch
    runs usually test main or a named ref, so the reviewer must confirm the
    named run covers the change.
    """
    why = reasons(labels, body, files)
    if not why:
        return True, "No E2E proof required."
    runs = proof_runs(body, repo)
    if not runs:
        return False, (
            "E2E proof required (" + "; ".join(why) + "). Add a line "
            f"`E2E proof: https://github.com/{repo}/actions/runs/<id>` to the PR "
            "body once the named run has passed."
        )
    problems = {r: run_problem(lookup(repo, r)) for r in runs}
    bad = [f"{r}: {p}" for r, p in problems.items() if p]
    if bad:
        return False, "E2E proof run is not valid proof: " + ", ".join(bad)
    return True, "E2E proof run passed: " + ", ".join(runs)


def main():
    ok, msg = check(
        json.loads(os.environ.get("PR_LABELS") or "[]"),
        os.environ.get("PR_BODY", ""),
        [f for f in os.environ.get("PR_FILES", "").splitlines() if f],
        os.environ["GITHUB_REPOSITORY"],
    )
    print(msg)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
