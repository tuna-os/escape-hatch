#!/usr/bin/env python3
"""Write the T2 migration jobs from the Bootables catalog (#1163). A prototype.

It gates nothing: no recommendation reads its output. It covers one entry and
one path of ADR 0003. A job exists only when the catalog has a gating record for
it. Usage: t2_matrix.py CATALOG.json [RESULTS.json]

A result is {listing, startingOS, path, digest, passed, finishedAt}, from a VM.
It is not evidence from real hardware.
"""

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

LISTING, STARTING_OS, PATH = "tuna-os/bonito-gnome", "windows", "keep"
# Not a measured value. The pilot sets the cadence.
MAX_AGE = timedelta(days=7)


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
        # The VMs are amd64. Records that differ only by hardware share a job.
        wanted = any((r["startingOS"], r["path"], r["architecture"]) == (STARTING_OS, PATH, "amd64")
                     for r in entry["gating"])
        if listing != LISTING or not wanted:
            continue
        check = entry.get("check", {})
        job = {"listing": listing, "startingOS": STARTING_OS, "path": PATH,
               "digest": check.get("digest") if check.get("ok") else None}
        jobs.append({**job, "evidence": evidence(job, results, now)})
    return {"gating": False, "jobs": jobs}


if __name__ == "__main__":
    catalog, *results = [json.loads(Path(p).read_text(encoding="utf-8")) for p in sys.argv[1:]]
    print(json.dumps(matrix(catalog, results[0] if results else [], datetime.now(timezone.utc)), indent=2))
