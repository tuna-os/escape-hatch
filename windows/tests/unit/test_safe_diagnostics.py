#!/usr/bin/env python3
import importlib.util
import json
from pathlib import Path
import re
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location('safe_log', ROOT / 'tests/e2e/safe-log.py')
SAFE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(SAFE)
# Synthetic format example; never derived from an actual protector.
SYNTHETIC = '-'.join(['000000'] * 8)


RUNNER = (ROOT / 'tests/e2e/run-e2e.sh').read_text()


def runner_function(name):
    start = RUNNER.index(f'\n{name}() {{\n') + 1
    return RUNNER[start:RUNNER.index('\n}\n', start) + 3]


def storage_wait_script(directory):
    """The runner's storage wait on a fake clock: sleep advances it."""
    return f'''set -Eeuo pipefail
SCRIPT_DIR='{ROOT}/tests/e2e'; ARTIFACT_DIR='{directory}'
RED=''; GREEN=''; YELLOW=''; NC=''
source "$SCRIPT_DIR/lib/result-runner.sh"
source "$SCRIPT_DIR/lib/diagnostics.sh"
WOOTC_GUEST_ROOT=''
echo 1000 > "$ARTIFACT_DIR/clock"
date() {{ cat "$ARTIFACT_DIR/clock"; }}
sleep() {{ echo "$(( $(cat "$ARTIFACT_DIR/clock") + $1 ))" > "$ARTIFACT_DIR/clock"; }}
''' + ''.join(runner_function(name) for name in (
        'guest_wootc_root', 'guest_wootc_root_wait', 'guest_wootc_root_reason'))


