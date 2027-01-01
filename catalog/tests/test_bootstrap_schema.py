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
    assert not VALIDATOR.is_valid(case["config"])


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
