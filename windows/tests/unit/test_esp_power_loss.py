#!/usr/bin/env python3
"""The Phase 2 ESP power-loss lane (run-e2e.sh --esp-power-loss, #1134), without a VM.

The deployer hook, the verdicts of esp-power-loss-check.py, the options and the
workflow wiring. Each check is a counterexample that the lane must not take for
a recovered install.
"""
import json
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

import test_engine_install as engine

E2E, RUNNER = engine.E2E, engine.RUNNER
ROOT = E2E.parents[1]
CHECK = E2E / 'esp-power-loss-check.py'
LIB = E2E / 'lib/esp-power-loss.sh'
DEPLOY = ROOT / 'payload/deployer/deploy.sh'
IMAGE = 'ghcr.io/tuna-os/yellowfin:gnome'
RESULTS = ['esp-power-loss-interrupted', 'esp-power-loss-try-again', 'esp-power-loss-repair-boot']

WINDOWS = '{9dea862c-5cdd-4e70-acc1-f32b344d4795}'
WOOTC = '{11111111-2222-3333-4444-555555555555}'
# What armed.json records: the files wootc-owned.txt claims. setupSignedChain
# writes the menus without a claim, so armed.json has no hash for them.
HASHES = {
    'EFI/fedora/shimx64.efi': 'aa', 'EFI/fedora/grubx64.efi': 'bb',
    'EFI/wootc/deployer-vmlinuz': 'ee', 'EFI/wootc/deployer-initramfs.img': 'ff',
}
MENUS = {'EFI/fedora/grub.cfg': 'cc', 'EFI/wootc/grub.cfg': 'dd'}
# What the ESP holds when nothing is missing.
ESP = {**HASHES, **MENUS}


def snapshot(verdict='interrupted', now=None, leftovers=(), order=None, sequence=(), armed=None, canonical=None):
    armed = HASHES if armed is None else armed
    now = {**armed, **MENUS} if now is None else now
    order = [WINDOWS, WOOTC] if order is None else order
    canonical = {'deployer-vmlinuz': 'ee', 'deployer-initramfs.img': 'ff'} if canonical is None else canonical
    lines = ['snapshot-begin', f'verdict={verdict}', 'state=deploying', f'armed-guid={WOOTC}']
    lines += [f'armed-hash {k} {v}' for k, v in armed.items()]
    lines += [f'esp {k} {v}' for k, v in now.items()]
    lines += [f'canonical {k} {v}' for k, v in canonical.items()]
    lines += [f'leftover {l}' for l in leftovers]
    lines += ['firmware-begin', 'Firmware Boot Manager', '---------------------',
              f'identifier              {{fwbootmgr}}', '',
              'Firmware Application (101fffff)', '-------------------------------',
              f'identifier              {WINDOWS}', 'description             Windows Boot Manager', '',
              'Firmware Application (101fffff)', '-------------------------------',
              f'identifier              {WOOTC}', 'description             TunaOS', 'firmware-end',
              'fwbootmgr-begin', 'Firmware Boot Manager', '---------------------',
              'identifier              {fwbootmgr}']
    lines += ['displayorder            ' + order[0]] + [f'                        {g}' for g in order[1:]]
    if sequence:
        lines += ['bootsequence           ' + sequence[0]] + [f'                        {g}' for g in sequence[1:]]
    lines += ['timeout                 1', 'fwbootmgr-end', 'snapshot-end']
    return '\n'.join(lines) + '\n'


CUT = dict(now={**ESP, 'EFI/wootc/deployer-initramfs.img': 'missing'},
           leftovers=['EFI/wootc/phase2-vmlinuz', 'EFI/fedora/grub.cfg.new'])


