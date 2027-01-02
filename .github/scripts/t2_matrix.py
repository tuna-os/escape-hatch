#!/usr/bin/env python3
"""Write the T2 migration jobs from the Bootables catalog (#1163). A prototype.

It gates nothing: no recommendation reads its output. It covers one entry and
one path of ADR 0003. The job exists when the catalog has the entry. The
`gating` records of tuna-os/bootables are claims from real hardware, so they do
not choose what a VM runs.

Usage: t2_matrix.py CATALOG.json [RESULTS.json]
       t2_matrix.py cost JOBS.json
       t2_matrix.py record JOB_DIGEST DIGEST_BEFORE DIGEST_AFTER E2E_RESULT FLAKE JOBS.json EVIDENCE_DIR MANIFEST.json

A result is {listing, startingOS, path, digest, passed, finishedAt}, from a VM.
It is not evidence from real hardware. `record` prints a list of one result, or
nothing when the run says nothing about the image (see `verdict`). JOBS.json is
the job list of the run from the GitHub API. `cost` prints what the completed
jobs of that list took. EVIDENCE_DIR is the evidence
artifact of the E2E job. MANIFEST.json is the raw manifest of the job digest.
"""

import json
import math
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
# `bootc status` of the guest after its first boot, written by run-e2e.sh.
BOOTED_IMAGE = "booted-image.json"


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
    failure counts only when the harness step failed, without a known flake,
    and its result ledger has a product failure. An untyped failure (domain
    "runner") does not name its cause, so it gives no result.
    """
    harness = [step["conclusion"] for job in jobs["jobs"] for step in job.get("steps") or []
               if step["name"].startswith(HARNESS_STEP)]
    if flake or harness != [e2e_result]:
        return None
    if e2e_result == "success":
        return True
    if e2e_result != "failure":
        return None
    product = any(row.get("kind") == "failure" and row.get("domain") == "product" for row in ledger)
    return False if product else None


def read_run_file(evidence_dir, name):
    """A file of the run that the evidence names."""
    current = (Path(evidence_dir) / "run-e2e.current").read_text(encoding="utf-8")
    run_id = dict(line.split("=", 1) for line in current.splitlines() if "=" in line)["run_id"]
    return (Path(evidence_dir) / run_id / name).read_text(encoding="utf-8")


def read_ledger(evidence_dir):
    """The result rows of the run that the evidence names, or none."""
    try:
        text = read_run_file(evidence_dir, "results.jsonl")
        return [json.loads(line) for line in text.splitlines()]
    except (OSError, KeyError, ValueError):
        return []


def read_booted_digest(evidence_dir):
    """The digest of the image that the guest booted, or None."""
    try:
        status = json.loads(read_run_file(evidence_dir, BOOTED_IMAGE))
        return status["status"]["booted"]["image"]["imageDigest"]
    except (OSError, KeyError, TypeError, ValueError):
        return None


def amd64_children(manifest):
    """The linux/amd64 digests of an image index. A single manifest has none."""
    return [child["digest"] for child in (manifest or {}).get("manifests", [])
            if child.get("platform") == {"os": "linux", "architecture": "amd64"}]


def record(digest, before, after, passed, now, booted=None, manifest=None):
    """The result list of one run, if it is a result for the job digest.

    The VM pulls the image by its tag, and the tag can move during the run. A
    pass counts when the guest booted the job digest, or its linux/amd64 child
    when the job digest is an index. A failed guest may never have booted, so a
    failure counts only when the tag was the job digest before and after.
    """
    if not digest:
        raise ValueError("the job has no digest")
    if passed and booted not in [digest, *amd64_children(manifest)]:
        raise ValueError(f"the guest did not boot the job digest {digest}: booted {booted!r}, "
                         f"tag before {before!r}, after {after!r}")
    if not passed and (before != digest or after != digest):
        raise ValueError(f"the image is not the job digest {digest}: before {before!r}, after {after!r}")
    return [{"listing": LISTING, "startingOS": STARTING_OS, "path": PATH,
             "digest": digest, "passed": passed, "finishedAt": now.isoformat()}]


def cost(jobs):
    """The time of the completed jobs of a run. A job still running is skipped.

    Billed minutes round up per job, as GitHub bills. The pilot sizes the
    matrix from this. It is VM evidence, and it gates nothing.
    """
    rows, starts, ends = [], [], []
    for job in jobs["jobs"]:
        if not job.get("started_at") or not job.get("completed_at"):
            continue
        start = datetime.fromisoformat(job["started_at"])
        end = datetime.fromisoformat(job["completed_at"])
        starts.append(start)
        ends.append(end)
        rows.append({"name": job["name"], "conclusion": job.get("conclusion"),
                     "minutes": (end - start).total_seconds() / 60})
    return {"gating": False, "evidence": "vm", "jobs": rows,
            "job_minutes": sum(r["minutes"] for r in rows),
            "billed_minutes": sum(math.ceil(r["minutes"]) for r in rows),
            "wall_clock_minutes": (max(ends) - min(starts)).total_seconds() / 60 if rows else 0}


if __name__ == "__main__":
    if sys.argv[1] == "cost":
        print(json.dumps(cost(json.loads(Path(sys.argv[2]).read_text(encoding="utf-8"))), indent=2))
        sys.exit()
    if sys.argv[1] == "record":
        digest, before, after, e2e_result, flake, jobs, evidence_dir, manifest = sys.argv[2:]
        passed = verdict(e2e_result, json.loads(Path(jobs).read_text(encoding="utf-8")), flake,
                         read_ledger(evidence_dir))
        if passed is None:
            print("The run says nothing about the image: no result.", file=sys.stderr)
        else:
            records = record(digest, before, after, passed, datetime.now(timezone.utc),
                             read_booted_digest(evidence_dir),
                             json.loads(Path(manifest).read_text(encoding="utf-8")))
            print(json.dumps(records, indent=2))
        sys.exit()
    catalog, *results = [json.loads(Path(p).read_text(encoding="utf-8")) for p in sys.argv[1:]]
    print(json.dumps(matrix(catalog, results[0] if results else [], datetime.now(timezone.utc)), indent=2))
