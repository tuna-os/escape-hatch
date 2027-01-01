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


REQUIRED_IDS = [
    "esp-space",
    "disk-space",
    "encryption",
    "secure-boot",
    "architecture",
    "ram",
    "network",
    "wifi",
    "gpu",
]
OPTIONAL_IDS = ["firmware", "power", "system-state"]
KNOWN_PROBLEM_IDS = ["wifi", "gpu"]


def with_check(check_id, **fields):
    """The BitLocker fixture with fields on one check, which is added when the
    fixture does not have it (the optional ids)."""
    result = changed("windows-bitlocker")
    if check_id not in [c["id"] for c in result["checks"]]:
        result["checks"].append({"id": check_id, "status": "pass"})
    next(c for c in result["checks"] if c["id"] == check_id).update(fields)
    return result


UNREAD = {
    "status": "unknown",
    "reason": "Not read.",
    "alternative": {"action": "stop", "text": "Stop here."},
}


@pytest.mark.parametrize(
    "check_id", [i for i in REQUIRED_IDS + OPTIONAL_IDS if i not in KNOWN_PROBLEM_IDS]
)
def test_unknown_is_not_a_pass(check_id):
    assert not valid(with_check(check_id, **UNREAD, acknowledged=True))


@pytest.mark.parametrize("check_id", KNOWN_PROBLEM_IDS)
def test_unknown_known_blockers_need_acknowledgement(check_id):
    assert valid(with_check(check_id, **UNREAD, acknowledged=True))
    assert not valid(with_check(check_id, **UNREAD, acknowledged=False))
    unanswered = with_check(check_id, **UNREAD)
    del next(c for c in unanswered["checks"] if c["id"] == check_id)["acknowledged"]
    assert not valid(unanswered)


@pytest.mark.parametrize("check_id", REQUIRED_IDS + OPTIONAL_IDS)
def test_no_block_is_ready_even_when_acknowledged(check_id):
    blocked = with_check(check_id, **{**UNREAD, "status": "block"}, acknowledged=True)
    assert not valid(blocked)
    blocked["verdict"] = "blocked"
    assert valid(blocked)


@pytest.mark.parametrize("check_id", REQUIRED_IDS)
def test_missing_check_is_not_a_pass(check_id):
    result = changed("windows-bitlocker")
    result["checks"] = [c for c in result["checks"] if c["id"] != check_id]
    assert not valid(result)


@pytest.mark.parametrize("reason", [None, " "])
def test_warn_needs_a_reason(reason):
    result = with_check("encryption", status="warn", reason=reason)
    if reason is None:
        del next(c for c in result["checks"] if c["id"] == "encryption")["reason"]
    assert not valid(result)


def test_apple_silicon_fixture_offers_no_usb_try():
    """No USB system of the catalog starts on a Mac with Apple silicon, so
    that alternative is a dead end there."""
    actions = [
        c["alternative"]["action"]
        for c in FIXTURES["macos-filevault"]["checks"]
        if "alternative" in c
    ]
    assert actions and "usb-try" not in actions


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


GONE = object()  # remove the field
# (path into a ready result, bad value). `checks/0` is a check, and the
# alternative is that of the wifi check.
WIFI = ("checks", 7, "alternative")
MALFORMED = (
    [
        ((key,), GONE)
        for key in [
            "schemaVersion",
            "platform",
            "checks",
            "backup",
            "summary",
            "verdict",
        ]
    ]
    + [
        (("schemaVersion",), 2),
        (("platform",), "freebsd"),
        (("verdict",), "maybe"),
        (("extra",), True),
        (("checks",), {}),
        (("checks", 0), "esp-space"),
        (("checks", 0, "id"), GONE),
        (("checks", 0, "id"), "esp"),
        (("checks", 0, "status"), GONE),
        (("checks", 0, "status"), "ok"),
        (("checks", 0, "extra"), True),
        (("checks", 0, "reason"), 1),
        (("checks", 0, "acknowledged"), "yes"),
        (WIFI, "usb-try"),
        ((*WIFI, "action"), GONE),
        ((*WIFI, "action"), "ignore"),
        ((*WIFI, "text"), GONE),
        ((*WIFI, "text"), " "),
        ((*WIFI, "text"), 1),
        ((*WIFI, "extra"), True),
        (("backup",), "confirmed"),
        (("backup", "state"), GONE),
        (("backup", "state"), "skipped"),
        (("backup", "extra"), True),
        (("backup", "what"), GONE),
        (("backup", "what"), []),
        (("backup", "what"), "Documents"),
        (("backup", "what"), [" "]),
        (("backup", "what"), [1]),
        (("backup", "where"), GONE),
        (("backup", "where"), " "),
        (("backup", "where"), 1),
        (("backup", "verification"), GONE),
        (("backup", "verification"), " "),
        (("backup", "verification"), 1),
        (("backup", "consequence"), " "),
        (("backup", "consequence"), 1),
        (("summary",), "Nothing."),
        (("summary", "extra"), True),
        (("summary", "powerLoss"), " "),
        (("summary", "powerLoss"), 1),
    ]
    + [
        (("summary", field), value)
        for field in ["willChange", "kept", "goBack"]
        for value in [[], "Text", [" "], [1]]
    ]
)


@pytest.mark.parametrize("path, value", MALFORMED)
def test_malformed_result_is_refused(path, value):
    result = changed("windows-bitlocker")
    assert result["checks"][7]["id"] == "wifi"
    target = result
    for key in path[:-1]:
        target = target[key]
    if value is GONE:
        del target[path[-1]]
    else:
        target[path[-1]] = value
    assert not valid(result)


@pytest.mark.parametrize(
    "action", ["usb-try", "other-desktop", "other-image", "fix-and-retry", "stop"]
)
def test_every_safe_alternative_is_accepted(action):
    result = changed(
        "windows-small-esp",
        "esp-space",
        alternative={"action": action, "text": "Do this."},
    )
    assert valid(result)


@pytest.mark.parametrize("check_id", ["esp-space", "disk-space"])
@pytest.mark.parametrize(
    "field, value", [("id", GONE), ("id", "esp"), ("status", "ok")]
)
def test_blocked_result_still_has_known_checks(check_id, field, value):
    """The `ready` rules must not be the only guard of ids and states."""
    result = changed("windows-small-esp")
    target = next(c for c in result["checks"] if c["id"] == check_id)
    if value is GONE:
        del target[field]
    else:
        target[field] = value
    assert not valid(result)


def test_blocked_result_still_has_a_known_backup_state():
    assert not valid(changed("windows-small-esp", backup={"state": "skipped"}))


def test_result_is_an_object():
    assert not valid("ready")
