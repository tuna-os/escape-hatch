"""scripts/hold-targets.py and the targets it keeps off iso.tunaos.org (tunaOS#5971)."""

import copy
import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location("hold_targets", ROOT / "scripts" / "hold-targets.py")
HOLD = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(HOLD)
HELD = json.loads(HOLD.HELD.read_text())
SNAPSHOT = json.loads((ROOT / "app" / "public" / "catalog-snapshot.json").read_text())


def digest(char: str) -> str:
    return "sha256:" + char * 64


def entry(key: str, inherited: str | None = None) -> dict:
    qualification = {"status": "qualified", "reason": None, "receiptDigest": digest("1"),
                     "qualifiedAt": "2026-11-08T03:11:11Z"}
    if inherited:
        qualification["inheritedFrom"] = inherited
    return {"targetKey": key, "facts": {"digest": digest("9")}, "qualification": qualification,
            "resolvedInputs": {"platformManifestDigest": digest("2"), "indexDigest": digest("3"),
                               "configDigest": digest("4"), **{pin: digest("5") for pin in HOLD.INSTALLER_PINS}}}


def test_only_the_listed_target_changes_and_a_removed_line_brings_it_back():
    generated = {"targets": [entry("a"), entry("b")]}
    both = copy.deepcopy(generated)
    assert HOLD.hold(both, {"reason": "r", "targets": ["a", "b"]}) == 2
    one = copy.deepcopy(generated)
    assert HOLD.hold(one, {"reason": "r", "targets": ["a"]}) == 1
    assert one["targets"][1] == generated["targets"][1]
    held = one["targets"][0]
    assert (held["qualification"]["status"], held["qualification"]["reason"]) == ("unqualified", "r")
    # The app and a new qualification run must not get the old overlay pinned.
    assert not any(held["resolvedInputs"][pin] for pin in HOLD.INSTALLER_PINS)
    assert held["resolvedInputs"]["platformManifestDigest"] == digest("9")
    assert HOLD.hold(one, {"reason": "r", "targets": ["a"]}) == 0


def test_a_target_that_inherits_a_held_receipt_is_not_qualified():
    doc = {"targets": [entry("a"), entry("a-nvidia", inherited="a")]}
    HOLD.hold(doc, {"reason": "r", "targets": ["a"]})
    assert doc["targets"][1]["qualification"]["status"] == "unqualified"


def test_a_listed_target_that_left_the_catalog_is_an_error():
    with pytest.raises(ValueError, match="gone"):
        HOLD.hold({"targets": [entry("a")]}, {"reason": "r", "targets": ["gone"]})


def test_the_committed_snapshot_holds_every_listed_target():
    assert HOLD.hold(copy.deepcopy(SNAPSHOT), HELD) == 0


def test_the_page_knows_the_reason_the_list_uses():
    assert f'"{HELD["reason"]}"' in (ROOT / "app" / "public" / "app.js").read_text()