class Check(unittest.TestCase):
    def run_check(self, *files, cmd=None, **args):
        """The exit code and the first line of esp-power-loss-check.py for snapshot texts."""
        with tempfile.TemporaryDirectory() as tmp:
            paths = []
            for i, text in enumerate(files):
                path = Path(tmp) / f's{i}.txt'
                path.write_text(text)
                paths.append(str(path))
            out = Path(tmp) / 'out.txt'
            out.write_text(args.get('output', 'try-again complete\n'))
            extra = [str(out), str(args.get('rc', 0))] if cmd != 'interrupted' else []
            result = subprocess.run(['python3', str(CHECK), cmd, *paths, *extra], text=True, capture_output=True)
            return result.returncode, result.stdout

    def interrupted(self, text):
        return self.run_check(text, cmd='interrupted')

    def test_a_cut_in_phase_2_staging_is_recognised(self):
        rc, out = self.interrupted(snapshot(**CUT))
        self.assertEqual(rc, 0, out)

    def test_a_cut_that_missed_the_staging_window_is_not(self):
        cases = {
            'the verdict is not interrupted': snapshot(verdict='healthy', **CUT),
            'the deployer initramfs is still there': snapshot(leftovers=['EFI/wootc/phase2-vmlinuz']),
            'no Phase 2 leftover': snapshot(now={**ESP, 'EFI/wootc/deployer-initramfs.img': 'missing'}),
            'Linux is first in displayorder': snapshot(order=[WOOTC, WINDOWS], **CUT),
        }
        for why, text in cases.items():
            with self.subTest(why):
                self.assertEqual(self.interrupted(text)[0], 3)

    def test_a_snapshot_without_the_install_record_is_no_evidence(self):
        self.assertEqual(self.interrupted(snapshot(armed={}, **{**CUT, 'now': {}}))[0], 4)
        self.assertEqual(self.interrupted('verdict=interrupted\n')[0], 4)

    def test_try_again_must_clean_restore_and_arm(self):
        before = snapshot(**CUT)
        good = snapshot(sequence=[WOOTC])
        self.assertEqual(self.run_check(before, good, cmd='restored')[0], 0)
        bad = {
            'a leftover remains': snapshot(sequence=[WOOTC], leftovers=['EFI/wootc/phase2-vmlinuz']),
            'the deployer pair is not back': snapshot(sequence=[WOOTC], now={**ESP, 'EFI/wootc/deployer-initramfs.img': 'missing'}),
            'a menu has other bytes': snapshot(sequence=[WOOTC], now={**ESP, 'EFI/fedora/grub.cfg': 'zz'}),
            'the entry is not armed': snapshot(),
            'Windows lost the first place': snapshot(sequence=[WOOTC], order=[WOOTC, WINDOWS]),
            'the copy differs from C:\\wootc\\install': snapshot(sequence=[WOOTC], canonical={'deployer-vmlinuz': '00'}),
            'a menu is gone': snapshot(sequence=[WOOTC], now={k: v for k, v in ESP.items() if k != 'EFI/wootc/grub.cfg'}),
            'the install recorded no hash for the deployer pair': snapshot(sequence=[WOOTC], armed={k: v for k, v in HASHES.items() if 'deployer' not in k}),
        }
        for why, text in bad.items():
            with self.subTest(why):
                self.assertEqual(self.run_check(before, text, cmd='restored')[0], 3)

    def test_the_menus_are_judged_against_the_snapshot_before_not_armed_json(self):
        # armed.json never holds a menu hash: a run that has none is healthy.
        before = snapshot(**CUT)
        self.assertNotIn('armed-hash EFI/fedora/grub.cfg', before)
        self.assertEqual(self.run_check(before, snapshot(sequence=[WOOTC]), cmd='restored')[0], 0)
        after = snapshot(sequence=[WOOTC])
        self.assertEqual(self.run_check(after, after, cmd='repaired')[0], 0)
        changed = snapshot(sequence=[WOOTC], now={**ESP, 'EFI/wootc/grub.cfg': 'zz'})
        self.assertEqual(self.run_check(after, changed, cmd='repaired')[0], 3)

    def test_try_again_needs_something_to_clean(self):
        self.assertEqual(self.run_check(snapshot(), snapshot(sequence=[WOOTC]), cmd='restored')[0], 4)

    def test_a_failed_or_refused_command_is_a_product_failure(self):
        before, after = snapshot(**CUT), snapshot(sequence=[WOOTC])
        self.assertEqual(self.run_check(before, after, cmd='restored', rc=1, output='boom\n')[0], 3)
        for text in ('the EFI partition has not enough free space', 'ESP file belongs to another owner', 'refusing to repair'):
            with self.subTest(text):
                self.assertEqual(self.run_check(before, after, cmd='restored', output=text + '\n')[0], 3)
                self.assertEqual(self.run_check(after, after, cmd='repaired', output=text + '\n')[0], 3)

    def test_repair_boot_keeps_the_restored_esp(self):
        after = snapshot(sequence=[WOOTC])
        self.assertEqual(self.run_check(after, after, cmd='repaired', output='repair-boot complete\n')[0], 0)
        self.assertEqual(self.run_check(after, snapshot(sequence=[]), cmd='repaired')[0], 3)
        self.assertEqual(self.run_check(after, snapshot(sequence=[WOOTC], now={**ESP, 'EFI/fedora/shimx64.efi': 'missing'}),
                                        cmd='repaired')[0], 3)


