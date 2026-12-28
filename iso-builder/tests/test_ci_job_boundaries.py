"""What the CI jobs may hold: the browser cache, the OIDC token and the scans.

A pull request must not write a cache that main restores, and a job that
installs packages and runs tests must not hold the token of the Codecov upload.
"""
import yaml

from ci_sources import CI_YML

JOBS = yaml.safe_load(CI_YML.read_text())['jobs']
WORKFLOWS = CI_YML.parent


def steps(uses):
    return [(name, step) for name, job in JOBS.items() for step in job.get('steps', [])
            if step.get('uses', '').startswith(f'actions/cache{uses}@')]


def browsers(found):
    return [(name, step) for name, step in found if 'ms-playwright' in step['with']['path']]


def test_every_browser_job_only_restores_the_browser_cache():
    assert browsers(steps('')) == []
    restored = browsers(steps('/restore'))
    assert {name for name, _ in restored} == {'e2e', 'full-gpu-build', 'full-matrix'}
    assert all(step['id'] == 'playwright-cache' for _, step in restored)


def test_only_a_push_to_main_saves_the_browser_cache():
    [(job, save)] = browsers(steps('/save'))
    assert job == 'e2e'
    assert save['if'] == ("github.event_name == 'push' && github.ref == 'refs/heads/main' && "
                          "steps.playwright-cache.outputs.cache-hit != 'true'")
    names = [step.get('name', '') for step in JOBS['e2e']['steps']]
    tests, saved = names.index('run e2e (inspect flow, real network)'), names.index(save['name'])
    assert tests < saved < next(i for i, name in enumerate(names) if name.startswith('cleanup'))


def test_the_job_that_uploads_coverage_runs_no_command():
    assert 'id-token' not in JOBS['native-linux'].get('permissions', {})
    [upload] = [step for step in JOBS['native-linux']['steps'] if step.get('with', {}).get('name') == 'native-coverage']
    assert upload['with']['path'] == 'iso-builder/native/coverage.out'

    job = JOBS['native-coverage']
    assert job['needs'] == 'native-linux'
    assert "needs.native-linux.result == 'success'" in job['if']
    assert job['permissions'] == {'contents': 'read', 'id-token': 'write'}
    assert not any('run' in step for step in job['steps'])
    [download] = [step for step in job['steps'] if step['uses'].startswith('actions/download-artifact@')]
    assert download['with'] == {'name': 'native-coverage', 'path': 'iso-builder/native'}
    [codecov] = [step for step in job['steps'] if step['uses'].startswith('codecov/codecov-action@')]
    assert codecov['with'] == {'files': 'iso-builder/native/coverage.out', 'use_oidc': True, 'fail_ci_if_error': False}


def test_the_clone_report_cannot_block_a_pull_request():
    job = JOBS['clone-report']
    assert "github.event_name == 'pull_request'" in job['if']
    assert job['continue-on-error'] is True
    assert job.get('permissions', {'contents': 'read'}) == {'contents': 'read'}
    # The three-dot diff needs the history.
    assert job['steps'][0]['with'] == {'fetch-depth': 0, 'persist-credentials': False}
    assert not any('clone-report' in other.get('needs', []) for other in JOBS.values())


def test_govulncheck_scans_the_desktop_app_when_it_changes():
    # YAML 1.1 reads the key `on` as true.
    scan = yaml.safe_load((WORKFLOWS / 'govulncheck.yml').read_text())
    assert {'module': 'iso-builder/native', 'goos': 'linux'} in scan['jobs']['govulncheck']['strategy']['matrix']['include']
    pr = yaml.safe_load((WORKFLOWS / 'pr.yml').read_text())
    filters = yaml.safe_load(pr['jobs']['changes']['with']['filters'])
    assert 'iso-builder/native/**' in scan[True]['push']['paths']
    assert set(filters['govulncheck']) == set(scan[True]['push']['paths'])
