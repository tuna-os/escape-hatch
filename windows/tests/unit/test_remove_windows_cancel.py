#!/usr/bin/env python3
"""The cancelled "Remove Windows" stage (--interrupt-removal cancel, #949):
its wiring from the nightly workflow to run-e2e.sh, and the order of
rw_cancel_check in lib/remove-windows.sh, run against a stubbed guest."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
E2E = ROOT / 'tests/e2e'
WORKFLOWS = ROOT.parent / '.github/workflows'
C = 'aaaaaaaa-0000-0000-0000-000000000001'
GPT = json.dumps({'partitiontable': {'partitions': [{'uuid': C, 'type': 'ebd0', 'start': 1, 'size': 2}]}})

STUBS = r'''
step() { :; }; info() { :; }
product_fail() { echo "FAIL $*"; }
product_pass() { echo "PASS $1"; }
infra_fail() { echo "INFRA $*"; }
graduation_restart_into_linux() { echo "to-linux"; }
graduation_back_to_windows() { echo "to-windows"; return "${BACK_RC:-0}"; }
qga_wait_down() { :; }
vm_screendump() { echo "picture $1"; }
'''


def run_cancel(after_exit='3', back_rc='0'):
    with tempfile.TemporaryDirectory() as tmp:
        (Path(tmp) / 'linux-graduation-room.json').write_text(json.dumps({'sourceCPartitionGuid': C}))
        script = STUBS + '''
source "$SCRIPT_DIR/lib/remove-windows.sh"
rw_wait_linux() { echo "linux-up"; }
rw_linux_sh() {
    case "$1" in
        *"run --resume"*) echo "unconfirmed-run" >&2; echo "exit=$AFTER_EXIT" ;;
        *) printf 'cmdline=root=UUID=r\\ngpt=%s\\nstate=absent\\n' "$GPT" ;;
    esac
}
rw_cancel_check guid root reset; echo "rc=$?"
'''
        env = dict(os.environ, SCRIPT_DIR=str(E2E), ARTIFACT_DIR=tmp, GPT=GPT,
                   AFTER_EXIT=after_exit, BACK_RC=back_rc)
        return subprocess.run(['bash', '-c', script], env=env, capture_output=True, text=True, check=True).stdout


class CancelledRemovalTests(unittest.TestCase):
    def test_both_systems_start_after_a_cancel(self):
        out = run_cancel()
        order = ['picture windows-removal-cancelled-linux', 'to-windows',
                 'picture windows-removal-cancelled-windows', 'to-linux', 'linux-up',
                 'PASS windows-removal-cancelled', 'rc=0']
        positions = [out.index(line) for line in order]
        self.assertEqual(positions, sorted(positions), out)

    def test_a_removal_that_ran_is_a_failure(self):
        out = run_cancel(after_exit='10')
        self.assertIn('FAIL', out)
        self.assertNotIn('PASS', out)

    def test_no_windows_stops_the_run(self):
        out = run_cancel(back_rc='1')
        self.assertIn('rc=1', out)
        self.assertNotIn('PASS', out)

    def test_the_stage_is_opt_in_and_wired(self):
        nightly = (WORKFLOWS / 'windows-e2e-nightly.yml').read_text()
        hosted = (WORKFLOWS / 'windows-e2e-hosted.yml').read_text()
        self.assertIn('interrupt_removal: ${{ github.event.inputs.interrupt_removal || \'none\' }}', nightly)
        self.assertIn('options: [none, cancel, power-loss]', nightly)
        self.assertIn('WOOTC_E2E_INTERRUPT_REMOVAL: ${{ inputs.interrupt_removal }}', hosted)
        run = (E2E / 'run-e2e.sh').read_text()
        self.assertIn('INTERRUPT_REMOVAL="${WOOTC_E2E_INTERRUPT_REMOVAL:-none}"', run)
        self.assertIn('windows-removal-cancelled', (E2E / 'lib/results.py').read_text())

    def test_bad_values_are_refused_before_any_work(self):
        source = (E2E / 'run-e2e.sh').read_text()
        start = source.index('case "$INTERRUPT_REMOVAL" in')
        block = source[start:source.index('\nesac\n', start) + 6]
        for value, remove, code in (('none', 'false', 0), ('cancel', 'true', 0),
                                    ('cancel', 'false', 2), ('powerloss', 'true', 2),
                                    ('power-loss', 'true', 0), ('power-loss', 'false', 2)):
            got = subprocess.run(['bash', '-c', block], capture_output=True,
                                 env=dict(os.environ, INTERRUPT_REMOVAL=value, REMOVE_WINDOWS=remove))
            self.assertEqual(got.returncode, code, (value, remove))


if __name__ == '__main__':
    unittest.main()