class DeployerHook(unittest.TestCase):
    def hook(self):
        source = DEPLOY.read_text()
        start = source.index('if [[ -n "${WOOTC_OBSERVED:-}" && -f /mnt/ntfs/wootc/esp-power-loss.once ]]')
        return source[start:source.index('\n            fi\n', start) + len('\n            fi\n')]

    def run_hook(self, observed, marker):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        work = Path(tmp.name)
        (work / 'mnt/ntfs/wootc').mkdir(parents=True)
        (work / 'mnt/esp/EFI/wootc').mkdir(parents=True)
        (work / 'mnt/esp/EFI/fedora').mkdir(parents=True)
        (work / 'bin').mkdir()
        (work / 'bin/reboot').write_text('#!/bin/sh\necho "$@" > "$WORK/reboot"\n')
        (work / 'bin/reboot').chmod(0o755)
        (work / 'bin/sleep').write_text('#!/bin/sh\nexit 0\n')
        (work / 'bin/sleep').chmod(0o755)
        if marker:
            (work / 'mnt/ntfs/wootc/esp-power-loss.once').write_text('cut')
        script = 'err() { echo "$*"; }\nWOOTC_OBSERVED=%s\nset -e\n' % ('1' if observed else '""')
        script += self.hook().replace('/mnt/', f'{work}/mnt/') + '\necho CONTINUED\n'
        result = subprocess.run(['bash', '-c', script], text=True, capture_output=True,
                                env={**os.environ, 'PATH': f'{work}/bin:{os.environ["PATH"]}', 'WORK': str(work)})
        return work, result

    def test_the_cut_leaves_phase_2_half_staged_and_takes_the_marker(self):
        work, result = self.run_hook(True, True)
        self.assertTrue((work / 'reboot').read_text().strip() == '-ff', result.stdout + result.stderr)
        self.assertFalse((work / 'mnt/ntfs/wootc/esp-power-loss.once').exists())
        self.assertTrue((work / 'mnt/esp/EFI/wootc/phase2-vmlinuz').exists())
        self.assertTrue((work / 'mnt/esp/EFI/fedora/grub.cfg.new').exists())
        # A reboot that does not happen must not let the deploy go on.
        self.assertNotIn('CONTINUED', result.stdout)
        self.assertEqual(result.returncode, 1)

    def test_nothing_happens_without_the_marker_or_outside_an_observed_run(self):
        for observed, marker in ((True, False), (False, True)):
            with self.subTest(observed=observed, marker=marker):
                work, result = self.run_hook(observed, marker)
                self.assertIn('CONTINUED', result.stdout)
                self.assertFalse((work / 'reboot').exists())
                self.assertFalse((work / 'mnt/esp/EFI/wootc/phase2-vmlinuz').exists())
                self.assertEqual((work / 'mnt/ntfs/wootc/esp-power-loss.once').exists(), marker)

    def test_the_hook_sits_inside_the_staging_window_after_the_deployer_files_go(self):
        source = DEPLOY.read_text()
        begin = source.index('esp_staging_begin /mnt/esp')
        remove = source.index('rm -f /mnt/esp/EFI/wootc/deployer-initramfs.img', begin)
        hook = source.index('esp-power-loss.once', begin)
        end = source.index('\n            esp_staging_end\n', begin)
        self.assertLess(begin, remove)
        self.assertLess(remove, hook)
        self.assertLess(hook, end)


