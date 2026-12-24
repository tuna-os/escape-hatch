#!/usr/bin/env python3
"""The 200 MiB ESP refusal E2E lane (run-e2e.sh --small-esp-refusal, #715), without a VM.

Bluefin's startup files are larger than a 200 MiB EFI system partition, so the
engine must refuse the image and change nothing. Each check here is a
counterexample that the harness must not take for that refusal.
"""
import json
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

import test_engine_install as engine

E2E, RUNNER, CHECK = engine.E2E, engine.RUNNER, engine.CHECK
LIB = E2E / 'lib/small-esp-refusal.sh'
ANSWER = E2E / 'autounattend.xml'
IMAGE = 'ghcr.io/projectbluefin/dakota:stable'
STEP = 'Downloading your Linux system'
MIB = 1 << 20
RESULTS = ['engine-install-package', 'small-esp-size', 'small-esp-refused', 'small-esp-unchanged']


def runner(*args, **env):
    """run-e2e.sh up to the package gate, and the environment it had there."""
    with tempfile.TemporaryDirectory() as tmp:
        stub, gate = Path(tmp) / 'python3', Path(tmp) / 'gate'
        stub.write_text(engine.PYTHON_STUB.replace(': > "$PACKAGE_GATE"', 'env > "$PACKAGE_GATE"'))
        stub.chmod(0o755)
        result = subprocess.run(
            ['bash', str(RUNNER), *args], text=True, capture_output=True, timeout=60,
            env=engine.clean_env(**{**env, 'PATH': f"{tmp}:{os.environ['PATH']}", 'PACKAGE_GATE': str(gate)}))
        seen = dict(l.split('=', 1) for l in gate.read_text().splitlines() if '=' in l) if gate.exists() else None
        return result, seen


class FlagTests(unittest.TestCase):
    FLAGS = (IMAGE, '--gui-install', '--small-esp-refusal')
    REFUSED = [
        (['--engine-install'], {}), (['--luks-passphrase'], {}), (['--phase3'], {}),
        (['--replace-windows'], {}), (['--remove-windows'], {}), (['--replace-windows', '--remove-windows'], {}),
        (['--standard-user'], {}), (['--offline'], {}), (['--msix-package'], {}), (['--mok-miss-first'], {}),
        (['--fault-inject=image-pull'], {}), (['--recovery-check'], {}), (['--uninstall-check'], {}),
        (['--skip-install'], {}),
        ([], {'WOOTC_E2E_NATIVE_INSTALLER': 'msix'}), ([], {'WOOTC_E2E_BITLOCKER': 'on'}),
        ([], {'WOOTC_E2E_FIRMWARE_DB': 'none'}), ([], {'WOOTC_E2E_SNAPSHOT_OUT': '/nonexistent'}),
        ([], {'WOOTC_E2E_GUI_FRONTEND': 'wails'}), ([], {'WOOTC_E2E_NATIVE_PROOF': '1'}),
        ([], {'WOOTC_E2E_GUI_DOCUMENTS': '1'}), ([], {'WOOTC_E2E_ANTICHEAT': '1'}),
        ([], {'WOOTC_E2E_OWN_KERNEL': '1'}), ([], {'WOOTC_E2E_WINDOWS_STYLE': 'off'}),
    ]

    def assertRefused(self, *args, **env):
        result, seen = runner(*args, **env)
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIsNone(seen)
        self.assertRegex(result.stderr, r'\[FAIL\] --small-esp-refusal \w+')

    def test_every_refused_combination_stops_before_any_vm_work(self):
        for flags, env in self.REFUSED:
            with self.subTest(flags=flags, env=env):
                self.assertRefused(*self.FLAGS, *flags, **env)

    def test_it_needs_the_gui_staging_and_the_one_image(self):
        self.assertRefused(IMAGE, '--small-esp-refusal')
        self.assertRefused('--gui-install', '--small-esp-refusal')
        for image in ('ghcr.io/projectbluefin/dakota-nvidia:stable', 'ghcr.io/projectbluefin/dakota:latest'):
            self.assertRefused(image, '--gui-install', '--small-esp-refusal')

    def test_the_supported_run_gets_a_disk_for_the_download(self):
        for given, wanted in (({}, '120G'), ({'WOOTC_E2E_DISK_SIZE': '80G'}, '120G'),
                              ({'WOOTC_E2E_DISK_SIZE': '160G'}, '160G')):
            result, seen = runner(*self.FLAGS, **given)
            self.assertIsNotNone(seen, result.stdout + result.stderr)
            self.assertEqual(seen.get('WOOTC_E2E_DISK_SIZE'), wanted)

    def test_a_base_image_is_never_restored(self):
        for hosted in ('true', ''):
            with tempfile.TemporaryDirectory() as tmp:
                disk = Path(tmp) / 'data.qcow2'
                disk.write_text('old ESP')
                result, seen = runner(*self.FLAGS, WOOTC_E2E_SNAPSHOT_IN=tmp, GITHUB_ACTIONS=hosted)
                self.assertIsNotNone(seen, result.stdout + result.stderr)
                self.assertNotIn('WOOTC_E2E_SNAPSHOT_IN', seen)
                # Only a hosted runner needs the space; a person keeps the file.
                self.assertEqual(disk.exists(), hosted != 'true')

    def test_a_run_without_the_option_keeps_its_disk_and_base_image(self):
        result, seen = runner(IMAGE, '--gui-install', WOOTC_E2E_SNAPSHOT_IN='/nonexistent')
        self.assertIsNotNone(seen, result.stdout + result.stderr)
        self.assertEqual(seen.get('WOOTC_E2E_SNAPSHOT_IN'), '/nonexistent')
        self.assertNotIn('WOOTC_E2E_DISK_SIZE', seen)

    def test_the_own_kernel_run_drops_the_base_image_and_keeps_its_disk_size(self):
        result, seen = runner(IMAGE, '--gui-install', WOOTC_E2E_OWN_KERNEL='1', WOOTC_E2E_SNAPSHOT_IN='/nonexistent')
        self.assertIsNotNone(seen, result.stdout + result.stderr)
        self.assertNotIn('WOOTC_E2E_SNAPSHOT_IN', seen)
        self.assertNotIn('WOOTC_E2E_DISK_SIZE', seen)
        self.assertRegex(result.stderr, r'\[INFO\].*512 MiB')


