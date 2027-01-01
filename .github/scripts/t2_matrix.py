#!/usr/bin/env python3
"""Write the T2 migration jobs from the Bootables catalog (#1163). A prototype.

It gates nothing: no recommendation reads its output. It covers one entry and
one path of ADR 0003. The job exists when the catalog has the entry. The
`gating` records of tuna-os/bootables are claims from real hardware, so they do
not choose what a VM runs.

Usage: t2_matrix.py CATALOG.json [RESULTS.json]
       t2_matrix.py record JOB_DIGEST DIGEST_BEFORE DIGEST_AFTER true|false

A result is {listing, startingOS, path, digest, passed, finishedAt}, from a VM.
It is not evidence from real hardware. `record` prints a list of one result.
"""

import json
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

LISTING, STARTING_OS, PATH = "tuna-os/bonito-gnome", "windows", "keep"
# Not a measured value. The pilot sets the cadence.
MAX_AGE = timedelta(days=7)
# CHECK_MAX_AGE_DAYS in scripts/bootables.py of tuna-os/bootables.
CHECK_MAX_AGE_DAYS = 2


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
        digest, before, after, passed = sys.argv[2:]
        outcome = {"true": True, "false": False}[passed]
        print(json.dumps(record(digest, before, after, outcome, datetime.now(timezone.utc)), indent=2))
        sys.exit()
    catalog, *results = [json.loads(Path(p).read_text(encoding="utf-8")) for p in sys.argv[1:]]
    print(json.dumps(matrix(catalog, results[0] if results else [], datetime.now(timezone.utc)), indent=2))
