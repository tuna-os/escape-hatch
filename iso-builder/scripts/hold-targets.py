#!/usr/bin/env python3
"""Hold the targets of scripts/held-targets.json in a catalog snapshot.

A held target has no download on iso.tunaos.org: its live overlay carries an
installer with a known defect (tunaOS#5971). This script makes each listed
target `unqualified` with the file's reason and removes the pins to the old
overlay and installer, as tunaOS's generate-catalog-snapshot.py does for a
target without a receipt. Nothing else in the snapshot changes.

To bring one target back, delete its line from held-targets.json after its live
overlay carries a fixed installer, and import a new snapshot. The target is then
offered through the desktop app, and in the browser once a new receipt qualifies it.

Usage:
  hold-targets.py <catalog-snapshot.json>     (rewritten in place)

A listed target that the snapshot does not have is an error, so the list cannot
outlive the targets it names.
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

HELD = Path(__file__).resolve().parent / "held-targets.json"
INSTALLER_PINS = ("engineRevision", "installerRevision", "liveOverlayBaseDigest", "liveOverlayDigest")


def hold(doc: dict, held: dict) -> int:
    """Hold the listed targets in `doc`; return how many entries changed."""
    entries = {entry["targetKey"]: entry for entry in doc["targets"]}
    missing = sorted(set(held["targets"]) - entries.keys())
    if missing:
        raise ValueError(f"held targets are not in the snapshot: {', '.join(missing)}")
    changed = 0
    for key in held["targets"]:
        entry = entries[key]
        old = entry["qualification"]
        new = {"browser": None, "qualifiedAt": old.get("qualifiedAt"), "reason": held["reason"],
               "receiptDigest": old.get("receiptDigest"), "resources": None, "status": "unqualified"}
        inputs = entry["resolvedInputs"]
        if old == new and all(inputs.get(pin) is None for pin in INSTALLER_PINS):
            continue
        entry["qualification"] = new
        inputs.update(dict.fromkeys(INSTALLER_PINS))
        if inputs.get("platformManifestDigest") != entry["facts"].get("digest"):
            # The old pin named the receipt image. Build what the tag has now.
            inputs.update(platformManifestDigest=entry["facts"].get("digest"), indexDigest=None, configDigest=None)
        changed += 1
    for entry in doc["targets"]:
        # An NVIDIA target inherits its sibling's receipt, and with it the
        # sibling's installer. Without the sibling it has no evidence.
        if entry["qualification"].get("inheritedFrom") in held["targets"]:
            entry["qualification"] = {"browser": None, "qualifiedAt": None, "reason": "inherited-sibling-not-qualified",
                                      "receiptDigest": None, "resources": None, "status": "unqualified"}
            entry["resolvedInputs"].update(dict.fromkeys(INSTALLER_PINS))
            changed += 1
    canonical = json.dumps(doc["targets"], sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    doc["snapshotDigest"] = "sha256:" + hashlib.sha256(canonical.encode()).hexdigest()
    return changed


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        sys.exit(__doc__)
    path = Path(argv[0])
    doc = json.loads(path.read_text(encoding="utf-8"))
    try:
        changed = hold(doc, json.loads(HELD.read_text(encoding="utf-8")))
    except ValueError as exc:
        print(f"hold-targets: {exc}", file=sys.stderr)
        return 1
    path.write_text(json.dumps(doc, indent=2, sort_keys=True, ensure_ascii=True) + "\n", encoding="utf-8")
    print(f"held {changed} target(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