class AnswerFileTests(unittest.TestCase):
    """The lines of run-e2e.sh that render the answer file."""
    KEY = 'AAAAA-BBBBB-CCCCC-DDDDD-EEEEE'

    def render(self, mode, answer=None, own_kernel='false'):
        source = RUNNER.read_text()
        start = source.index('RENDERED_ANSWER="$STORAGE_DIR/')
        block = source[start:source.index('\n# Name the EDITION', start)]
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / 'autounattend.xml').write_bytes(ANSWER.read_bytes() if answer is None else answer)
            libs = ''.join(f'source "{lib}"\n' for lib in (E2E / 'lib/engine-install.sh', E2E / 'lib/own-kernel.sh', LIB))
            script = f'set -Eeuo pipefail\nfail() {{ echo "FAIL $*"; }}; info() {{ :; }}\n{libs}{block}'
            result = subprocess.run(['bash', '-c', script], cwd=tmp, text=True, capture_output=True,
                                    env=engine.clean_env(STORAGE_DIR=tmp, WIN_KEY=self.KEY, SMALL_ESP_REFUSAL=mode,
                                                         OWN_KERNEL=own_kernel))
            return result, (Path(tmp) / 'autounattend.rendered.xml').read_bytes()

    def today(self):
        return re.sub(rb'<Key>[^<]*</Key>', b'<Key>' + self.KEY.encode() + b'</Key>', ANSWER.read_bytes())

    def test_without_the_option_the_file_is_as_before(self):
        result, text = self.render('false')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(text, self.today())

    def test_with_the_option_only_the_size_of_the_efi_partition_differs(self):
        self.assertOnlySize(b'200', *self.render('true'))

    def test_the_own_kernel_run_gets_a_larger_efi_partition(self):
        self.assertOnlySize(b'1024', *self.render('false', own_kernel='true'))

    def assertOnlySize(self, size, result, text):
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        before, after = self.today().splitlines(), text.splitlines()
        self.assertEqual(len(before), len(after))
        changed = [i for i, pair in enumerate(zip(before, after)) if pair[0] != pair[1]]
        self.assertEqual([(before[i].strip(), after[i].strip()) for i in changed],
                         [(b'<Size>512</Size>', b'<Size>' + size + b'</Size>')])
        self.assertEqual(before[changed[0] - 1].strip(), b'<Type>EFI</Type>')

    def test_a_file_without_exactly_one_efi_partition_stops_the_run(self):
        source = ANSWER.read_bytes()
        block = re.search(rb'<CreatePartition [^>]*>(?:(?!</CreatePartition>).)*<Type>EFI</Type>.*?</CreatePartition>',
                          source, re.S)[0]
        for broken in (source.replace(block, b''), source.replace(block, block + block),
                       source.replace(b'<Size>512</Size>', b'<Extend>true</Extend>')):
            for lane in ({'mode': 'true'}, {'mode': 'false', 'own_kernel': 'true'}):
                result, _ = self.render(answer=broken, **lane)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('FAIL', result.stdout)


