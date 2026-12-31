#!/usr/bin/env python3
"""The interrupted "Remove Windows" stage (--interrupt-removal power-loss,
#949): rw_power_loss_check in lib/remove-windows.sh against a stubbed guest,
and its wiring."""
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
step() { :; }; info() { echo "info $*"; }
product_fail() { echo "FAIL $*"; }
product_pass() { echo "PASS $1"; }
infra_fail() { echo "INFRA $*"; }
graduation_restart_into_linux() { echo "to-linux"; echo boot-3 > "$ARTIFACT_DIR/boot"; }
graduation_back_to_windows() { echo "to-windows"; return "${BACK_RC:-0}"; }
qga_wait_down() { :; }
qga_windows_probe() { return 1; }
vm_screendump() { echo "picture $1"; }
deadline_in() { echo 0; }
past_deadline() { n=$((${n:-0} + 1)); [ "$n" -gt 2 ]; }
sleep() { :; }
reset_vm() { echo "reset"; [ "${NO_RESET:-0}" = 1 ] || echo boot-2 > "$ARTIFACT_DIR/boot"; }
'''


def run_power_loss(stage_after='detach-armed', back_rc='0', no_reset='0'):
    with tempfile.TemporaryDirectory() as tmp:
        (Path(tmp) / 'linux-graduation-room.json').write_text(json.dumps({'sourceCPartitionGuid': C}))
        (Path(tmp) / 'boot').write_text('boot-1\n')
        script = STUBS + '''
source "$SCRIPT_DIR/lib/remove-windows.sh"
rw_wait_linux() { echo "linux-up"; }
rw_stage() { if [ "$(cat "$ARTIFACT_DIR/boot")" = boot-1 ]; then echo detach-armed; else echo "$STAGE_AFTER"; fi; }
rw_linux_sh() {
    case "$1" in
        *bootmgfw*) echo "bootnext=ok" ;;
        *"rm -f"*) echo "released" >&2; echo "hold=released" ;;
        *is-system-running*) echo "boot_id=$(cat "$ARTIFACT_DIR/boot")"; echo "stage=$(rw_stage)"; echo "held=no" ;;
        *boot_id*) cat "$ARTIFACT_DIR/boot" ;;
        *) printf 'cmdline=root=UUID=r\\ngpt=%s\\nstate=present\\n' "$GPT" ;;
    esac
}
rw_power_loss_check guid root reset_vm 2>&1; echo "rc=$?"
'''
        env = dict(os.environ, SCRIPT_DIR=str(E2E), ARTIFACT_DIR=tmp, GPT=GPT,
                   STAGE_AFTER=stage_after, BACK_RC=back_rc, NO_RESET=no_reset)
        return subprocess.run(['bash', '-c', script], env=env, capture_output=True, text=True, check=True).stdout


class InterruptedRemovalTests(unittest.TestCase):
    def test_both_systems_start_after_a_power_loss(self):
        out = run_power_loss()
        order = ['reset', 'picture windows-removal-power-loss-linux', 'to-windows',
                 'picture windows-removal-power-loss-windows', 'to-linux',
                 'PASS windows-removal-power-loss', 'released', 'rc=0']
        positions = [out.index(line) for line in order]
        self.assertEqual(positions, sorted(positions), out)
        self.assertIn('stage before the reset: detach-armed, after: detach-armed', out)

    def test_a_reset_after_the_commit_point_is_never_a_pass(self):
        for stage in ('windows-deleted', 'var-armed', 'done'):
            out = run_power_loss(stage_after=stage)
            self.assertIn('interruption point was missed', out)
            self.assertNotIn('PASS', out)
            self.assertIn('released', out)

    def test_a_reset_that_did_not_happen_is_not_a_pass(self):
        out = run_power_loss(no_reset='1')
        self.assertNotIn('PASS', out)
        self.assertIn('rc=1', out)

    def test_no_windows_stops_the_run(self):
        out = run_power_loss(back_rc='1')
        self.assertIn('rc=1', out)
        self.assertNotIn('PASS', out)

    def test_the_stage_is_wired(self):
        nightly = (WORKFLOWS / 'windows-e2e-nightly.yml').read_text()
        self.assertIn('options: [none, cancel, power-loss]', nightly)
        self.assertIn('windows-removal-power-loss', (E2E / 'lib/results.py').read_text())
        run = (E2E / 'run-e2e.sh').read_text()
        self.assertIn('RESULT_REQUIRED="$RESULT_REQUIRED,windows-removal-power-loss"', run)


if __name__ == '__main__':
    unittest.main()