class Options(unittest.TestCase):
    FLAGS = (IMAGE, '--gui-install', '--esp-power-loss')
    REFUSED = [
        (['--engine-install'], {}), (['--luks-passphrase'], {}), (['--phase3'], {}),
        (['--replace-windows'], {}), (['--remove-windows'], {}), (['--standard-user'], {}),
        (['--offline'], {}), (['--msix-package'], {}), (['--mok-miss-first'], {}),
        (['--fault-inject=image-pull'], {}), (['--recovery-check'], {}), (['--small-esp-refusal'], {}),
        (['--skip-install'], {}),
        ([], {'WOOTC_E2E_SWITCH_KEEP': '1'}), ([], {'WOOTC_E2E_BITLOCKER': 'on'}),
        ([], {'WOOTC_E2E_OWN_KERNEL': '1'}),
        ([], {'WOOTC_E2E_SNAPSHOT_OUT': '/nonexistent'}), ([], {'WOOTC_E2E_GUI_FRONTEND': 'wails'}),
        ([], {'WOOTC_E2E_NATIVE_PROOF': '1'}), ([], {'WOOTC_E2E_ANTICHEAT': '1'}),
        ([], {'WOOTC_E2E_FIRMWARE_DB': 'none'}), ([], {'WOOTC_E2E_BOOTLOADER': 'systemd'}),
        ([], {'WOOTC_E2E_COMPOSEFS': '1'}),
    ]

    def assertRefused(self, *args, **env):
        result, reached = engine.runner(*args, **env)
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertFalse(reached)
        self.assertRegex(result.stderr, r'\[FAIL\] --esp-power-loss \w+')

    def test_every_refused_combination_stops_before_any_vm_work(self):
        for flags, env in self.REFUSED:
            with self.subTest(flags=flags, env=env):
                self.assertRefused(*self.FLAGS, *flags, **env)

    def test_a_systemd_boot_catalog_image_is_refused(self):
        # The lane stages, hashes and cleans GRUB menus only.
        entries = json.loads((ROOT / 'app/data/images.json').read_text())
        refs = [e['imageRef'] for e in entries if e.get('composeFs') or e.get('bootloader') == 'systemd-boot']
        self.assertTrue(refs)
        for ref in refs:
            with self.subTest(ref=ref):
                result, reached = engine.runner(ref, *self.FLAGS[1:])
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertFalse(reached)

    def test_the_run_waits_for_this_boots_verdict_before_the_first_snapshot(self):
        body = LIB.read_text().split('esp_power_loss_run() {')[1]
        self.assertLess(body.index('recovery-verdict.json'), body.index('esp_power_loss_snapshot "$dir/interrupted.txt"'))

    def test_the_marker_directory_is_made_with_the_installers_state_acl(self):
        # C:\\wootc does not exist yet on a fresh VM. A plain New-Item gives it
        # the ACL of C:\\, which Initialize-WootcStateDirectory then refuses.
        body = LIB.read_text().split('esp_power_loss_arm() {')[1].split('\n}\n')[0]
        self.assertNotIn('New-Item', body)
        self.assertIn('state-trust.ps1', body)
        self.assertLess(body.index('Initialize-WootcStateDirectory -Path C:\\wootc'),
                        body.index('esp-power-loss.once -Value'))
        # The app's own staging audits the tree the lane made: the same helper.
        self.assertIn('Initialize-WootcStateDirectory -Path C:\\wootc', (E2E / 'run-e2e.sh').read_text())

    def test_the_second_deployer_boot_starts_with_fresh_monitor_state(self):
        text = (E2E / 'run-e2e.sh').read_text()
        block = text.split('esp_power_loss_run || {')[1].split('elif [ "$DEPLOYER_REBOOT_SEEN"')[0]
        for reset in ('FISHERMAN_SEEN=false', 'FISHERMAN_GONE_STREAK=0', 'LAST_GUEST_HEARTBEAT=""',
                      'GUEST_HEARTBEAT_STALE_STREAK=0'):
            self.assertIn(reset, block)

    def test_it_needs_the_gui_install(self):
        self.assertRefused(IMAGE, '--esp-power-loss')

    def test_the_supported_run_reaches_the_package_gate(self):
        for args, env in (((*self.FLAGS,), {}), ((IMAGE, '--gui-install'), {'WOOTC_E2E_ESP_POWER_LOSS': '1'})):
            result, reached = engine.runner(*args, **env)
            self.assertTrue(reached, result.stdout + result.stderr)

    def test_a_bad_environment_value_is_refused(self):
        result, reached = engine.runner(IMAGE, '--gui-install', WOOTC_E2E_ESP_POWER_LOSS='yes')
        self.assertEqual(result.returncode, 2)
        self.assertFalse(reached)