def refusal_error(need=285, available=170, image=IMAGE):
    # Not the engine's sentence: only the image and the two figures count.
    return f'{image} wants {need} MB; the partition offers {available} MB'


class VerdictTests(engine.LibTestCase):
    BUNDLE = json.dumps({'image': IMAGE, 'digest': 'sha256:' + 'd' * 64})
    ESP = f'esp-size={200 * MIB}\r\nesp-free={170 * MIB + 4096}\r\n'

    def verdict(self, rc='1', error=None, bundle=BUNDLE, esp=ESP, state='failed', step=STEP, raw=None):
        record = {'state': state, 'phaseId': step, 'phase': step, 'error': refusal_error() if error is None else error}
        (self.dir / 'state').write_text(json.dumps(record) if raw is None else raw)
        (self.dir / 'bundle').write_text(bundle)
        (self.dir / 'esp').write_text(esp)
        result = subprocess.run(['python3', str(CHECK), 'esp-refusal', IMAGE, rc,
                                 *(str(self.dir / n) for n in ('state', 'bundle', 'esp'))],
                                text=True, capture_output=True)
        return result.returncode, result.stdout.split(':')[0].strip()

    def test_the_correct_refusal(self):
        self.assertEqual(self.verdict(), (0, 'refused'))
        # Windows may write a little on a mounted ESP.
        for available in (168, 172):
            self.assertEqual(self.verdict(error=refusal_error(available=available)), (0, 'refused'))

    def test_the_engine_accepted_the_image(self):
        self.assertEqual(self.verdict(rc='0'), (3, 'accepted'))
        # It went on, and a later step failed.
        self.assertEqual(self.verdict(step='Getting Linux prepared'), (3, 'other-step'))

    def test_a_failure_for_another_reason(self):
        self.assertEqual(self.verdict(rc='2'), (3, 'usage'))
        self.assertEqual(self.verdict(rc='10'), (3, 'usage'))
        for error in ('this PC has a storage controller that the image does not support',
                      refusal_error(image='ghcr.io/projectbluefin/other:stable'),
                      f'{IMAGE} wants 285 MB', f'{IMAGE} needs 40 GB and 30 GB is free'):
            self.assertEqual(self.verdict(error=error), (3, 'other-reason'), error)

    def test_figures_that_do_not_describe_this_esp(self):
        for need, available in ((285, 100), (285, 175), (170, 170), (40, 285), (150, 170)):
            self.assertEqual(self.verdict(error=refusal_error(need, available)), (3, 'figures'), (need, available))

    def test_a_network_failure_cannot_decide(self):
        # bundle.json is written only after the whole image is there.
        for error in (f'downloading {IMAGE}: dial tcp: i/o timeout', f'{IMAGE}: 285 MB of 170 MB', 'HTTP 503'):
            for bundle in ('', '{}', json.dumps({'image': 'ghcr.io/x/y:z'})):
                self.assertEqual(self.verdict(error=error, bundle=bundle), (4, 'no-image'))

    def test_a_missing_answer_cannot_decide(self):
        self.assertEqual(self.verdict(rc=''), (4, 'no-answer'))
        for raw in ('', 'not json', '[]', '{}'):
            self.assertEqual(self.verdict(raw=raw), (4, 'no-answer'), raw)
        self.assertEqual(self.verdict(state='staged'), (4, 'no-answer'))
        for esp in ('', f'esp-size={200 * MIB}\n', 'esp-free=\n'):
            self.assertEqual(self.verdict(esp=esp), (4, 'no-measurement'), esp)

    def test_the_step_is_the_catalogue_id_of_the_image_step(self):
        ids = [l.split('\t')[0] for l in (engine.ROOT / 'payload/steps.tsv').read_text().splitlines()]
        self.assertIn(STEP, ids)

    def test_a_partition_of_another_size_is_not_a_product_failure(self):
        def size(text):
            (self.dir / 'esp').write_text(text)
            return subprocess.run(['python3', str(CHECK), 'esp-size', str(self.dir / 'esp'), '200'],
                                  capture_output=True).returncode
        self.assertEqual(size(self.ESP), 0)
        for text in (self.ESP.replace(str(200 * MIB), str(512 * MIB)), '', 'esp-free=1\n'):
            self.assertEqual(size(text), 4, text)

    def test_only_the_downloaded_bundle_may_be_new(self):
        snapshot = engine.SNAPSHOT

        def compare(command, before, after):
            (self.dir / 'before').write_text(before)
            (self.dir / 'after').write_text(after)
            return subprocess.run(['python3', str(CHECK), command, str(self.dir / 'before'), str(self.dir / 'after')],
                                  text=True, capture_output=True).returncode

        def add(line):
            return snapshot.replace('snapshot-complete', line + '\r\nsnapshot-complete')
        bundle = 'bundle C:\\wootc\\bundle\\bundle.json 200'
        self.assertEqual(compare('unchanged-but-bundle', snapshot, add(bundle)), 0)
        self.assertEqual(compare('unchanged', snapshot, add(bundle)), 3)
        for line in ('root-disk C:\\wootc\\disks\\root.disk', 'esp EFI\\wootc\\bundle ' + 'b' * 64,
                     'firmware bootsequence            {1}', 'bootmgr bootsequence             {1}'):
            self.assertEqual(compare('unchanged-but-bundle', snapshot, add(bundle + '\r\n' + line)), 3, line)
        for broken in ('', snapshot.replace('snapshot-complete', '')):
            self.assertEqual(compare('unchanged-but-bundle', snapshot, broken), 4)


