#!/usr/bin/env python3
"""An image-initiated restart during Linux's first boot stays in Linux (#265).

Bazzite's bazzite-hardware-setup.service adds kernel arguments and reboots on
its first boot. The one-shot that started Linux was already spent, so the PC
came back in Windows (runs 49731231282, 49731264680). wootc-boot-hold points
BootNext back at the booted entry until the boot settles, a bounded number of
times, and never touches BootOrder.
"""
import importlib.machinery
import importlib.util
import json
import os
import stat
import struct
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / 'payload/migration/wootc-boot-hold'
loader = importlib.machinery.SourceFileLoader('boot_hold', str(SCRIPT))
spec = importlib.util.spec_from_loader('boot_hold', loader)
hold = importlib.util.module_from_spec(spec)
loader.exec_module(hold)
GUID = hold.EFI_GUID


class Fixture(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.efivars = self.root / 'efivars'
        self.efivars.mkdir()
        self.state = self.root / 'var/lib/wootc/boot-hold.json'
        self.systemctl = self.root / 'systemctl'
        self.states = self.root / 'states'
        self.systemctl.write_text('#!/bin/sh\nf="%s"\nhead -1 "$f"\n'
                                  '[ "$(wc -l < "$f")" -gt 1 ] && sed -i 1d "$f"\nexit 0\n' % self.states)
        self.systemctl.chmod(0o755)
        os.environ['WOOTC_BOOT_HOLD_SYSTEMCTL'] = str(self.systemctl)
        self.var('BootCurrent', 0x0004)
        self.var('BootOrder', 0x0003)  # Windows Boot Manager first

    def tearDown(self):
        os.environ.pop('WOOTC_BOOT_HOLD_SYSTEMCTL', None)
        self.temp.cleanup()

    def var(self, name, number):
        (self.efivars / ('%s-%s' % (name, GUID))).write_bytes(struct.pack('<IH', 7, number))

    def boot_next(self):
        path = self.efivars / ('BootNext-' + GUID)
        if not path.exists():
            return None
        raw = path.read_bytes()
        self.assertEqual(len(raw), 6)
        self.assertEqual(struct.unpack_from('<I', raw)[0], 7)
        return struct.unpack_from('<H', raw, 4)[0]

    def boot_order(self):
        return (self.efivars / ('BootOrder-' + GUID)).read_bytes()

    def run_hold(self, action, *extra):
        return hold.main([action, '--efivars', str(self.efivars), '--state', str(self.state),
                          '--poll', '0', '--grace', '0', *extra])

    def systemd_says(self, *states):
        self.states.write_text('\n'.join(states) + '\n')

    def record(self):
        return json.loads(self.state.read_text())


class ArmTests(Fixture):
    def test_first_boot_points_the_next_boot_at_the_booted_entry(self):
        order = self.boot_order()
        self.assertEqual(self.run_hold('arm'), 0)
        self.assertEqual(self.boot_next(), 0x0004)
        self.assertEqual(self.boot_order(), order)  # the default never moves
        self.assertEqual(self.record()['holds'], 1)
        self.assertEqual(self.record()['bootNumber'], '0004')

    def test_a_restart_loop_ends_in_windows(self):
        for _ in range(hold.MAX_HOLDS):
            self.run_hold('arm')
            # The firmware consumes BootNext when it starts the entry.
            (self.efivars / ('BootNext-' + GUID)).unlink()
        self.assertEqual(self.run_hold('arm'), 0)
        self.assertIsNone(self.boot_next())
        self.assertEqual(self.record()['holds'], hold.MAX_HOLDS)

    def test_a_settled_first_boot_never_holds_again(self):
        self.run_hold('arm')
        self.systemd_says('running')
        self.run_hold('release')
        self.run_hold('arm')
        self.assertIsNone(self.boot_next())

    def test_no_boot_current_writes_nothing(self):
        (self.efivars / ('BootCurrent-' + GUID)).unlink()
        self.assertEqual(self.run_hold('arm'), 0)
        self.assertIsNone(self.boot_next())
        self.assertFalse(self.state.exists())

    def test_an_unwritable_firmware_never_fails_the_boot(self):
        self.efivars.chmod(stat.S_IRUSR | stat.S_IXUSR)
        try:
            if os.access(self.efivars, os.W_OK):
                self.skipTest('running as root')
            self.assertEqual(self.run_hold('arm'), 0)
            self.assertIsNone(self.boot_next())
        finally:
            self.efivars.chmod(0o755)


class ReleaseTests(Fixture):
    def test_a_settled_boot_hands_the_next_boot_back_to_windows(self):
        self.run_hold('arm')
        self.systemd_says('starting', 'starting', 'degraded', 'degraded')
        self.assertEqual(self.run_hold('release'), 0)
        self.assertIsNone(self.boot_next())
        self.assertTrue(self.record()['released'])

    def test_a_boot_that_ends_before_settling_keeps_the_hold(self):
        # bazzite-hardware-setup's `reboot` queues the shutdown while its own
        # start job is still running: the boot never reaches "running".
        self.run_hold('arm')
        self.systemd_says('starting', 'stopping')
        self.assertEqual(self.run_hold('release'), 0)
        self.assertEqual(self.boot_next(), 0x0004)
        self.assertFalse(self.record()['released'])

    def test_a_restart_during_the_grace_period_keeps_the_hold(self):
        self.run_hold('arm')
        self.systemd_says('running', 'stopping')
        self.run_hold('release')
        self.assertEqual(self.boot_next(), 0x0004)
        self.assertFalse(self.record()['released'])

    def test_a_boot_next_someone_else_chose_is_left_alone(self):
        self.run_hold('arm')
        self.var('BootNext', 0x0003)  # e.g. "restart to Windows"
        self.systemd_says('running')
        self.run_hold('release')
        self.assertEqual(self.boot_next(), 0x0003)
        self.assertTrue(self.record()['released'])

    def test_a_boot_that_stays_up_but_never_finishes_still_releases(self):
        # One job stuck "activating" must not keep Windows away for good.
        self.run_hold('arm')
        self.systemd_says('starting')
        self.run_hold('release', '--timeout', '0')
        self.assertIsNone(self.boot_next())
        self.assertTrue(self.record()['released'])


class UnitTests(unittest.TestCase):
    def unit(self, name):
        return (ROOT / 'payload/migration' / name).read_text().splitlines()

    def test_the_hold_is_armed_early_and_only_on_phase2_boots(self):
        unit = self.unit('wootc-boot-hold.service')
        self.assertIn('ConditionKernelCommandLine=loop', unit)
        self.assertIn('DefaultDependencies=no', unit)
        self.assertIn('Before=sysinit.target shutdown.target', unit)
        self.assertIn('WantedBy=sysinit.target', unit)

    def test_the_release_never_blocks_the_boot_it_waits_for(self):
        unit = self.unit('wootc-boot-hold-release.service')
        self.assertIn('Type=exec', unit)
        self.assertIn('ConditionKernelCommandLine=loop', unit)
        self.assertIn('After=wootc-boot-hold.service wootc-firstboot-evidence.service', unit)

    def test_the_deployer_installs_and_enables_both(self):
        deploy = (ROOT / 'payload/deployer/deploy.sh').read_text()
        module = (ROOT / 'payload/deployer/module-setup.sh').read_text()
        # The script is Python: staged as data (the deployer has no python3
        # for dracut to resolve; `inst` failed the whole deployer build).
        self.assertIn('inst_simple /usr/lib/wootc/migration/wootc-boot-hold || return 1', module)
        self.assertNotIn('inst /usr/lib/wootc/migration/wootc-boot-hold ', module)
        for name in ('wootc-boot-hold.service', 'wootc-boot-hold-release.service'):
            self.assertIn('inst /usr/lib/wootc/migration/' + name + ' || return 1', module)
        for name in ('wootc-boot-hold', 'wootc-boot-hold.service', 'wootc-boot-hold-release.service'):
            self.assertIn('/usr/lib/wootc/migration/' + name + ' \\', deploy)
        self.assertIn('sysinit.target.wants/wootc-boot-hold.service', deploy)
        self.assertIn('multi-user.target.wants/wootc-boot-hold-release.service', deploy)


    def test_no_inst_resolves_an_interpreter_the_deployer_lacks(self):
        # dracut's `inst` installs a script's #! interpreter. The deployer has
        # no /usr/bin/python3, so one such line failed the whole deployer
        # build ("Resolving dependencies ... failed", runs 49816776056,
        # 49816793699, 49816811348). `#!/usr/bin/env python3` resolves `env`.
        import re
        module = (ROOT / 'payload/deployer/module-setup.sh').read_text()
        for name in re.findall(r'^\s*inst /usr/lib/wootc/migration/(\S+)', module, re.M):
            path = ROOT / 'payload/migration' / name
            if path.is_file():
                with self.subTest(name=name):
                    self.assertNotEqual(path.read_bytes().split(b'\n', 1)[0], b'#!/usr/bin/python3')


if __name__ == '__main__':
    unittest.main()