class Wiring(unittest.TestCase):
    HOSTED = (engine.WORKFLOWS / 'windows-e2e-hosted.yml').read_text()
    NIGHTLY = (engine.WORKFLOWS / 'windows-e2e-nightly.yml').read_text()

    def test_every_step_is_a_known_optional_result_and_all_are_required(self):
        results = (E2E / 'lib/results.py').read_text()
        runner = RUNNER.read_text()
        for name in RESULTS:
            self.assertIn(f"'{name}'", results)
            self.assertIn(name, runner)
            self.assertIn(name, LIB.read_text())

    def test_the_input_reaches_the_run_through_env_only(self):
        self.assertIn("WOOTC_E2E_ESP_POWER_LOSS: ${{ inputs.esp_power_loss && '1' || '0' }}", self.HOSTED)
        self.assertIn("esp_power_loss: ${{ github.event.inputs.esp_power_loss == 'true' }}", self.NIGHTLY)
        self.assertRegex(self.NIGHTLY, re.compile(r'^ {6}esp_power_loss: \{ description: .*type: boolean, default: false \}$', re.M))
        self.assertRegex(self.HOSTED, re.compile(r'^ {6}esp_power_loss: \{ type: boolean, default: false \}$', re.M))
        self.assertNotIn('inputs.esp_power_loss }}', ''.join(l for l in self.HOSTED.splitlines() if l.strip().startswith('run:')))

    def test_the_records_get_an_artifact_after_the_sanitizer(self):
        steps = re.split(r'^ {6}- ', self.HOSTED, flags=re.M)
        sanitizer = next(i for i, step in enumerate(steps) if re.search(r'^ +id: safe_logs$', step, re.M))
        own = [i for i, step in enumerate(steps)
               if 'uses: actions/upload-artifact@' in step and re.search(r'^ +name: esp-power-loss-', step, re.M)]
        self.assertEqual(len(own), 1)
        self.assertGreater(own[0], sanitizer)
        condition = re.search(r'^ +if: (.*)$', steps[own[0]], re.M)[1]
        self.assertEqual({part.strip() for part in condition.split('&&')},
                         {'always()', 'inputs.esp_power_loss', "steps.safe_logs.outcome == 'success'"})
        self.assertIn('/tmp/evidence/*/esp-power-loss/*', steps[own[0]])

    def test_the_lint_job_checks_the_new_file(self):
        self.assertIn('tests/e2e/lib/esp-power-loss.sh', (engine.WORKFLOWS / 'windows-ci.yml').read_text())

    def test_the_lane_uses_the_recover_commands_the_app_has(self):
        headless = (ROOT / 'app/headless.go').read_text()
        for flag in ('try-again', 'repair-boot', 'no-reboot'):
            self.assertIn(f'"{flag}"', headless)
            self.assertRegex(LIB.read_text(), rf'-{flag}\b')


if __name__ == '__main__':
    unittest.main()