class LaneTests(engine.LibTestCase):
    """small_esp_refusal_run with a stub guest agent."""
    GUEST = r'''
IMAGE_REF="$DAKOTA"
source "$E2E/lib/small-esp-refusal.sh"
gui_phase1_files_ps() { :; }
qga_powershell() {
    printf '%s\n' "$1" >> "$ARTIFACT_DIR/guest-scripts"
    case "$1" in
        *engine-package:*) echo 'engine-package: C:\bundle' ;;
        *engine-install-staged*) echo engine-install-staged ;;
        *esp-free=*) printf 'esp-size=%s\r\nesp-free=%s\r\n' "$ESP_SIZE" "$ESP_FREE" ;;
        *snapshot-begin*)
            printf '%s\n' "$SNAPSHOT" | sed '$d'
            if [ -e "$ARTIFACT_DIR/ran" ]; then echo 'bundle C:\wootc\bundle\bundle.json 9'; printf '%s' "${CHANGE:-}"; fi
            echo snapshot-complete ;;
        *state-removed*) echo state-removed ;;
        *engine-run-started:*) : > "$ARTIFACT_DIR/ran"; echo engine-run-started: small-esp ;;
        *.rc*) echo "rc=${RC:-1}" ;;
    esac
}
qga_read() {
    case "$1" in
        *state.json) printf '%s' "$STATE" ;;
        *bundle.json) printf '%s' "${BUNDLE:-}" ;;
    esac
}
if small_esp_refusal_run; then echo PROVEN; else echo STOPPED; fi
'''

    def lane(self, **env):
        values = dict(DAKOTA=IMAGE, ESP_SIZE=str(200 * MIB), ESP_FREE=str(170 * MIB), BUNDLE=VerdictTests.BUNDLE,
                      SNAPSHOT=engine.SNAPSHOT.replace('\r', '').strip(),
                      STATE=json.dumps({'state': 'failed', 'phaseId': STEP, 'error': refusal_error()}))
        result = self.bash(self.GUEST, **{**values, **env})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result.stdout, re.findall(r'^PRODUCT_PASS (\S+)$', result.stdout, re.M)

    def test_a_refusal_records_every_result(self):
        out, passes = self.lane()
        self.assertEqual(passes, RESULTS, out)
        self.assertIn('PROVEN', out)
        self.assertNotIn('_FAIL', out)
        scripts = (self.dir / 'guest-scripts').read_text()
        self.assertRegex(scripts, rf'wootc-engine\.exe" install --image {re.escape(IMAGE)} ')
        self.assertNotIn('--signed-by', scripts)
        self.assertNotIn('shutdown', scripts)
        # The last value wins in the batch file: this engine downloads the image.
        self.assertEqual(re.findall(r'^set WOOTC_PRELOAD=(\d)$', scripts, re.M)[-1], '1')

    def test_the_engine_gets_the_time_of_a_download(self):
        out, _ = self.lane(ENGINE_INSTALL_BUDGET='2345', ENGINE_INSTALL_CHECK_BUDGET='1')
        self.assertIn('PROVEN', out)
        self.assertIn('"$ENGINE_INSTALL_BUDGET"', LIB.read_text())

    def test_a_partition_of_another_size_stops_the_run_before_the_engine(self):
        out, passes = self.lane(ESP_SIZE=str(512 * MIB))
        self.assertIn('INFRA_FAIL', out)
        self.assertIn('STOPPED', out)
        self.assertNotIn('PRODUCT_FAIL', out)
        self.assertFalse((self.dir / 'ran').exists())

    def test_each_wrong_outcome_is_red(self):
        for env, kind in ((dict(RC='0', CHANGE='firmware bootsequence {1}\n'), 'PRODUCT_FAIL'),
                          (dict(STATE='{"state":"failed","phaseId":"%s","error":"other"}' % STEP), 'PRODUCT_FAIL'),
                          (dict(CHANGE='esp EFI\\wootc\\x -\n'), 'PRODUCT_FAIL'),
                          (dict(BUNDLE=''), 'INFRA_FAIL'), (dict(STATE=''), 'INFRA_FAIL')):
            with self.subTest(env=env):
                (self.dir / 'ran').unlink(missing_ok=True)
                out, passes = self.lane(**env)
                self.assertIn(kind, out)
                self.assertIn('STOPPED', out)
                self.assertNotEqual(passes, RESULTS)

    def test_the_other_engine_runs_still_do_not_download(self):
        out = self.bash('engine_install_run_ps case wootc-engine.exe install').stdout
        self.assertEqual(re.findall(r'^set WOOTC_PRELOAD=(\d)$', out, re.M), ['0'])


