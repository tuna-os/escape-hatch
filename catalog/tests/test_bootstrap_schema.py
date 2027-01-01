"""The bootstrap config schema and its examples.

windows/app/bootstrap_config_test.go reads the same examples with the engine's
parser.
"""

import json
from pathlib import Path

import jsonschema
import pytest

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = json.loads((ROOT / "schema" / "bootstrap.v1.schema.json").read_text())
EXAMPLES = sorted((ROOT / "tests" / "fixtures" / "bootstrap").glob("*.json"))
VALIDATOR = jsonschema.Draft202012Validator(SCHEMA)
SCHEMA_V2 = json.loads((ROOT / "schema" / "bootstrap.v2.schema.json").read_text())
VALIDATOR_V2 = jsonschema.Draft202012Validator(SCHEMA_V2)
EXAMPLE_V2 = ROOT / "tests" / "fixtures" / "bootstrap-v2" / "fleet-match.json"


def test_the_examples_are_published():
    assert {p.stem for p in EXAMPLES} == {"side-by-side-keep", "replace", "unattended-fleet", "pxe-delivered"}


@pytest.mark.parametrize("path", EXAMPLES, ids=lambda p: p.stem)
def test_example_is_valid_and_never_requires_a_backup(path):
    example = json.loads(path.read_text())
    VALIDATOR.validate(example)
    assert example.get("backup", "recommended") == "recommended"


# The engine's parser must refuse the same files.
INVALID = json.loads((ROOT / "tests" / "fixtures" / "bootstrap-invalid.json").read_text())


@pytest.mark.parametrize("case", INVALID, ids=lambda c: c["name"])
def test_schema_refuses(case):
    validator = VALIDATOR_V2 if case["config"].get("schemaVersion") == 2 else VALIDATOR
    assert not validator.is_valid(case["config"])


def test_v2_example_is_valid_and_never_requires_a_backup():
    example = json.loads(EXAMPLE_V2.read_text())
    VALIDATOR_V2.validate(example)
    assert example["backup"] == "recommended"


def test_v2_is_v1_plus_match():
    properties = dict(SCHEMA_V2["properties"])
    del properties["match"]
    assert properties == {**SCHEMA["properties"], "schemaVersion": {"const": 2}}
    assert SCHEMA_V2["required"] == SCHEMA["required"]


@pytest.mark.parametrize("change", [
    {"schemaVersion": 1.0, "diskSizeGB": 64.0},
    {"account": {"username": "alice", "hostname": ""}},
    {"account": {"username": "alice", "hostname": "a-b-1"}},
    {"signedBy": "o/n.lock"},
    {"signedBy": "my-org/repo.name@release"},
    {"signedBy": "o-/name@v1.0"},
])
def test_schema_accepts(change):
    config = json.loads(EXAMPLES[0].read_text())
    config.update(change)
    VALIDATOR.validate(config)
