import datetime
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
LIB = ROOT / 'tests/e2e/lib'


class LayerEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.folder = Path(self.temp.name)
        self.ledger = self.folder / 'results.jsonl'
        self.failures = self.folder / 'failures'
        self.started = self.folder / 'started.json'
        self.state = self.folder / 'state.json'
        now = datetime.datetime.now(datetime.timezone.utc)
        self.earliest = (now - datetime.timedelta(minutes=2)).isoformat()
        self.began = (now - datetime.timedelta(minutes=1)).isoformat()
        self.updated = now.isoformat()
        self.started.write_text(json.dumps({'startedAt': self.began, 'image': 'image-ref', 'version': '0.1.0'}))
        self.state.write_text(json.dumps({'state': 'deployed', 'updatedBy': 'wootc-deployer', 'updatedAt': self.updated}))

    def tearDown(self):
        self.temp.cleanup()

    def shell(self, body, **environment):
        script = '''set -Eeuo pipefail
source "$LIB/results.sh"
source "$LIB/layer-evidence.sh"
RED="" GREEN="" YELLOW="" NC=""
source "$LIB/result-runner.sh"
qga_reconnect_cycle() { echo x >> "$RECONNECTS"; return "${RECONNECT_RC:-1}"; }
wootc_result_init "$WOOTC_RESULT_LEDGER" "$RUN_ID" full-cycle
''' + body
        return subprocess.run(['bash', '-c', script], env={**os.environ, 'LIB': str(LIB),
            'WOOTC_RESULT_LEDGER': str(self.ledger), 'RUN_ID': 'current-run', 'IMAGE_REF': 'image-ref',
            'RUN_STARTED_AT': self.earliest, 'STARTED': str(self.started), 'STATE': str(self.state),
            'RECONNECTS': str(self.folder / 'reconnects'), 'ARTIFACT_DIR': str(self.folder),
            'WOOTC_FAILURE_LEDGER': str(self.failures),
            'WOOTC_LAYER_QGA_PAUSE': '0', **environment}, capture_output=True, text=True, timeout=10)

    def rows(self):
        return [json.loads(line) for line in self.ledger.read_text().splitlines()]

    def reconnects(self):
        log = self.folder / 'reconnects'
        return len(log.read_text().split()) if log.exists() else 0

    @staticmethod
    def qga_info():
        return json.dumps({'version': '10.1', 'supported_commands': [
            {'name': name, 'enabled': True} for name in ('guest-info', 'guest-exec', 'guest-exec-status')]})

    def test_source_has_no_guest_request_or_result_mutation(self):
        result = subprocess.run(
            ['bash', '-c', 'source "$1"', 'source', str(LIB / 'layer-evidence.sh')], capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, b'')
        self.assertFalse(self.ledger.exists())

    def test_qga_info_is_only_infrastructure_evidence(self):
        result = self.shell('''qga_call() { [ "$*" = info ] || return 19; printf '%s' "$INFO"; }
wootc_layer_qga
''', INFO=self.qga_info())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.rows()[-1]['assertionId'], 'layer-qga-control')
        self.assertEqual(self.rows()[-1]['domain'], 'infrastructure')
        self.assertEqual(len(self.rows()), 2)

    def test_failed_guest_info_cannot_pass_on_valid_looking_output(self):
        result = self.shell('''qga_call() { printf '%s' "$INFO"; return 42; }
wootc_layer_qga
''', INFO=self.qga_info())
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.rows()[-1]['kind'], 'failure')
        self.assertEqual(self.rows()[-1]['domain'], 'infrastructure')

    def test_slow_guest_info_is_asked_again_with_a_wider_budget(self):
        # A just-booted Win10 guest missed one 5 s window (run 48738489666).
        result = self.shell('''calls="$WORK/calls"
qga_call() {
    echo "$WOOTC_QGA_CALL_TIMEOUT" >> "$calls"
    [ "$(wc -l < "$calls")" -ge 3 ] || return 124
    printf '%s' "$INFO"
}
wootc_layer_qga
''', INFO=self.qga_info(), WORK=str(self.folder))
        self.assertEqual(result.returncode, 0, result.stderr)
        budgets = (self.folder / 'calls').read_text().split()
        self.assertEqual(budgets, ['10', '10', '10'])
        self.assertEqual(self.rows()[-1]['kind'], 'assertion')
        self.assertEqual(len(self.rows()), 2)

    def test_guest_info_that_never_answers_is_bounded_and_recorded(self):
        result = self.shell('''calls="$WORK/calls"
qga_call() { echo x >> "$calls"; return 124; }
wootc_layer_qga
''', WORK=str(self.folder))
        self.assertNotEqual(result.returncode, 0)
        # Six tries, one reconnect, one last question.
        self.assertEqual(len((self.folder / 'calls').read_text().split()), 7)
        self.assertEqual(self.reconnects(), 1)
        self.assertEqual(self.rows()[-1]['kind'], 'failure')
        self.assertIn('guest-info-unavailable', self.rows()[-1]['message'])

    def test_guest_info_that_answers_after_one_reconnect_passes_with_a_warning(self):
        result = self.shell('''qga_call() {
    [ -e "$RECONNECTS" ] || { echo 'QGA: timed out' >&2; return 124; }
    printf '%s' "$INFO"
}
wootc_layer_qga
''', INFO=self.qga_info(), RECONNECT_RC='0')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.reconnects(), 1)
        self.assertRegex(result.stdout, r'\[WARN\].*reconnect')
        self.assertEqual(self.rows()[-1]['kind'], 'assertion')
        self.assertEqual(len(self.rows()), 2)
        self.assertFalse(self.failures.exists())
        probe = (self.folder / 'guest-info-probe.txt').read_text().splitlines()
        self.assertEqual(sum('exit 124' in line and 'QGA: timed out' in line for line in probe), 6)

    def test_silent_guest_info_leaves_one_redacted_reason_that_the_report_names(self):
        key = '-'.join(['123456'] * 8)
        result = self.shell('''qga_call() {
    printf '%s' "$INFO"
    printf 'QGA: cannot open socket\nfixture-secret! %s\n' "$KEY" >&2
    return 42
}
rc=0
wootc_layer_qga || rc=$?
[ "$rc" -ne 0 ] || exit 90
WOOTC_LAST_STEP='Waiting for positive Windows identity...'
wootc_report_failure 1
''', INFO=self.qga_info(), KEY=key, WOOTC_E2E_ADMIN_PASSWORD='fixture-secret!')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.reconnects(), 1)
        failures = [row for row in self.rows() if row.get('kind') == 'failure']
        self.assertEqual([row['domain'] for row in failures], ['infrastructure'])
        lines = self.failures.read_text().splitlines()
        self.assertEqual(len(lines), 1)
        for part in ('qga-control', 'guest-info-unavailable', '7 attempts', 'exit 42',
                     'QGA: cannot open socket', 'reconnect'):
            self.assertIn(part, lines[0])
        self.assertIn('[FAIL] ' + lines[0], result.stderr)
        self.assertIn('first failure: ' + lines[0], result.stdout)
        self.assertNotIn('no failure ledger entry recorded', result.stdout)
        probe = (self.folder / 'guest-info-probe.txt').read_text()
        everything = result.stdout + result.stderr + probe + lines[0] + self.ledger.read_text()
        self.assertNotIn('fixture-secret!', everything)
        self.assertNotIn(key, everything)

    def test_rejected_guest_info_gets_no_reconnect(self):
        result = self.shell('''qga_call() { printf '{}'; }
wootc_layer_qga
''')
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.reconnects(), 0)
        self.assertIn('guest-info-rejected', self.failures.read_text())

    def test_layer_failure_needs_no_failure_ledger(self):
        result = self.shell('''unset WOOTC_FAILURE_LEDGER
wootc_layer_failure deployer product lifecycle-failed
''')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertRegex(result.stderr, r'\[FAIL\].*deployer.*lifecycle-failed')
        self.assertEqual(self.rows()[-1]['domain'], 'product')

    def test_runner_names_a_failed_oem_handoff_record(self):
        runner = (LIB.parent / 'run-e2e.sh').read_text()
        sites = [line for line in runner.splitlines() if 'wootc_layer_oem "$BARRIER_MARK" ||' in line]
        self.assertEqual(len(sites), 2)
        for site in sites:
            result = self.shell('''capture_vm_diagnostics() { :; }
wootc_layer_oem() { return 1; }
BARRIER_MARK=current-run
''' + site)
            self.assertEqual(result.returncode, 1)
            self.assertEqual(len(self.failures.read_text().splitlines()), 1)
            self.assertEqual(self.rows()[-1]['domain'], 'infrastructure')
            self.failures.unlink()
            self.ledger.unlink()

    def test_ping_or_disabled_command_inventory_is_not_transport_contract(self):
        result = self.shell('''qga_call() { printf '%s' '{"version":"10","supported_commands":[{"name":"guest-ping","enabled":true}]}'; }
wootc_layer_qga
''')
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.rows()[-1]['assertionId'], 'layer-qga-control')
        self.assertEqual(self.rows()[-1]['kind'], 'failure')

    def test_stale_oem_marker_never_records_staging(self):
        result = self.shell('wootc_layer_oem old-run\n')
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(len(self.rows()), 1)

    def test_current_timestamps_without_reset_and_handoff_are_not_deployment_identity(self):
        result = self.shell('wootc_layer_deployer oem "$RUN_ID" "$STARTED" "$STATE"\n')
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.rows()[-1]['domain'], 'infrastructure')
        self.assertEqual(self.rows()[-1]['kind'], 'failure')

    def test_bound_oem_deployer_observation_never_satisfies_full_cycle(self):
        result = self.shell('''wootc_layer_reset_observed
wootc_layer_oem "$RUN_ID"
wootc_layer_deployer oem "$RUN_ID" "$STARTED" "$STATE"
: > "${STATE}.legacy"
wootc_result_finish "$WOOTC_RESULT_LEDGER" "$RUN_ID" "${STATE}.legacy" '' "$IMAGE_REF"
''')
        self.assertNotEqual(result.returncode, 0)
        rows = self.rows()
        self.assertEqual(rows[-2]['assertionId'], 'layer-deployer')
        self.assertEqual(rows[-1]['productVerdict'], 'unknown')
        self.assertIn('deployed', rows[-1]['missingAssertions'])
        self.assertIn('linux-root', rows[-1]['missingAssertions'])

    def test_gui_route_reuses_authenticated_current_result_not_fake_oem(self):
        result = self.shell('''wootc_layer_reset_observed
wootc_result_record "$WOOTC_RESULT_LEDGER" "$RUN_ID" assertion product gui-install '' authenticated-current-receipt
wootc_layer_deployer gui '' "$STARTED" "$STATE"
''')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.rows()[-1]['assertionId'], 'layer-deployer')
        self.assertFalse(any(row.get('assertionId') == 'layer-windows-oem' for row in self.rows()))

    ENGINE_ARMED = '''wootc_result_record "$WOOTC_RESULT_LEDGER" "$RUN_ID" assertion product engine-install-armed '' exited-0
'''
    GUI_INSTALLED = '''wootc_result_record "$WOOTC_RESULT_LEDGER" "$RUN_ID" assertion product gui-install '' receipt
'''
    RESET = 'wootc_layer_reset_observed\n'

    def deployer(self, route, before, marker=''):
        """One deployer handoff on fresh ledgers, after the steps in <before>."""
        self.ledger.unlink(missing_ok=True)
        self.failures.unlink(missing_ok=True)
        return self.shell(before + 'wootc_layer_deployer "$ROUTE" "$MARKER" "$STARTED" "$STATE"\n',
                          ROUTE=route, MARKER=marker)

    def assertRejected(self, result, code, domain='infrastructure'):
        self.assertNotEqual(result.returncode, 0)
        lines = self.failures.read_text().splitlines()
        self.assertEqual(len(lines), 1, lines)
        self.assertRegex(lines[0], rf'\b{code}$')
        failures = [row for row in self.rows() if row['kind'] == 'failure']
        self.assertEqual([(row['domain'], row['assertionId']) for row in failures], [(domain, 'layer-deployer')])
        self.assertIn(code, failures[0]['message'])

    def test_engine_route_needs_the_current_engine_install(self):
        result = self.deployer('engine', self.RESET + self.ENGINE_ARMED)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.rows()[-1]['kind'], self.rows()[-1]['assertionId']), ('assertion', 'layer-deployer'))
        self.assertFalse(any(row.get('assertionId') == 'gui-install' for row in self.rows()))
        for name, before, marker in (
                ('no install', self.RESET, ''),
                ('only the app window', self.RESET + self.GUI_INSTALLED, ''),
                ('before the last reset', self.RESET + self.ENGINE_ARMED + self.RESET, ''),
                ('no reset', self.ENGINE_ARMED, ''),
                ('a marker', self.RESET + self.ENGINE_ARMED, 'current-run')):
            with self.subTest(name):
                self.assertRejected(self.deployer('engine', before, marker), 'no-current-handoff')

    def test_the_other_routes_refuse_the_engine_install(self):
        for route, marker in (('gui', ''), ('oem', 'current-run')):
            with self.subTest(route):
                self.assertRejected(self.deployer(route, self.RESET + self.ENGINE_ARMED, marker), 'no-current-handoff')

    def test_a_rejected_handoff_names_a_fixed_reason_and_no_guest_data(self):
        now = datetime.datetime.now(datetime.timezone.utc)
        old = (now - datetime.timedelta(days=1)).isoformat()
        secret = 'do-not-publish'
        started = {'startedAt': self.began, 'image': 'image-ref'}
        state = {'state': 'deployed', 'updatedBy': 'wootc-deployer', 'updatedAt': self.updated, 'error': secret}
        for code, domain, new_started, new_state in (
                ('image-mismatch', 'infrastructure', {**started, 'image': secret}, state),
                ('stale-or-misordered-time', 'infrastructure', {**started, 'startedAt': old}, state),
                ('stale-or-misordered-time', 'infrastructure', started, {**state, 'updatedAt': old}),
                ('wrong-lifecycle-writer', 'infrastructure', started, {**state, 'updatedBy': secret}),
                ('no-lifecycle-state', 'infrastructure', started, {**state, 'state': secret}),
                ('lifecycle-failed', 'product', started, {**state, 'state': 'failed'}),
                ('evidence-unreadable', 'infrastructure', {**started, 'startedAt': secret}, state),
                ('evidence-unreadable', 'infrastructure', started, secret),
                ('evidence-unreadable', 'infrastructure', None, state)):
            with self.subTest(code=code, started=new_started, state=new_state):
                self.started.write_text('' if new_started is None else json.dumps(new_started))
                self.state.write_text(new_state if isinstance(new_state, str) else json.dumps(new_state))
                result = self.deployer('engine', self.RESET + self.ENGINE_ARMED)
                self.assertRejected(result, code, domain)
                self.assertNotIn(secret, result.stdout + result.stderr + self.failures.read_text()
                                 + self.ledger.read_text())

    def test_a_validator_without_an_answer_is_still_named(self):
        self.assertRejected(self.deployer('engine', self.RESET + self.ENGINE_ARMED
                                          + 'python3() { echo do-not-publish; return 1; }\n'
                                          + 'wootc_result_record() { command python3 "$LIB/results.py" record "$1" "$2"'
                                          + ' --kind "$3" --domain "$4" --assertion "$5" --message "$7"; }\n'),
                            'evidence-unreadable')

    def test_reset_invalidates_older_handoff(self):
        result = self.shell('''wootc_layer_reset_observed
wootc_layer_oem "$RUN_ID"
wootc_layer_reset_observed
wootc_layer_deployer oem "$RUN_ID" "$STARTED" "$STATE"
''')
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.rows()[-1]['domain'], 'infrastructure')

    def test_observed_failed_deployer_is_product_failure_without_raw_error(self):
        self.state.write_text(json.dumps({'state': 'failed', 'updatedBy': 'wootc-deployer',
            'updatedAt': self.updated, 'error': 'password=do-not-publish'}))
        result = self.shell('''wootc_layer_reset_observed
wootc_layer_oem "$RUN_ID"
wootc_layer_deployer oem "$RUN_ID" "$STARTED" "$STATE"
''')
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.rows()[-1]['domain'], 'product')
        self.assertEqual(self.rows()[-1]['kind'], 'failure')
        self.assertEqual(self.rows()[-1]['assertionId'], 'layer-deployer')
        self.assertNotIn('do-not-publish', self.ledger.read_text() + result.stderr)

    def test_wrong_image_refuses_despite_current_oem(self):
        self.started.write_text(json.dumps({'startedAt': self.began, 'image': 'other-image'}))
        result = self.shell('''wootc_layer_reset_observed
wootc_layer_oem "$RUN_ID"
wootc_layer_deployer oem "$RUN_ID" "$STARTED" "$STATE"
''')
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.rows()[-1]['domain'], 'infrastructure')

    def test_stale_future_or_wrong_writer_lifecycle_is_not_current_run_evidence(self):
        now = datetime.datetime.now(datetime.timezone.utc)
        cases = [
            ((now - datetime.timedelta(days=1)).isoformat(), self.updated, 'wootc-deployer'),
            (self.began, (now - datetime.timedelta(days=1)).isoformat(), 'wootc-deployer'),
            (self.began, (now + datetime.timedelta(days=1)).isoformat(), 'wootc-deployer'),
            (self.began, self.updated, 'windows-staging'),
        ]
        for began, updated, writer in cases:
            with self.subTest(began=began, updated=updated, writer=writer):
                self.ledger.unlink(missing_ok=True)
                self.started.write_text(json.dumps({'startedAt': began, 'image': 'image-ref'}))
                self.state.write_text(json.dumps({'state': 'deployed', 'updatedBy': writer, 'updatedAt': updated}))
                result = self.shell('''wootc_layer_reset_observed
wootc_layer_oem "$RUN_ID"
wootc_layer_deployer oem "$RUN_ID" "$STARTED" "$STATE"
''')
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(self.rows()[-1]['domain'], 'infrastructure')


if __name__ == '__main__':
    unittest.main()