class RunnerTests(engine.LibTestCase):
    """The run ends after the verdicts: no restart, no deployer monitor."""
    def arm(self, **env):
        body = (engine.runner_function('gui_phase1_files_ps')
                + engine.runner_function('gui_install_arm', '\nif [ "$GUI_INSTALL" = true ]; then').rsplit('\nif ', 1)[0])
        result = self.bash(engine.RunnerTests.ARM + r'''
small_esp_refusal_run() { echo REFUSAL; return "${REFUSAL_RC:-0}"; }
wootc_result_finish() { echo FINISH; return "${FINISH_RC:-0}"; }
WOOTC_RESULT_LEDGER=l; WOOTC_FAILURE_LEDGER=f
''' + body + '\ngui_install_arm\necho MONITOR', ENGINE_INSTALL='false', SMALL_ESP_REFUSAL='true', **env)
        return result.returncode, [l for l in result.stdout.splitlines() if l.isupper() and ' ' not in l]

    def test_the_run_ends_green_after_the_verdicts(self):
        self.assertEqual(self.arm(), (0, ['SESSION', 'PACKAGE', 'REFUSAL', 'FINISH']))

    def test_a_red_step_ends_the_run_red(self):
        self.assertEqual(self.arm(REFUSAL_RC='1'), (1, ['SESSION', 'PACKAGE', 'REFUSAL', 'DIAGNOSTICS']))
        self.assertEqual(self.arm(FINISH_RC='1'), (1, ['SESSION', 'PACKAGE', 'REFUSAL', 'FINISH']))

    def required(self):
        source = RUNNER.read_text()
        start = source.index('case "$FIRMWARE_DB" in\n    ""|')
        block = source[start:source.index('wootc_result_init "$WOOTC_RESULT_LEDGER"', start)]
        env = dict(GUI_INSTALL='true', RECOVERY_CHECK='false', RESULT_SCENARIO='full-cycle', GUI_FRONTEND='native',
                   NATIVE_UNELEVATED='1', MSIX_PACKAGE='false', STANDARD_USER='false', REPLACE_WINDOWS='false',
                   REMOVE_WINDOWS='false', WINDOWS_STYLE='on', LUKS_INSTALL='false', ENGINE_INSTALL='false',
                   FIRMWARE_DB='', SMALL_ESP_REFUSAL='true')
        result = subprocess.run(['bash', '-euc', block + '\necho "$RESULT_SCENARIO/$RESULT_REQUIRED"'],
                                text=True, capture_output=True, env=engine.clean_env(**env))
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.strip().split('/')

    def test_a_run_that_skips_one_result_is_red(self):
        scenario, extra = self.required()
        self.assertEqual(extra, '')
        for skipped in [None, *RESULTS]:
            with self.subTest(skipped=skipped), tempfile.TemporaryDirectory() as tmp:
                ledger, legacy = Path(tmp) / 'l', Path(tmp) / 'legacy'
                legacy.write_text('')

                def call(*args):
                    return subprocess.run(['python3', str(E2E / 'lib/results.py'), *args], capture_output=True).returncode
                self.assertEqual(call('init', str(ledger), 'r', '--scenario', scenario), 0)
                for name in RESULTS:
                    if name != skipped:
                        call('record', str(ledger), 'r', '--kind', 'assertion', '--domain', 'product', '--assertion', name)
                self.assertEqual(call('finish', str(ledger), 'r', '--legacy', str(legacy)) == 0, skipped is None)


