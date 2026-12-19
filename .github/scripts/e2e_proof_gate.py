#!/usr/bin/env python3
"""Block merge of a PR that offers a flow before its named E2E run passed.

A PR needs proof when it carries the `e2e-proof-required` or `needs-e2e`
label, when its body says "not proven", or when it changes a file in
PROOF_FILES. Proof is a line `E2E proof: <run url>` in the PR body, naming a
run of this repository whose conclusion is `success`.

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
PROOF_RE = re.compile(
    r"^\s*E2E proof:\s*https://github\.com/([\w.-]+/[\w.-]+)/actions/runs/(\d+)",
    re.IGNORECASE | re.MULTILINE,
)


def reasons(labels, body, files):
    out = [f"label `{l}`" for l in sorted(LABELS & set(labels))]
    if re.search(r"not\s+proven", body or "", re.IGNORECASE):
        out.append('the body says "not proven"')
    out += [f"it changes `{f}`" for f in sorted(PROOF_FILES & set(files))]
    return out


def proof_runs(body, repo):
    return [m.group(2) for m in PROOF_RE.finditer(body or "") if m.group(1).lower() == repo.lower()]


def run_conclusion(repo, run_id):
    r = subprocess.run(
        ["gh", "api", f"repos/{repo}/actions/runs/{run_id}", "--jq", ".conclusion"],
        capture_output=True, text=True,
    )
    return r.stdout.strip() if r.returncode == 0 else ""


def check(labels, body, files, repo, conclusion=run_conclusion):
    """Return (ok, message)."""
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
    bad = [f"{r}: {conclusion(repo, r) or 'unknown'}" for r in runs if conclusion(repo, r) != "success"]
    if bad:
        return False, "E2E proof run has not passed: " + ", ".join(bad)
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
