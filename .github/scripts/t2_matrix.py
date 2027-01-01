#!/usr/bin/env python3
"""Write the T2 migration jobs from the Bootables catalog (#1163). A prototype.

It gates nothing: no recommendation reads its output. It covers one entry and
one path of ADR 0003. The job exists when the catalog has the entry. The
`gating` records of tuna-os/bootables are claims from real hardware, so they do
not choose what a VM runs.

Usage: t2_matrix.py CATALOG.json [RESULTS.json]
       t2_matrix.py record JOB_DIGEST DIGEST_BEFORE DIGEST_AFTER E2E_RESULT FLAKE JOBS.json EVIDENCE_DIR

A result is {listing, startingOS, path, digest, passed, finishedAt}, from a VM.
It is not evidence from real hardware. `record` prints a list of one result, or
nothing when the run says nothing about the image (see `verdict`). JOBS.json is
the job list of the run from the GitHub API. EVIDENCE_DIR is the evidence
artifact of the E2E job.
"""

import json
import re
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

LISTING, STARTING_OS, PATH = "tuna-os/bonito-gnome", "windows", "keep"
# Not a measured value. The pilot sets the cadence.
MAX_AGE = timedelta(days=7)
# CHECK_MAX_AGE_DAYS in scripts/bootables.py of tuna-os/bootables.
CHECK_MAX_AGE_DAYS = 2
# The start of the name of the windows-e2e-hosted.yml step that runs the harness.
HARNESS_STEP = "Run the E2E"
# The assertion run-e2e.sh records when Windows has staged the handoff. Before
# it, nothing has used the image.
HANDOFF = "layer-windows-oem"
# The starts of untyped run-e2e.sh failures after the handoff that come from the
# host, the harness or the Windows fixture. A run with one says nothing.
NOT_THE_IMAGE = (
    "Runner disk is FULL",
    "Windows OEM setup failed",
    "QEMU PTY not found",
    "Could not read serial output",
    "Could not persist observed firstboot phase",
    "Could not read wootc BCD GUID",
    "BCD bootsequence was not set",
    "No-BitLocker case:",
)
# The row wootc_report_abort writes when the harness script itself stops.
ABORT = re.compile(r"\(exit \d+\) during: ")


def confirmed_digest(check, now):
    """The digest from a check that passed recently, else None.

    Bootables publishes a null check for a listing with no result, and keeps an
    old check when there is no new one.
    """
    if not check or not check.get("ok"):
        return None
    try:
        checked = date.fromisoformat(str(check.get("checkedAt"))[:10])
    except ValueError:
        return None
    return check.get("digest") if (now.date() - checked).days <= CHECK_MAX_AGE_DAYS else None


def evidence(job, results, now):
    cell = ("listing", "startingOS", "path")
    runs = [r for r in results if all(r[k] == job[k] for k in cell)]
    if not job["digest"]:
        return "digest-unknown"
    if not runs:
        return "missing"
    runs = [r for r in runs if r["digest"] == job["digest"]]
    if not runs:
        return "digest-changed"
    newest = max(runs, key=lambda r: datetime.fromisoformat(r["finishedAt"]))
    if newest["passed"] is not True:
        return "failed"
    age = now - datetime.fromisoformat(newest["finishedAt"])
    return "current" if timedelta() <= age <= MAX_AGE else "stale"


def matrix(catalog, results, now):
    jobs = []
    for entry in catalog["entries"]:
        listing = f"{entry['owner']}/{entry['id']}"
        if listing != LISTING:
            continue
        job = {"listing": listing, "startingOS": STARTING_OS, "path": PATH,
               "digest": confirmed_digest(entry.get("check"), now)}
        jobs.append({**job, "evidence": evidence(job, results, now)})
    return {"gating": False, "jobs": jobs}


def verdict(e2e_result, jobs, flake, ledger):
    """True or False for the image, or None when the run says nothing about it.

    A job also fails for a native build, a download, KVM or an upload, so a
    failure counts only when the harness step failed, without a known flake.
    In its result ledger a product failure counts. An untyped failure (domain
    "runner", for example "did not boot") counts only after the handoff, with
    no infrastructure failure, and when it is not one of NOT_THE_IMAGE or a
    crash of the harness.
    """
    harness = [step["conclusion"] for job in jobs["jobs"] for step in job.get("steps") or []
               if step["name"].startswith(HARNESS_STEP)]
    if flake or harness != [e2e_result]:
        return None
    if e2e_result == "success":
        return True
    if e2e_result != "failure":
        return None
    failures = [row for row in ledger if row.get("kind") == "failure"]
    if any(row["domain"] == "product" for row in failures):
        return False
    handoff = any(row.get("kind") == "assertion" and row.get("assertionId") == HANDOFF for row in ledger)
    messages = [row.get("message", "") for row in failures]
    if (not handoff or any(row["domain"] != "runner" for row in failures)
            or any(message.startswith(NOT_THE_IMAGE) for message in messages)
            or all(ABORT.search(message) for message in messages)):
        return None
    return False


def read_ledger(evidence_dir):
    """The result rows of the run that the evidence names, or none."""
    try:
        current = (Path(evidence_dir) / "run-e2e.current").read_text(encoding="utf-8")
        run_id = dict(line.split("=", 1) for line in current.splitlines() if "=" in line)["run_id"]
        text = (Path(evidence_dir) / run_id / "results.jsonl").read_text(encoding="utf-8")
        return [json.loads(line) for line in text.splitlines()]
    except (OSError, KeyError, ValueError):
        return []


def record(digest, before, after, passed, now):
    """The result list of one run, if the image was the job digest throughout.

    The VM pulls the image by its tag, so the tag must not move during the run.
    """
    if not digest:
        raise ValueError("the job has no digest")
    if before != digest or after != digest:
        raise ValueError(f"the image is not the job digest {digest}: before {before!r}, after {after!r}")
    return [{"listing": LISTING, "startingOS": STARTING_OS, "path": PATH,
             "digest": digest, "passed": passed, "finishedAt": now.isoformat()}]


if __name__ == "__main__":
    if sys.argv[1] == "record":
        digest, before, after, e2e_result, flake, jobs, evidence_dir = sys.argv[2:]
        passed = verdict(e2e_result, json.loads(Path(jobs).read_text(encoding="utf-8")), flake,
                         read_ledger(evidence_dir))
        if passed is None:
            print("The run says nothing about the image: no result.", file=sys.stderr)
        else:
            print(json.dumps(record(digest, before, after, passed, datetime.now(timezone.utc)), indent=2))
        sys.exit()
    catalog, *results = [json.loads(Path(p).read_text(encoding="utf-8")) for p in sys.argv[1:]]
    print(json.dumps(matrix(catalog, results[0] if results else [], datetime.now(timezone.utc)), indent=2))
