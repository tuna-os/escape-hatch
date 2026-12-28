"""measure-installer-bundle.py on evidence of the shared GNOME/Pantheon driver.

The evidence comes from the driver itself (inert screens, no guest), so a renamed
driver or a missing field fails here and not after a strict run.
"""
import importlib.util
import json
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
sys.path.insert(0, str(ROOT / 'tests'))
from lib import gnome_installer_driver as gd
from lib import measured_bundles
from test_gnome_installer_driver import SOURCE_REF, walk_screens

_spec = importlib.util.spec_from_file_location('measure_installer_bundle', ROOT / 'scripts/measure-installer-bundle.py')
tool = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(tool)
NEW = 'sha256:' + '1' * 64


def walk(root, flavor, mode, screens=None):
    out = root / f'luks-verify-x/walkthrough-{mode}'
    out.mkdir(parents=True)
    screens = screens or walk_screens(mode)

    def capture(index, label, directory=None):
        path = Path(directory or out) / f'{index}.png'
        path.write_bytes(b'inert')
        return str(path)

    rc = gd.drive(out, mode, out / 'vnc.sock', capture, lambda *k: None, lambda t: None, NEW,
                  'test-only-passphrase', SOURCE_REF, screen_factory=lambda path: screens.pop(0),
                  pointer=lambda *a: True, sleep=lambda s: None, clock=lambda: 0.0, flavor=flavor)
    assert rc == 1  # NEW is not measured, so no walk of it passes.
    return out / f'walkthrough-{flavor}.json'


@pytest.fixture
def registry(tmp_path, monkeypatch):
    path = tmp_path / 'measured-bundles.json'
    path.write_text(measured_bundles.PATH.read_text())
    monkeypatch.setattr(tool, 'REGISTRY', path)
    return path


def run_tool(monkeypatch, *argv):
    monkeypatch.setattr(sys, 'argv', ['measure-installer-bundle.py', *map(str, argv)])
    return tool.main()


@pytest.mark.parametrize('flavor', ['gnome', 'pantheon'])
def test_two_walked_legs_add_the_digest_to_the_list_the_driver_reads(tmp_path, monkeypatch, registry, flavor):
    before = measured_bundles.load(registry)
    files = [walk(tmp_path, flavor, mode) for mode in ('plain', 'luks')]
    assert run_tool(monkeypatch, '--de', flavor, *files) == 0
    assert measured_bundles.load(registry) == before  # Without --write it only reports.
    assert run_tool(monkeypatch, '--de', flavor, *files, '--write') == 0
    # Pantheon carries GNOME's Flatpak, and the driver reads one list for both.
    assert measured_bundles.load(registry) == {**before, 'gnome': [*before['gnome'], NEW]}


@pytest.mark.parametrize('flavor', ['gnome', 'pantheon'])
def test_one_leg_or_an_incomplete_walk_adds_nothing(tmp_path, monkeypatch, registry, flavor):
    before = registry.read_text()
    plain = walk(tmp_path, flavor, 'plain')
    assert run_tool(monkeypatch, '--de', flavor, plain, '--write') == 1
    stopped = walk(tmp_path, flavor, 'luks', walk_screens('luks')[:1] + walk_screens('luks')[-1:])
    assert run_tool(monkeypatch, '--de', flavor, plain, stopped, '--write') == 1
    assert registry.read_text() == before


def test_evidence_of_another_desktop_is_refused(tmp_path):
    files = [walk(tmp_path, 'pantheon', mode) for mode in ('plain', 'luks')]
    for desktop in ('gnome', 'kde'):
        with pytest.raises(ValueError, match='not a'):
            tool.judge(desktop, files)


@pytest.mark.parametrize('extra,repo', [
    ([], 'tuna-os/escape-hatch'),
    (['--repo', 'tuna-os/iso-builder'], 'tuna-os/iso-builder'),
])
def test_run_downloads_from_the_named_repository(monkeypatch, registry, extra, repo):
    calls = []

    def gh(argv, check):
        calls.append(argv)
        for mode in ('plain', 'luks'):
            walk(Path(argv[argv.index('-D') + 1]), 'gnome', mode)

    monkeypatch.setattr(subprocess, 'run', gh)
    assert run_tool(monkeypatch, '--de', 'gnome', '--run', '7', '--slug', 'bonito-gnome', '--write', *extra) == 0
    assert calls[0][calls[0].index('--repo') + 1] == repo
    entry = json.loads(registry.read_text())['gnome'][-1]
    assert entry['digest'] == NEW
    assert f'bonito-gnome, {repo.split("/")[1]} run 7' in entry['evidence']
