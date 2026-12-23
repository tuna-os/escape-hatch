"""The deploy job runs the locked wrangler, and only the deploys see its token.

test_deploy_wrangler_lock.py checks that app/ and worker/ lock one wrangler
version. This file checks that the job which publishes iso.tunaos.org and
relay.tunaos.org runs that version, and that `npm ci` runs without the
Cloudflare credentials.
"""
import json

import pytest
import yaml

from ci_sources import CI_YML

APP = 'deploy app (iso.tunaos.org)'
RELAY = 'deploy relay (relay.tunaos.org)'
VERIFY = 'verify production (iso.tunaos.org, relay.tunaos.org)'
DEPLOYS = {APP: 'iso-builder/app', RELAY: 'iso-builder/worker'}


@pytest.fixture(scope='module')
def job():
    return yaml.safe_load(CI_YML.read_text())['jobs']['deploy']


def position(job, name):
    return [step.get('name') for step in job['steps']].index(name)


def test_no_wrangler_action(job):
    assert not [step['uses'] for step in job['steps'] if 'wrangler-action' in step.get('uses', '')]


@pytest.mark.parametrize('directory', DEPLOYS.values())
def test_lockfile_is_installed_before_the_deploys(job, directory):
    installs = [
        index for index, step in enumerate(job['steps'])
        if step.get('run', '').strip() == 'npm ci' and step.get('working-directory') == directory
    ]
    assert len(installs) == 1, f'expected one `npm ci` in {directory}'
    assert installs[0] < min(position(job, name) for name in DEPLOYS)


@pytest.mark.parametrize('name, directory', DEPLOYS.items())
def test_deploy_runs_the_installed_wrangler(job, name, directory):
    step = job['steps'][position(job, name)]
    # --no-install: fail instead of fetching a wrangler the lockfile does not name.
    assert step.get('run', '').strip() == 'npx --no-install wrangler deploy'
    assert step['working-directory'] == directory


def test_only_the_deploy_steps_get_the_cloudflare_secrets(job):
    holders = [step.get('name') for step in job['steps'] if 'secrets.' in json.dumps(step)]
    assert holders == [APP, RELAY]
    for name in DEPLOYS:
        assert job['steps'][position(job, name)].get('env') == {
            'CLOUDFLARE_API_TOKEN': '${{ secrets.CLOUDFLARE_API_TOKEN }}',
            'CLOUDFLARE_ACCOUNT_ID': '${{ secrets.CLOUDFLARE_ACCOUNT_ID }}',
        }
    outside_steps = {key: value for key, value in job.items() if key != 'steps'}
    assert 'secrets.' not in json.dumps(outside_steps)


def test_production_is_verified_after_both_deploys(job):
    assert position(job, APP) < position(job, RELAY) < position(job, VERIFY)