class SafeDiagnosticsTests(unittest.TestCase):
    def test_workflow_annotations_pass_through_the_log_filter(self):
        annotations = (
            '::error title=MSIX checklist item 4::diagnostic\n'
            '::notice title=MSIX checklist item 7::diagnostic\n'
        )
        result = subprocess.run(
            ['python3', str(ROOT / 'tests/e2e/safe-log.py')],
            input=annotations.encode(), capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.decode(), annotations)

    def test_actual_mixed_transcript_and_stream_refuse_password(self):
        raw = b'UTF8 OEM header\n' + ('native recovery ' + SYNTHETIC + '\r\nnext line\r\n').encode('utf-16le')
        result = subprocess.run(['python3', str(ROOT / 'tests/e2e/safe-log.py')], input=raw, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        text = result.stdout.decode()
        self.assertNotIn(SYNTHETIC, text)
        self.assertNotIn('\x00', text)
        self.assertIn('UTF8 OEM header', text)
        self.assertIn('native recovery [REDACTED recovery password]', text)
        self.assertIn('next line', text)

    def test_nul_interleaving_and_flat_password_are_removed(self):
        for raw in [SYNTHETIC.encode(), SYNTHETIC.encode('utf-16le'), SYNTHETIC.encode('utf-16be'), b'X' + (SYNTHETIC + '\r\n').encode('utf-16le'), ('000000' * 8).encode()]:
            self.assertIn('[REDACTED recovery password]', SAFE.normalize(raw))
        self.assertEqual(SAFE.normalize('ProtectionOff café\r\n'.encode('utf-16le')), 'ProtectionOff café\n')

    def test_actual_missing_log_reader_does_not_create_oem_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            body = f'''set -euo pipefail
SCRIPT_DIR='{ROOT}/tests/e2e'
source "$SCRIPT_DIR/lib/diagnostics.sh"
qga_read() {{ printf 'missing file native %s\\n' '{SYNTHETIC}' >&2; return 1; }}
OEM_FAILURE=$(qga_safe_log 'C:\\OEM\\e2e-setup-failed.txt' 2>/dev/null || true)
[ -z "$OEM_FAILURE" ]
qga_safe_log missing > '{directory}/stdout' 2> '{directory}/stderr' || true
'''
            result = subprocess.run(['bash', '-c', body], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual((Path(directory) / 'stdout').read_text(), '')
            text = (Path(directory) / 'stderr').read_text()
            self.assertNotIn(SYNTHETIC, text)
            self.assertIn('missing file', text)

    def test_artifact_tree_preserves_binary_and_refuses_link(self):
        with tempfile.TemporaryDirectory() as directory:
            p = Path(directory)
            (p / 'oem.log').write_bytes(('native ' + SYNTHETIC).encode('utf-16le'))
            (p / 'frame.png').write_bytes(b'\x89PNG\r\n\x1a\n\x00binary unchanged')
            (p / 'transcript-without-suffix').write_bytes(b'X' + SYNTHETIC.encode('utf-16le'))
            (p / 'native-output.bin').write_bytes(SYNTHETIC.encode('utf-16be'))
            (p / 'error.json').write_text(json.dumps({'message': SYNTHETIC}))
            result = subprocess.run(['python3', str(ROOT / 'tests/e2e/safe-log.py'), '--tree', directory])
            self.assertEqual(result.returncode, 0)
            self.assertNotIn(SYNTHETIC, (p / 'oem.log').read_text())
            self.assertNotIn(SYNTHETIC, (p / 'transcript-without-suffix').read_text())
            self.assertNotIn(SYNTHETIC, (p / 'error.json').read_text())
            self.assertNotIn(SYNTHETIC, (p / 'native-output.bin').read_text())
            self.assertEqual((p / 'frame.png').read_bytes(), b'\x89PNG\r\n\x1a\n\x00binary unchanged')
            (p / 'unsafe.log').symlink_to(p / 'oem.log')
            result = subprocess.run(['python3', str(ROOT / 'tests/e2e/safe-log.py'), '--tree', directory], capture_output=True)
            self.assertNotEqual(result.returncode, 0)

    def test_upload_gate_refuses_a_failed_actual_sanitizer(self):
        workflow = (ROOT.parent / '.github/workflows/windows-e2e-hosted.yml').read_text()
        sanitizer = workflow.index('id: safe_logs')
        upload = workflow.index('uses: actions/upload-artifact', sanitizer)
        self.assertIn("if: always() && steps.safe_logs.outcome == 'success'", workflow[upload:upload + 200])
        self.assertIn('python3 tests/e2e/safe-log.py --tree /tmp/evidence', workflow[sanitizer:upload])
        with tempfile.TemporaryDirectory() as directory:
            p = Path(directory)
            (p / 'linked.log').symlink_to(p / 'target')
            result = subprocess.run(['python3', str(ROOT / 'tests/e2e/safe-log.py'), '--tree', directory], capture_output=True)
            self.assertNotEqual(result.returncode, 0)

    def test_msix_results_are_a_small_artifact_of_their_own(self):
        workflow = (ROOT.parent / '.github/workflows/windows-e2e-hosted.yml').read_text()
        steps = re.split(r'^ {6}- ', workflow, flags=re.M)
        sanitizer = next(i for i, step in enumerate(steps) if re.search(r'^ +id: safe_logs$', step, re.M))
        own = [i for i, step in enumerate(steps)
               if 'uses: actions/upload-artifact@' in step and re.search(r'^ +name: msix-results-', step, re.M)]
        self.assertEqual(len(own), 1)
        upload = steps[own[0]]
        record = next(i for i, step in enumerate(steps) if step.startswith('name: Record the MSIX package version'))
        self.assertTrue(sanitizer < record < own[0])
        for step in (steps[record], upload):
            condition = re.search(r'^ +if: (.*)$', step, re.M)[1]
            self.assertEqual({part.strip() for part in condition.split('&&')},
                             {'always()', 'inputs.msix_package', "steps.safe_logs.outcome == 'success'"})
        self.assertIn('name: msix-results-${{ inputs.case_name || \'run\' }}-${{ github.run_id }}-${{ github.run_attempt }}', upload)
        paths = re.search(r'^ +path: \|\n((?: {12}.*\n)+)', upload, re.M)[1].split()
        self.assertEqual(paths, ['/tmp/evidence/*/msix-checklist.txt', '/tmp/evidence/*/msix-checklist-reasons.txt',
                                 '/tmp/evidence/*/results.jsonl',
                                 '/tmp/evidence/*/msix-usb-evidence.txt', '/tmp/evidence/msix-package-version.txt',
                                 '/tmp/evidence/*/msix-usb-boot/screen.png',
                                 '/tmp/evidence/*/msix-usb-boot/screen.ppm',
                                 '/tmp/evidence/*/msix-gui-*.png', '/tmp/evidence/*/msix-gui-*.ppm'])

    def test_msix_package_version_comes_from_the_console_log(self):
        workflow = (ROOT.parent / '.github/workflows/windows-e2e-hosted.yml').read_text()
        start = workflow.index('- name: Record the MSIX package version')
        script = workflow[start:workflow.index('\n      - ', start)].split('run: |\n', 1)[1]
        identity = 'msix-identity: EscapeHatch.EscapeHatch Family CN=Publisher 0.0.1.0'
        for log, expected in ((f'x\n    native: {identity}\r\n    native: uac: y\n', identity + '\n'),
                              ('no identity\n', ''), (None, '')):
            with tempfile.TemporaryDirectory() as directory:
                if log is not None:
                    (Path(directory) / 'run-e2e-console.log').write_text(log)
                result = subprocess.run(['bash', '-eo', 'pipefail', '-c', script.replace('/tmp/evidence', directory)],
                                        capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual((Path(directory) / 'msix-package-version.txt').read_bytes().decode(), expected)

    def shell(self, identity=True, drive='F', root_rc=0):
        with tempfile.TemporaryDirectory() as directory:
            p = Path(directory)
            raw = p / 'raw'
            raw.write_bytes(('native ' + SYNTHETIC).encode('utf-16le'))
            body = f'''set -euo pipefail
SCRIPT_DIR='{ROOT}/tests/e2e'; ARTIFACT_DIR='{p}'; WOOTC_GUEST_ROOT='C:'
source "$SCRIPT_DIR/lib/diagnostics.sh"
qga_windows_probe() {{ {'true' if identity else 'false'}; }}
qga_powershell() {{
  printf '%s\\n' "$1" >> "$ARTIFACT_DIR/calls"
  if [[ "$1" == *Get-PSDrive* ]]; then [[ "$1" == *'-PathType Leaf'* && "$1" == *'wootc\\disks\\root.disk'* ]] || {{ echo CF; return; }}; printf '%s\\n' '{drive}'; return {root_rc};
  else printf '%s\\n' '{{"protectionStatus":"Off","protectors":[{{"type":"RecoveryPassword","id":"synthetic-id"}}]}}'; fi
}}
qga_read() {{ printf '%s\\n' "$1" >> "$ARTIFACT_DIR/read-paths"; cat '{raw}'; }}
if collect_windows_diagnostic_metadata; then
 qga_safe_log "$WOOTC_GUEST_ROOT\\wootc\\logs\\deployer.log" > "$ARTIFACT_DIR/deployer.log"
fi
'''
            result = subprocess.run(['bash', '-c', body], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            return {f.name: f.read_text(errors='replace') for f in p.iterdir() if f.name != 'raw'}

    def test_actual_collector_discovers_f_and_selects_only_safe_metadata(self):
        files = self.shell()
        self.assertEqual(files['storage-root.txt'].strip(), 'F:')
        self.assertEqual(files['read-paths'].strip(), 'F:\\wootc\\logs\\deployer.log')
        self.assertNotIn(SYNTHETIC, files['deployer.log'])
        commands = files['calls']
        self.assertNotIn('.RecoveryPassword', commands)
        self.assertIn('KeyProtectorType', commands)
        self.assertIn('KeyProtectorId', commands)
        self.assertEqual(json.loads(files['bitlocker-metadata.json'])['protectionStatus'], 'Off')

    def test_actual_runner_root_consumer_uses_the_same_disk_query(self):
        runner = (ROOT / 'tests/e2e/run-e2e.sh').read_text()
        start = runner.index('guest_wootc_root() {')
        function = runner[start:runner.index('\n}\n', start) + 3]
        body = f'''set -euo pipefail
SCRIPT_DIR='{ROOT}/tests/e2e'
source "$SCRIPT_DIR/lib/diagnostics.sh"
WOOTC_GUEST_ROOT=''
qga_powershell() {{
 [[ "$1" == *'-PathType Leaf'* && "$1" == *'wootc\\disks\\root.disk'* ]] || {{ echo C; return; }}
 echo F
}}
{function}
[ "$(guest_wootc_root)" = 'F:' ]
qga_powershell() {{ echo CF; }}
if value=$(guest_wootc_root); then exit 17; fi
[ -z "$value" ]
qga_powershell() {{ echo F; return 42; }}
if value=$(guest_wootc_root); then exit 18; fi
[ -z "$value" ]
qga_powershell() {{ :; }}
if value=$(guest_wootc_root); then exit 19; fi
[ -z "$value" ]
'''
        result = subprocess.run(['bash', '-c', body], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_actual_phase2_consumer_refuses_before_vdl_or_bcd_mutation(self):
        start = RUNNER.index('_phase2_root=$(guest_wootc_root_wait 120)')
        end = RUNNER.index('# PowerShell parses a bare', start)
        body = RUNNER[start:end]
        for output, status in [('CF', 0), ('F', 42), ('', 0)]:
            with tempfile.TemporaryDirectory() as directory:
                script = storage_wait_script(directory) + f'''
qga_current_storage_root() {{ printf '%s' '{output}'; return {status}; }}
infra_fail() {{ echo 'REFUSED' "$@"; }}
fail() {{ echo 'REFUSED'; }}
qga_read() {{ echo 'UNSAFE_READ' >&2; }}
qga_powershell() {{ echo 'UNSAFE_MUTATION' >&2; }}
''' + body
                result = subprocess.run(['bash', '-c', script], capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('REFUSED', result.stdout)
            self.assertIn(f'(exit {status})', result.stdout)
            self.assertNotIn('UNSAFE', result.stderr)

    def storage_wait(self, stub, tail):
        with tempfile.TemporaryDirectory() as directory:
            result = subprocess.run(['bash', '-c', storage_wait_script(directory) + stub + tail],
                                    capture_output=True, text=True)
            files = {f.name: f.read_text() for f in Path(directory).iterdir()}
        return result, files

    def test_one_missed_storage_answer_is_asked_again(self):
        result, files = self.storage_wait('''
qga_powershell() {
 echo "$WOOTC_QGA_CALL_TIMEOUT" >> "$ARTIFACT_DIR/calls"
 [ "$(wc -l < "$ARTIFACT_DIR/calls")" -gt 1 ] || { echo 'QGA: no reply' >&2; return 42; }
 echo F
}
''', 'guest_wootc_root_wait 120\n')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, 'F:')
        self.assertEqual(files['calls'].split(), ['30', '30'])
        self.assertEqual(files['clock'].strip(), '1005')
        self.assertIn('did not answer (exit 42): QGA: no reply', files['storage-root-probe.txt'])

    def test_storage_wait_refuses_within_its_budget_and_keeps_the_reason(self):
        cases = [
            ('echo CF', 'unavailable or ambiguous', '(exit 0)'),
            ('echo F:', 'unavailable or ambiguous', '(exit 0)'),
            (':', 'unavailable or ambiguous', '(exit 0)'),
            ('echo F; echo "Actual storage root is unavailable" >&2; return 1', 'query failed', '(exit 1)'),
            ('return 124', 'did not answer', '(exit 124)'),
        ]
        for command, words, code in cases:
            with self.subTest(command=command):
                result, files = self.storage_wait(f'''
qga_powershell() {{ echo "$WOOTC_QGA_CALL_TIMEOUT" >> "$ARTIFACT_DIR/calls"; {command}; }}
''', '''
if value=$(WOOTC_STORAGE_ROOT_PAUSE_S=20 guest_wootc_root_wait 50); then exit 17; fi
[ -z "$value" ]
guest_wootc_root_reason
''')
                self.assertEqual(result.returncode, 0, result.stderr)
                # 50, 30 and 10 seconds are left at the three attempts.
                self.assertEqual(files['calls'].split(), ['30', '30', '10'])
                self.assertEqual(files['clock'].strip(), '1050')
                self.assertIn('3 attempts', result.stdout)
                self.assertIn(words, result.stdout)
                self.assertIn(code, result.stdout)
                self.assertNotIn('\n', result.stdout.strip())

    def test_storage_wait_removes_secrets_from_the_reason(self):
        result, files = self.storage_wait(f'''
STANDARD_USER_ADMIN_PASSWORD=synthetic-pw
qga_powershell() {{ printf 'key {SYNTHETIC}\\r\\npw synthetic-pw end\\n' >&2; return 1; }}
''', '''
guest_wootc_root_wait 5 || true
guest_wootc_root_reason
''')
        self.assertEqual(result.returncode, 0, result.stderr)
        for text in (result.stdout, files['storage-root-probe.txt']):
            self.assertNotIn(SYNTHETIC, text)
            self.assertNotIn('synthetic-pw', text)
            self.assertIn('pw (removed) end', text)

    def test_seed_failure_names_the_attempts_and_the_last_reason(self):
        result, _ = self.storage_wait('''
step() { :; }
fail() { echo "FAIL $*"; }
migration_seed() { echo SEEDED; }
qga_powershell() { echo 'QGA: no reply' >&2; return 42; }
''' + runner_function('seed_user_data'), 'seed_user_data || echo "status $?"\n')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertRegex(result.stdout, r'FAIL .*24 attempts.*did not answer \(exit 42\): QGA: no reply')
        self.assertIn('status 1', result.stdout)
        self.assertNotIn('SEEDED', result.stdout)

    def test_wrong_identity_or_ambiguous_drives_cannot_use_cached_c(self):
        wrong = self.shell(identity=False)
        self.assertNotIn('calls', wrong)
        self.assertNotIn('read-paths', wrong)
        ambiguous = self.shell(drive='CF')
        self.assertNotIn('bitlocker-metadata.json', ambiguous)
        self.assertNotIn('read-paths', ambiguous)
        self.assertIn('ambiguous', ambiguous['storage-root.txt'])
        failed = self.shell(root_rc=42)
        self.assertNotIn('read-paths', failed)
        self.assertIn('unavailable', failed['storage-root.txt'])


if __name__ == '__main__':
    unittest.main()