class WorkflowTests(unittest.TestCase):
    HOSTED = (engine.WORKFLOWS / 'windows-e2e-hosted.yml').read_text()
    NIGHTLY = (engine.WORKFLOWS / 'windows-e2e-nightly.yml').read_text()

    def test_the_input_is_off_by_default(self):
        for text in (self.HOSTED, self.NIGHTLY):
            declared = re.findall(r'^ +small_esp_refusal: \{(.*)\}$', text, re.M)
            self.assertEqual(len(declared), 1)
            self.assertRegex(declared[0], r'\btype: boolean\b.*\bdefault: false\b')

    def test_the_input_reaches_the_flag(self):
        # Null on a schedule, so a scheduled run never takes this lane.
        self.assertRegex(self.NIGHTLY,
                         r"small_esp_refusal: \$\{\{ github\.event\.inputs\.small_esp_refusal == 'true' \}\}")
        name = re.search(r'^ +(\w+): \$\{\{ inputs\.small_esp_refusal \}\}$', self.HOSTED, re.M)[1]
        line = next(l for l in self.HOSTED.splitlines() if '--small-esp-refusal)' in l)
        for value, wanted in (('true', '--small-esp-refusal'), ('false', '')):
            result = subprocess.run(['bash', '-c', f'FLAGS=()\n{line}\necho "${{FLAGS[*]}}"'], text=True,
                                    capture_output=True, env=engine.clean_env(**{name: value}))
            self.assertEqual(result.stdout.strip(), wanted)

    def test_the_records_get_an_artifact_of_their_own(self):
        steps = re.split(r'^ {6}- ', self.HOSTED, flags=re.M)
        sanitizer = next(i for i, step in enumerate(steps) if re.search(r'^ +id: safe_logs$', step, re.M))
        own = [i for i, step in enumerate(steps)
               if 'uses: actions/upload-artifact@' in step and re.search(r'^ +name: small-esp-refusal-', step, re.M)]
        self.assertEqual(len(own), 1)
        self.assertGreater(own[0], sanitizer)
        condition = re.search(r'^ +if: (.*)$', steps[own[0]], re.M)[1]
        self.assertEqual({part.strip() for part in condition.split('&&')},
                         {'always()', 'inputs.small_esp_refusal', "steps.safe_logs.outcome == 'success'"})

    def test_the_lint_job_checks_the_new_file(self):
        self.assertIn('tests/e2e/lib/small-esp-refusal.sh', (engine.WORKFLOWS / 'windows-ci.yml').read_text())


if __name__ == '__main__':
    unittest.main()
