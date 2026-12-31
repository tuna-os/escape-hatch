import copy
import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = json.loads((ROOT / "schema" / "preflight.v1.schema.json").read_text())
FIXTURES = {
    p.stem: json.loads(p.read_text())
    for p in (ROOT / "tests" / "fixtures" / "preflight").glob("*.json")
}
EXPECTED = {
    "windows-small-esp": ("esp-space", "block", "blocked"),
    "windows-bitlocker": ("encryption", "warn", "ready"),
    "macos-filevault": ("encryption", "warn", "ready"),
    "linux-encrypted": ("encryption", "warn", "ready"),
}


def valid(result):
    return Draft202012Validator(SCHEMA).is_valid(result)


def changed(name, check_id=None, **fields):
    """A copy of a fixture with fields set on one check, or on the result."""
    result = copy.deepcopy(FIXTURES[name])
    target = (
        result
        if check_id is None
        else next(c for c in result["checks"] if c["id"] == check_id)
    )
    target.update(fields)
    return result


def test_schema_is_valid():
    Draft202012Validator.check_schema(SCHEMA)


@pytest.mark.parametrize("name", EXPECTED)
def test_fixture(name):
    check_id, status, verdict = EXPECTED[name]
    Draft202012Validator(SCHEMA).validate(FIXTURES[name])
    assert {c["id"]: c["status"] for c in FIXTURES[name]["checks"]}[check_id] == status
    assert FIXTURES[name]["verdict"] == verdict


@pytest.mark.parametrize("field", ["reason", "alternative"])
@pytest.mark.parametrize("status", ["block", "unknown"])
def test_stop_needs_reason_and_alternative(status, field):
    result = changed("windows-small-esp", "esp-space", status=status)
    assert valid(result)
    del next(c for c in result["checks"] if c["id"] == "esp-space")[field]
    assert not valid(result)


def test_blank_reason_is_refused():
    assert not valid(changed("windows-small-esp", "esp-space", reason=" "))


def test_block_is_never_ready():
    assert not valid(changed("windows-small-esp", verdict="ready"))


@pytest.mark.parametrize(
    "check_id", ["esp-space", "disk-space", "encryption", "secure-boot", "architecture"]
)
def test_unknown_is_not_a_pass(check_id):
    result = changed(
        "windows-bitlocker",
        check_id,
        status="unknown",
        reason="Not read.",
        alternative={"action": "stop", "text": "Stop here."},
        acknowledged=True,
    )
    assert not valid(result)


def test_unknown_known_blockers_need_acknowledgement():
    assert not valid(changed("windows-bitlocker", "wifi", acknowledged=False))


def test_missing_check_is_not_a_pass():
    result = changed("windows-bitlocker")
    result["checks"] = [c for c in result["checks"] if c["id"] != "esp-space"]
    assert not valid(result)


@pytest.mark.parametrize(
    "backup",
    [
        {"state": "not-answered"},
        {"state": "confirmed"},
        {"state": "waived"},
    ],
)
def test_ready_needs_backup_confirmed_or_waived(backup):
    assert not valid(changed("windows-bitlocker", backup=backup))


def test_waiver_states_the_consequence():
    assert valid(
        changed(
            "windows-bitlocker",
            backup={"state": "waived", "consequence": "Files can be lost."},
        )
    )


@pytest.mark.parametrize("field", ["willChange", "kept", "goBack", "powerLoss"])
def test_summary_is_complete(field):
    result = changed("windows-bitlocker")
    del result["summary"][field]
    assert not valid(result)
