#!/usr/bin/env python3
"""Start strict runs for targets whose live overlay has a newer installer.

A qualification receipt names the installer that was tested. When tunaOS
rebuilds a live overlay with another installer, that receipt no longer speaks
for the overlay. This script finds such targets and dispatches
iso-builder-ci.yml with the strict inputs, one target per run. It qualifies
nothing: only a run that passes emits an attested receipt, and tunaOS checks
that receipt before it counts.

A target is considered when the catalog snapshot has a receipt of its own for
it; an NVIDIA target that inherits its sibling's receipt follows the sibling.

A receipt names the bundle digest of a GNOME installer and the Flatpak commit of
the others (parse_installer_receipt in prepare-browser-selftest.py), so it is
compared with both labels of the overlay. An overlay without the pin label was
built before tunaOS recorded pins; it waits for its rebuild.

A run starts only when all of this holds:
- the overlay's installer is not the installer of the target's newest receipt;
- the overlay fits the image its tag names now, else tacklebox refuses it;
- no strict run of the target is queued or running, or has passed since the
  overlay was built;
- fewer than ATTEMPTS strict runs of it have failed since then. After that a
  person has to look, and the log says so.

The newest overlay goes first. At most CAP strict runs are active at a time,
CAP_SELF_HOSTED of them on karnataka. A dispatched run whose title does not
name its target (started by hand before run-name existed) could be of any
target, so nothing starts beside one.

Usage: start-strict-runs.py --receipts DIR [--dry-run]
  DIR is tunaOS's iso-qualification/receipts.
Needs skopeo, gh, GITHUB_REPOSITORY and GH_TOKEN with actions: write.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = "iso-builder-ci.yml"
CAP = 3
CAP_SELF_HOSTED = 1
ATTEMPTS = 2
# Must equal run-name in iso-builder-ci.yml; a test compares them.
TITLE = "strict both "
BASE_DIGEST = "org.tunaos.live-overlay.base-digest"
INSTALLER = "org.tunaos.live-overlay.installer"
INSTALLER_PIN = "org.tunaos.live-overlay.installer-pin"


def output(*command: str) -> str:
    return subprocess.run(command, check=True, capture_output=True, text=True).stdout


def parse_time(value: str) -> datetime:
    # skopeo prints nanoseconds; seconds are enough here.
    return datetime.fromisoformat(value[:19] + "+00:00")


def candidates(snapshot: dict, editions: list[dict], receipts: list[dict]) -> list[dict]:
    """Targets with a receipt of their own that a strict run can test."""
    slugs = {e["ref"]: e["slug"] for e in editions
             if e.get("qualify") is True and e.get("platform") == "linux/amd64" and "/" not in e["ref"]}
    newest: dict[str, dict] = {}
    for receipt in receipts:
        image = receipt["target"]["image"]
        if image not in newest or receipt["qualifiedAt"] > newest[image]["qualifiedAt"]:
            newest[image] = receipt
    found = []
    for entry in snapshot["targets"]:
        target, image = entry["target"], entry["publication"]["ref"]
        slug = slugs.get(f"{target['variant']}:{target['flavor']}")
        if (target["platform"] != "linux/amd64" or not entry["qualification"].get("receiptDigest")
                or entry["qualification"].get("inheritedFrom") or not entry["availability"]["available"]
                or slug is None or image not in newest):
            continue
        found.append({"slug": slug, "image": image, "tested": newest[image]["inputs"]["installer"],
                      "runner": "github" if target["flavor"].split("-")[0] == "gnome" else "karnataka-gpu"})
    return found


def read_overlay(image: str) -> dict:
    """The published linux/amd64 overlay of `image`, and whether it fits the image."""
    repository, tag = image.rsplit(":", 1)
    namespace, name = repository.rsplit("/", 1)
    overlay = f"docker://{namespace}/live-overlay:{name}-{tag}"
    config = json.loads(output("skopeo", "inspect", "--config", "--override-os", "linux",
                               "--override-arch", "amd64", overlay))
    labels = config["config"].get("Labels") or {}
    index = json.loads(output("skopeo", "inspect", "--raw", f"docker://{image}"))
    return {
        "installers": {"sha256:" + labels.get(INSTALLER, "").rpartition("@")[2],
                       labels.get(INSTALLER_PIN, "").rpartition("@")[2]},
        "pinned": INSTALLER_PIN in labels,
        "created": parse_time(config["created"]),
        "fits": labels.get(BASE_DIGEST) in {m["digest"] for m in index.get("manifests", [])},
    }


def choose(targets: list[dict], runs: list[dict]) -> tuple[list[dict], list[str]]:
    """(targets to start now, one line per target or reason not to)."""
    active = [run for run in runs if run["status"] != "completed"]
    if any(not run["display_title"].startswith(("strict ", "dispatch ")) for run in active):
        return [], ["A dispatched run without a target in its title is active; nothing starts beside it."]
    strict = [run for run in runs if run["display_title"].startswith(TITLE)]
    busy = {run["display_title"].removeprefix(TITLE) for run in strict if run["status"] != "completed"}
    runners = {target["slug"]: target["runner"] for target in targets}
    free = CAP - len(busy)
    free_self_hosted = CAP_SELF_HOSTED - sum(runners.get(slug) == "karnataka-gpu" for slug in busy)

    chosen, notes = [], []
    for target in sorted(targets, key=lambda t: t["created"], reverse=True):
        slug = target["slug"]
        since = [run["conclusion"] for run in strict
                 if run["display_title"] == TITLE + slug and run["status"] == "completed"
                 and run["head_branch"] == "main"  # only main emits a receipt
                 and parse_time(run["created_at"]) > target["created"]]
        failed = sum(conclusion in ("failure", "timed_out") for conclusion in since)
        if target["tested"] in target["installers"]:
            continue
        if not target["pinned"]:
            notes.append(f"{slug}: waits, its overlay was built before installer pins were recorded")
        elif not target["fits"]:
            notes.append(f"{slug}: waits, the overlay does not fit the image its tag names now")
        elif slug in busy:
            notes.append(f"{slug}: a strict run is queued or running")
        elif "success" in since:
            notes.append(f"{slug}: passed; its receipt waits for the import in tunaOS")
        elif failed >= ATTEMPTS:
            notes.append(f"::warning::{slug}: {failed} strict runs failed on this overlay; a person has to look")
        elif free < 1 or (target["runner"] == "karnataka-gpu" and free_self_hosted < 1):
            notes.append(f"{slug}: needs a strict run, waits for a free slot")
        else:
            chosen.append(target)
            notes.append(f"{slug}: strict run on {target['runner']}")
            free -= 1
            free_self_hosted -= target["runner"] == "karnataka-gpu"
    return chosen, notes


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--receipts", type=Path, required=True)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    repository = os.environ["GITHUB_REPOSITORY"]

    receipts = [json.loads(path.read_text(encoding="utf-8")) for path in sorted(args.receipts.glob("*.json"))]
    snapshot = json.loads((ROOT / "app/public/catalog-snapshot.json").read_text(encoding="utf-8"))
    editions = json.loads((ROOT / "e2e/editions.json").read_text(encoding="utf-8"))
    considered = candidates(snapshot, editions, receipts)
    targets, unread = [], 0
    for target in considered:
        try:
            targets.append(target | read_overlay(target["image"]))
        except (subprocess.CalledProcessError, KeyError, ValueError) as error:
            unread += 1
            print(f"::warning::{target['slug']}: cannot read its live overlay: "
                  f"{getattr(error, 'stderr', None) or error}".replace("\n", " "))
    if not targets:
        print(f"::error::none of {len(considered)} live overlays could be read")
        return 1

    # Newest first; one page reaches back much further than the cap needs.
    runs = json.loads(output("gh", "api", f"repos/{repository}/actions/workflows/{WORKFLOW}/runs"
                             "?event=workflow_dispatch&per_page=100"))["workflow_runs"]
    chosen, notes = choose(targets, runs)
    print("\n".join(notes) or "Every receipt covers the installer of its live overlay.")
    print(f"{len(considered)} targets with a receipt, {unread} unread, {len(chosen)} to start")
    for target in chosen:
        command = ["gh", "workflow", "run", WORKFLOW, "--repo", repository, "--ref", "main",
                   "-f", f"only={target['slug']}", "-f", f"runner={target['runner']}",
                   "-f", "run_full=true", "-f", "retain_iso_artifact=true",
                   # tunaOS cannot import a receipt whose ISO artifact is gone.
                   "-f", "retain_iso_artifact_days=14",
                   "-f", "strict_roundtrip_test=true", "-f", "strict_install_mode=both",
                   "-f", "diagnostic_unqualified=false"]
        if args.dry_run:
            print("would run: " + " ".join(command))
        else:
            subprocess.run(command, check=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
