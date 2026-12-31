"""The tpm_autounlock dispatch: one TunaOS cell installs with its own installer
under --luks and then starts again with no passphrase (escape-hatch#1007)."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest
import yaml

ROOT = Path(__file__).parents[1]
WORKFLOW = yaml.safe_load((ROOT.parent / '.github/workflows/iso-builder-ci.yml').read_text())


def plan(**env):
    base = {'TPM_AUTOUNLOCK': 'true', 'RUN_FULL': 'true', 'ONLY': 'skipjack-gnome', 'BENCHMARK': 'false'}
    return subprocess.run([sys.executable, 'scripts/plan-full-matrix.py'], cwd=ROOT, text=True,
                          capture_output=True, env={**os.environ, **base, **env})


def editions(result):
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout.splitlines()[0].removeprefix('editions='))


def test_plan_sends_the_named_cell_to_the_encrypted_install():
    [cell] = editions(plan())
    assert cell['slug'] == 'skipjack-gnome' and cell['qualify'] is False


def test_plan_without_the_input_keeps_the_published_boot():
    [cell] = editions(plan(TPM_AUTOUNLOCK='false'))
    assert cell['qualify'] is True


@pytest.mark.parametrize('env', [
    {'RUN_FULL': 'false'},
    {'ONLY': ''},
    {'ONLY': 'skipjack-gnome,yellowfin-gnome'},
    {'ONLY': 'bluefin-dakota'},  # upstream reference: not a TunaOS installer
    {'PAIR': 'true', 'RETAIN_ISO_ARTIFACT': 'false', 'STRICT_ROUNDTRIP_TEST': 'false'},
    {'STRICT_ROUNDTRIP_TEST': 'true', 'RETAIN_ISO_ARTIFACT': 'true', 'STRICT_INSTALL_MODE': 'plain',
     'RETAIN_ISO_ARTIFACT_DAYS': '3'},
])
def test_plan_refuses_what_cannot_answer_the_question(env):
    result = plan(**env)
    assert result.returncode != 0 and 'tpm_autounlock' in result.stderr


@pytest.mark.skipif(shutil.which('just') is None, reason='just not installed')
def test_guest_check_turns_the_tpm_boot_on(tmp_path):
    """The real recipe with stubbed sudo/iso-e2e.sh; sudo drops the environment, as in CI."""
    bins = tmp_path / 'bin'
    bins.mkdir()
    harness = tmp_path / 'iso-builder/harness/scripts/iso-e2e.sh'
    harness.parent.mkdir(parents=True)
    harness.write_text(f'#!/bin/sh\nenv > {tmp_path}/env.txt\necho "$@" > {tmp_path}/args.txt\n')
    harness.chmod(0o755)
    (bins / 'sudo').write_text('#!/bin/sh\ncase "$1" in apt-get|tee|udevadm) exit 0;; esac\n'
                               'exec env -i PATH="$PATH" "$@"\n')
    (bins / 'sudo').chmod(0o755)
    (tmp_path / 'a.iso').touch()
    before = int(subprocess.check_output(['date', '+%s']))
    r = subprocess.run(['just', 'full-guest-verify'], cwd=ROOT, text=True, capture_output=True,
                       env={**os.environ, 'PATH': f'{bins}:{os.environ["PATH"]}', 'SLUG': 'a',
                            'QUALIFY': 'false', 'TPM_AUTOUNLOCK': 'true', 'EDITION_REF': 'yellowfin:gnome-nvidia',
                            'RUNNER_TEMP': str(tmp_path), 'GITHUB_WORKSPACE': str(tmp_path),
                            'TBOX_E2E_IMAGE': 'tuna-os/yellowfin:gnome-nvidia'})
    assert r.returncode == 0, r.stderr
    after = int(subprocess.check_output(['date', '+%s']))
    seen = dict(line.split('=', 1) for line in (tmp_path / 'env.txt').read_text().splitlines() if '=' in line)
    assert '--luks' in (tmp_path / 'args.txt').read_text()
    assert seen['TUNAOS_E2E_VERIFY_TPM_AUTOUNLOCK'] == '1'
    assert seen['TUNAOS_E2E_INSTALL_SOURCE'] == 'media'
    # A desktop fault must not stop the run before the TPM boot.
    assert seen['TUNAOS_PIXEL_GATE'] == '0' and seen['TUNAOS_DESKTOP_CONTRACT'] == '0'
    assert (seen['VARIANT'], seen['FLAVOR']) == ('yellowfin', 'gnome-nvidia')
    # With an empty image, an ISO without its installer fails instead of using plain bootc.
    assert seen['TBOX_E2E_IMAGE'] == ''
    assert before + 55 * 60 <= int(seen['E2E_WALL_CLOCK_DEADLINE']) <= after + 55 * 60


def test_workflow_passes_the_input_and_gives_the_run_time():
    inputs = WORKFLOW[True]['workflow_dispatch']['inputs']
    assert inputs['tpm_autounlock']['default'] is False
    pick = next(s for s in WORKFLOW['jobs']['full-plan']['steps'] if s.get('id') == 'pick')
    assert pick['env']['TPM_AUTOUNLOCK'] == '${{ github.event.inputs.tpm_autounlock }}'
    job = WORKFLOW['jobs']['full-matrix']
    guest = next(s for s in job['steps'] if s.get('id') == 'verify-guest')
    assert guest['env']['TPM_AUTOUNLOCK'] == '${{ github.event.inputs.tpm_autounlock }}'
    assert guest['env']['EDITION_REF'] == '${{ matrix.edition.ref }}'
    assert guest['timeout-minutes'] == "${{ github.event.inputs.tpm_autounlock == 'true' && 60 || 25 }}"
    assert "github.event.inputs.tpm_autounlock == 'true' && 180" in job['timeout-minutes']
