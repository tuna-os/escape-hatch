#!/usr/bin/env python3
"""Carry installer-image pins from the current catalog snapshot to a generated one.

tunaOS's scripts/generate-catalog-snapshot.py does not write `installer`, so
without this step each catalog refresh would remove the pins.

Usage:
  carry-installer-pins.py <current catalog-snapshot.json> <generated catalog-snapshot.json>

Copies each `installer` object to the entry with the same targetKey in the
generated document, which it rewrites in place with a new snapshotDigest. A pin
that the generated entry already has wins. A pin whose targetKey the generated
document no longer has is dropped. Both documents must pass
scripts/verify-catalog.py's validation, so an invalid pin stops the refresh.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
from pathlib import Path

_spec = importlib.util.spec_from_file_location("verify_catalog", Path(__file__).resolve().parent / "verify-catalog.py")
verify_catalog = importlib.util.module_from_spec(_spec)
assert _spec.loader
_spec.loader.exec_module(verify_catalog)


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        sys.exit(__doc__)
    generated_path = Path(argv[1])
    current = verify_catalog.validate_snapshot(Path(argv[0]))
    generated = verify_catalog.validate_snapshot(generated_path)
    pins = {e["targetKey"]: e["installer"] for e in current["targets"] if e.get("installer") is not None}
    carried = 0
    for entry in generated["targets"]:
        pin = pins.pop(entry.get("targetKey"), None)
        if pin is not None and entry.get("installer") is None:
            entry["installer"] = pin
            carried += 1
    for key in pins:
        print(f"dropped the installer pin of {key}: the target no longer exists", file=sys.stderr)
    # The digest that verify-catalog.py's validate_snapshot expects.
    canonical = json.dumps(generated["targets"], sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)
    generated["snapshotDigest"] = "sha256:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    generated_path.write_text(json.dumps(generated, indent=2, sort_keys=True, ensure_ascii=True) + "\n", encoding="utf-8")
    verify_catalog.validate_snapshot(generated_path)
    print(f"carried {carried} installer pins, snapshot {generated['snapshotDigest']}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
