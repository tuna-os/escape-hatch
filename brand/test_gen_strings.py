"""brand/gen_strings.py: a change to brand/strings.json must reach all three apps.

    python3 -m pytest -q brand
"""
import gettext
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("brand_gen_strings", HERE / "gen_strings.py")
gen = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gen)

# A fixture, not strings.json: these tests must not pin the shipped wording.
# The quotes and the backslash must survive all three languages.
CHOICE = {"name": "A name", "help": 'A "quoted" \\(help) text'}
DATA = {"schemaVersion": 1, "switchModes": {m: dict(CHOICE) for m in gen.MODES}}


@pytest.fixture
def repo(tmp_path, monkeypatch):
    (tmp_path / "brand").mkdir()
    (tmp_path / "brand/strings.json").write_text(json.dumps(DATA))
    (tmp_path / "brand/brand.json").write_text('{"urlScheme": "a-scheme"}')
    for rel in gen.OUTPUTS:
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(gen, "ROOT", tmp_path)
    return tmp_path


def run(*args):
    return gen.main(["gen_strings.py", *args])


def test_a_changed_entry_makes_every_app_stale_until_generated(repo):
    assert run() == 0 and run("--check") == 0
    changed = json.loads(json.dumps(DATA))
    changed["switchModes"]["keep"]["name"] = "Another name"
    (repo / "brand/strings.json").write_text(json.dumps(changed))
    assert gen.stale() == list(gen.OUTPUTS)
    assert run("--check") == 1
    assert run() == 0 and run("--check") == 0
    for rel in gen.OUTPUTS:
        assert "Another name" in (repo / rel).read_text()


@pytest.mark.parametrize("rel", list(gen.OUTPUTS))
def test_check_catches_a_hand_edit_of_one_generated_file(repo, rel):
    run()
    (repo / rel).write_text((repo / rel).read_text() + "\n")
    assert gen.stale() == [rel]
    assert run("--check") == 1


def test_check_catches_a_missing_generated_file(repo):
    assert run("--check") == 1


def test_python_output_keeps_each_text_in_gettext(repo, monkeypatch):
    run()
    seen: list[str] = []
    fake = SimpleNamespace(gettext=lambda text: seen.append(text) or text)
    monkeypatch.setattr(gettext, "translation", lambda *args, **kwargs: fake)
    exec((repo / gen.PYTHON).read_text(), {})
    assert seen == [CHOICE["name"], CHOICE["help"]] * len(gen.MODES)


@pytest.mark.parametrize("data", [
    {"schemaVersion": 2, "switchModes": DATA["switchModes"]},
    {"schemaVersion": 1, "switchModes": {"keep": CHOICE}},
    {"schemaVersion": 1, "switchModes": dict(DATA["switchModes"], keep={"name": "n"})},
    {"schemaVersion": 1, "switchModes": dict(DATA["switchModes"], keep={"name": "n", "help": "two\nlines"})},
])
def test_invalid_strings_are_refused(repo, data):
    (repo / "brand/strings.json").write_text(json.dumps(data))
    assert run() == 1


def test_shipped_strings_are_generated():
    assert gen.stale() == []
