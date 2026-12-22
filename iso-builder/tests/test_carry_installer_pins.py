"""Tests for scripts/carry-installer-pins.py, which the catalog refresh runs."""

import copy
import hashlib
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "carry-installer-pins.py"


def digest(char: str) -> str:
    return "sha256:" + char * 64


def pin(char: str) -> dict:
    return {
        "ref": f"ghcr.io/tuna-os/installer:test-{char}",
        "manifestDigest": digest(char),
        "sha256": digest(char),
        "sizeBytes": 1024,
        "receiptDigest": digest(char),
        "cosignIdentity": "https://example.test/workflow@refs/heads/main",
    }


def snapshot(pins: dict) -> dict:
    targets = []
    for key, installer in pins.items():
        entry = {"targetKey": key, "qualification": {"status": "unqualified"}}
        if installer is not None:
            entry["installer"] = installer
        targets.append(entry)
    canonical = json.dumps(targets, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return {
        "schemaVersion": 1,
        "kind": "catalog-snapshot",
        "coverageDigest": digest("c"),
        "snapshotDigest": "sha256:" + hashlib.sha256(canonical.encode()).hexdigest(),
        "targets": targets,
    }


def carry(tmp_path, current: dict, generated: dict):
    current_path, generated_path = tmp_path / "current.json", tmp_path / "generated.json"
    current_path.write_text(json.dumps(current))
    generated_path.write_text(json.dumps(generated))
    result = subprocess.run([sys.executable, str(SCRIPT), str(current_path), str(generated_path)],
                            capture_output=True, text=True, check=False)
    return result, json.loads(generated_path.read_text())


def test_pin_is_kept_and_an_unchanged_snapshot_compares_equal(tmp_path):
    current = snapshot({"a": pin("1"), "b": None})
    result, out = carry(tmp_path, current, snapshot({"a": None, "b": None}))
    assert result.returncode == 0, result.stderr
    # Equality covers snapshotDigest, which the workflow compares.
    assert out == current


def test_generated_pin_wins(tmp_path):
    generated = snapshot({"a": pin("2")})
    result, out = carry(tmp_path, snapshot({"a": pin("1")}), copy.deepcopy(generated))
    assert result.returncode == 0, result.stderr
    assert out == generated


def test_removed_target_is_dropped(tmp_path):
    result, out = carry(tmp_path, snapshot({"gone": pin("1"), "b": pin("2")}), snapshot({"b": None, "new": None}))
    assert result.returncode == 0, result.stderr
    assert out == snapshot({"b": pin("2"), "new": None})


def test_invalid_pin_is_refused(tmp_path):
    generated = snapshot({"a": None})
    result, out = carry(tmp_path, snapshot({"a": {**pin("1"), "sizeBytes": 0}}), generated)
    assert result.returncode != 0
    assert out == generated
