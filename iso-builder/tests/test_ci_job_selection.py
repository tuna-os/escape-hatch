"""Which CI jobs a change starts, and what the production deploy waits for.

The relay worker and `safedrives` had tests that no workflow ran, so a broken
relay could reach production and a broken drive filter could merge.
"""
import os
from pathlib import Path
import subprocess

import pytest
import yaml

from ci_sources import CI_YML, recipe

JOBS = yaml.safe_load(CI_YML.read_text())['jobs']


def git(repo, *args):
    identity = ('-c', 'user.name=t', '-c', 'user.email=t@example.invalid', '-c', 'commit.gpgsign=false')
    return subprocess.run(['git', *identity, *args], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()


def select(tmp_path, changed):
    """Run the real selector step on a push that changes only `changed`."""
    repo = tmp_path / 'repo'
    (repo / 'iso-builder').mkdir(parents=True)
    git(repo, 'init', '-q')
    git(repo, 'commit', '-q', '--allow-empty', '-m', 'base')
    base = git(repo, 'rev-parse', 'HEAD')
    target = repo / changed
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text('changed\n')
    git(repo, 'add', '-A')
    git(repo, 'commit', '-q', '-m', 'change')
    output = tmp_path / 'output'
    script = next(step['run'] for step in JOBS['changes']['steps'] if step.get('id') == 'sel')
    env = {**os.environ, 'EVENT': 'push', 'BASE': base, 'HEAD': git(repo, 'rev-parse', 'HEAD'), 'GITHUB_OUTPUT': str(output)}
    subprocess.run(['bash', '-eo', 'pipefail', '-c', script], cwd=repo / 'iso-builder', env=env, check=True)
    values = dict(line.split('=', 1) for line in output.read_text().splitlines())
    return {name for name, value in values.items() if value == 'true'}


@pytest.mark.parametrize('changed, wanted', [
    # native/ builds against safedrives, so its jobs run too.
    ('iso-builder/safedrives/linux.go', {'safedrives', 'native', 'code'}),
    ('iso-builder/native/drive.go', {'native', 'code'}),
    ('iso-builder/worker/cors-shim.js', {'code'}),
    ('iso-builder/docs/page.md', set()),
    ('.github/workflows/iso-builder-ci.yml', {'safedrives', 'native', 'code', 'catalog'}),
])
def test_changed_path_selects_its_jobs(tmp_path, changed, wanted):
    assert select(tmp_path, changed) == wanted


def test_every_selector_output_is_exported(tmp_path):
    selected = select(tmp_path, '.github/workflows/iso-builder-ci.yml')
    assert set(JOBS['changes']['outputs']) == selected


def test_safedrives_is_vetted_and_tested_on_each_native_os():
    job = JOBS['safedrives']
    assert {os_name.split('-')[0] for os_name in job['strategy']['matrix']['os']} == {'ubuntu', 'windows', 'macos'}
    assert job['runs-on'] == '${{ matrix.os }}'
    assert 'needs.changes.outputs.safedrives' in job['if']
    commands = {step['run'] for step in job['steps'] if step.get('working-directory') == 'iso-builder/safedrives'}
    assert commands == {'go vet ./...', 'go test -v ./...'}


def test_deploy_waits_for_the_node_and_relay_tests():
    assert 'just test-node' in [step.get('run') for step in JOBS['node-tests']['steps']]
    assert 'worker/*.test.js' in recipe('test-node')
    assert 'tests/*.test.cjs' in recipe('test-node')
    assert 'node-tests' in JOBS['deploy']['needs']
    # A status function here would let the deploy run after a failed test.
    assert not any(call in JOBS['deploy']['if'] for call in ('always()', 'cancelled()', 'failure()'))
