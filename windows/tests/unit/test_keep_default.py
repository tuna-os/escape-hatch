#!/usr/bin/env python3
"""'Switch and keep': Linux becomes the firmware default after a good boot.

The install option puts wootc.switch=keep on the deployer's command line. The
deployer then installs wootc-keep-default in the new system, which puts the
booted entry first in BootOrder once, after a boot that finished.
"""
import importlib.machinery
import importlib.util
import json
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MIGRATION = ROOT / 'payload/migration'
SCRIPT = MIGRATION / 'wootc-keep-default'

LINUX = 'Boot0004* wootc\tHD(1,GPT,aa)/File(\\EFI\\fedora\\shimx64.efi)'
WINDOWS = 'Boot0000* Windows Boot Manager\tHD(1,GPT,aa)/File(\\EFI\\Microsoft\\Boot\\bootmgfw.efi)'
DISK = 'Boot0001* UEFI Disk\tPciRoot(0x0)/Pci(0x1,0x0)'

FAKE_EFIBOOTMGR = '''#!/usr/bin/env python3
import os, sys
root = os.path.dirname(os.path.abspath(__file__))
read = lambda name: open(os.path.join(root, name)).read().strip()
if sys.argv[1:] == ['-v']:
    print('BootCurrent: ' + read('current'))
    print('BootOrder: ' + read('order'))
    print(read('entries'))
elif len(sys.argv) == 3 and sys.argv[1] == '-o':
    open(os.path.join(root, 'writes'), 'a').write(sys.argv[2] + '\\n')
    if os.path.exists(os.path.join(root, 'refuse')):
        sys.exit(1)
    if not os.path.exists(os.path.join(root, 'ignore')):
        open(os.path.join(root, 'order'), 'w').write(sys.argv[2])
else:
    sys.exit(2)
'''


