"""The bootstrap config schema and its examples.

windows/app/bootstrap_config_test.go reads the same examples with the engine's
parser.
"""

import copy
import json
from pathlib import Path

import jsonschema
import pytest

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = json.loads((ROOT / "schema" / "bootstrap.v1.schema.json").read_text())
EXAMPLES = sorted((ROOT / "tests" / "fixtures" / "bootstrap").glob("*.json"))
VALIDATOR = jsonschema.Draft202012Validator(SCHEMA)


def test_the_examples_are_published():
    assert {p.stem for p in EXAMPLES} == {"side-by-side-keep", "replace", "unattended-fleet", "pxe-delivered"}


@pytest.mark.parametrize("path", EXAMPLES, ids=lambda p: p.stem)
def test_example_is_valid_and_never_requires_a_backup(path):
    example = json.loads(path.read_text())
    VALIDATOR.validate(example)
    assert example.get("backup", "recommended") == "recommended"


@pytest.mark.parametrize("change", [
    {"schemaVersion": 2},
    {"wipe": True},
    {"password": "secret"},
    {"account": {"username": "alice", "password": "secret"}},
    {"mode": "wipe"},
    {"image": "not an image"},
])
def test_schema_refuses(change):
    config = copy.deepcopy(json.loads(EXAMPLES[0].read_text()))
    config.update(change)
    assert not VALIDATOR.is_valid(config)