class Fixture(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.state = self.root / 'var/lib/wootc/keep-default.json'
        self.tool('efibootmgr', FAKE_EFIBOOTMGR)
        self.tool('systemctl', '#!/bin/sh\nd="$(dirname "$0")"\n'
                  'if [ "$1" = is-failed ]; then [ -e "$d/desktop-failed" ]; exit; fi\n'
                  'head -1 "$d/states"\n[ "$(wc -l < "$d/states")" -gt 1 ] && sed -i 1d "$d/states"\nexit 0\n')
        self.firmware(current='0004', order='0000,0004,0001')
        self.put('entries', '\n'.join([WINDOWS, DISK, LINUX]))
        self.systemd_says('running')

    def tearDown(self):
        self.temp.cleanup()

    def tool(self, name, body):
        self.put(name, body)
        (self.root / name).chmod(0o755)

    def put(self, name, text):
        (self.root / name).write_text(text + '\n')

    def firmware(self, current, order):
        self.put('current', current)
        self.put('order', order)

    def systemd_says(self, *states):
        self.put('states', '\n'.join(states))

    def order(self):
        return (self.root / 'order').read_text().strip()

    def writes(self):
        path = self.root / 'writes'
        return path.read_text().split() if path.exists() else []

    def keep(self, *extra, cmdline='root=UUID=x loop=/wootc/disks/root.disk'):
        self.put('cmdline', cmdline)
        env = dict(os.environ, WOOTC_KEEP_SYSTEMCTL=str(self.root / 'systemctl'),
                   EFIBOOTMGR=str(self.root / 'efibootmgr'))
        proc = subprocess.run(['python3', str(SCRIPT), '--cmdline', str(self.root / 'cmdline'),
                               '--state', str(self.state), '--poll', '0', '--grace', '0', *extra],
                              env=env, capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)


class KeepTests(Fixture):
    def test_a_good_boot_puts_linux_first_and_keeps_windows(self):
        self.systemd_says('starting', 'running')
        self.keep()
        self.assertEqual(self.order(), '0004,0000,0001')
        self.assertTrue(json.loads(self.state.read_text())['done'])

    def test_a_degraded_boot_with_a_working_desktop_counts(self):
        self.systemd_says('degraded')
        self.keep()
        self.assertEqual(self.order(), '0004,0000,0001')

    def test_a_failed_boot_writes_nothing(self):
        # The last one is still finished when first checked, and not after the grace.
        for states in (('maintenance',), ('starting', 'stopping'), ('running', 'stopping'),
                       ('running', 'running', 'stopping')):
            with self.subTest(states=states):
                self.systemd_says(*states)
                self.keep()
                self.assertEqual(self.writes(), [])
                self.assertFalse(self.state.exists())

    def test_a_boot_that_never_finishes_writes_nothing(self):
        self.systemd_says('starting')
        self.keep('--timeout', '0')
        self.assertEqual(self.writes(), [])

    def test_a_failed_desktop_writes_nothing(self):
        self.systemd_says('degraded')
        self.put('desktop-failed', '')
        self.keep()
        self.assertEqual(self.writes(), [])

    def test_the_deployer_boot_writes_nothing(self):
        self.keep(cmdline='wootc.image=x wootc.switch=keep')
        self.assertEqual(self.writes(), [])

    def test_a_boot_from_another_entry_writes_nothing(self):
        # A Linux loader's file name on the removable-media or Microsoft path
        # is not the entry of the installed system.
        others = ['Boot000%d* other\tHD(1,GPT,aa)/File(\\EFI\\%s\\shimx64.efi)' % (number, folder)
                  for number, folder in ((2, 'BOOT'), (3, 'Microsoft\\Boot'))]
        self.put('entries', '\n'.join([WINDOWS, DISK, LINUX, *others]))
        for current in ('0000', '0001', '0002', '0003', '0009'):
            with self.subTest(current=current):
                self.firmware(current=current, order='0000,0004,0001')
                self.keep()
                self.assertEqual(self.writes(), [])
                self.assertFalse(self.state.exists())

    def test_a_repeated_boot_respects_a_later_choice(self):
        self.keep()
        self.firmware(current='0004', order='0000,0004,0001')  # the person chose Windows again
        self.keep()
        self.assertEqual(self.writes(), ['0004,0000,0001'])
        self.assertEqual(self.order(), '0000,0004,0001')

    def test_a_write_the_firmware_ignores_is_tried_on_the_next_boot(self):
        self.put('ignore', '')  # efibootmgr succeeds, the order stays
        self.keep()
        self.assertFalse(self.state.exists())
        (self.root / 'ignore').unlink()
        self.keep()
        self.assertEqual(self.order(), '0004,0000,0001')

    def test_linux_already_first_is_not_rewritten(self):
        self.firmware(current='0004', order='0004,0000')
        self.keep()
        self.assertEqual(self.writes(), [])
        self.assertTrue(self.state.exists())

    def test_a_refused_write_is_tried_on_the_next_boot(self):
        self.put('refuse', '')
        self.keep()
        self.assertFalse(self.state.exists())
        (self.root / 'refuse').unlink()
        self.keep()
        self.assertEqual(self.order(), '0004,0000,0001')


class DeployTests(unittest.TestCase):
    """The option on the deployer's command line reaches the installed system."""

    def stage(self, cmdline):
        """Run the part of deploy.sh that installs the boot units."""
        deploy = (ROOT / 'payload/deployer/deploy.sh').read_text()
        parts = [re.search(pattern, deploy, re.M | re.S).group(0) for pattern in (
            r'^read_cmdline\(\) \{.*?^\}', r'^stage_keep_default\(\) \{.*?^\}',
            r'^    # First-boot hold .*?(?=^    # Preserve Windows descriptors)')]
        with tempfile.TemporaryDirectory() as temp:
            target = Path(temp) / 'target'
            # deploy.sh made these before it gets to the boot units.
            for made in ('var/usrlocal/bin', 'etc/systemd/system/multi-user.target.wants'):
                (target / made).mkdir(parents=True)
            proc_cmdline = Path(temp) / 'cmdline'
            proc_cmdline.write_text(cmdline + '\n')
            body = ('\n'.join(parts).replace('/proc/cmdline', str(proc_cmdline))
                    .replace('/usr/lib/wootc/migration', str(MIGRATION)))
            subprocess.run(['bash', '-euo', 'pipefail', '-c', body],
                           env=dict(os.environ, DEPLOY_ROOT=str(target)), check=True)
            return sorted(str(p.relative_to(target)) for p in target.rglob('*')
                          if not p.is_dir() and 'keep-default' in p.name)

    def test_the_option_installs_and_enables_the_unit(self):
        staged = self.stage('wootc.image=x wootc.switch=keep quiet')
        self.assertEqual(staged, [
            'etc/systemd/system/multi-user.target.wants/wootc-keep-default.service',
            'etc/systemd/system/wootc-keep-default.service',
            'var/usrlocal/bin/wootc-keep-default'])
        unit = (MIGRATION / 'wootc-keep-default.service').read_text().splitlines()
        start = [line.split('=/', 1)[1] for line in unit if line.startswith('ExecStart=')]
        self.assertIn(start[0], staged)  # the unit starts what was installed

    def test_without_the_option_nothing_is_installed(self):
        self.assertEqual(self.stage('wootc.image=x quiet'), [])

    def test_the_deployer_carries_the_files(self):
        module = (ROOT / 'payload/deployer/module-setup.sh').read_text()
        # Python is staged as data: the deployer has no interpreter for `inst`.
        self.assertIn('inst_simple /usr/lib/wootc/migration/wootc-keep-default || return 1', module)
        self.assertIn('inst /usr/lib/wootc/migration/wootc-keep-default.service || return 1', module)
        unit = (MIGRATION / 'wootc-keep-default.service').read_text().splitlines()
        self.assertIn('ConditionKernelCommandLine=loop', unit)
        self.assertIn('Type=exec', unit)  # oneshot would hold up the boot it waits for


if __name__ == '__main__':
    unittest.main()
