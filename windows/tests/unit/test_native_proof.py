"""Synthetic unit inputs test rejection logic, never GUI acceptance evidence."""
import contextlib
import json
import importlib.util
import io
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).parents[2]
spec = importlib.util.spec_from_file_location('native_proof', ROOT / 'tests/e2e/native-proof.py')
native = importlib.util.module_from_spec(spec)
spec.loader.exec_module(native)


def fixture(directory):
    identity = {'artifactSha256': 'b' * 64, 'shellTreeSha256': 'c' * 64, 'transportTreeSha256': 'd' * 64}
    context = dict(runId=42, runAttempt=2, sourceSha='a' * 40, identity=identity,
                   startedAt='2026-09-20T07:00:00Z', packagePath='C:\\Program Files\\test\\Wootc.Shell.exe')
    native.save(directory / 'context.json', context)
    boot_id = '12345678-1234-1234-1234-123456789abc'
    facts = dict(runId=42, runAttempt=2, sourceSha=context['sourceSha'], observer='linux-qga', uname='Linux',
                 capturedAt='2026-09-20T07:20:00Z', bootId=boot_id, liveBootId=boot_id,
                 kernel='6.12', sourceImage='registry.example/image:stable',
                 bridge='boundFolders=2;matchedUsers=1;bitlockerUnlocked=false')
    native.save(directory / 'installed-boot-observation.json', facts)
    values = {'InstalledBootSource': facts['sourceImage'], 'InstalledBootKernel': facts['kernel'],
              'InstalledBootBridge': facts['bridge'], 'InstalledBootId': facts['bootId']}
    for journey, minute in [('install-confirmation', '10'), ('installed-boot-summary', '30'), ('windows-return', '40')]:
        stamp = '2026-09-20T07:' + minute + ':00Z'
        controls = [dict(automationId=key, visible=True, enabled=True, **{prop: literal if literal is not None else values[key]})
                    for key, (prop, literal) in native.ledger.REQUIRED[journey].items()]
        native.save(directory / (journey + '.uia.json'), dict(runId=42, runAttempt=2, sourceSha=context['sourceSha'],
            processName='Wootc.Shell.exe', processPath=context['packagePath'], processImageSha256=identity['artifactSha256'],
            capturedAt=stamp, controls=controls))
        frame = b'\x89PNG\r\n\x1a\nsynthetic-unit-input-not-a-capture'
        (directory / (journey + '.png')).write_bytes(frame)
        native.save(directory / (journey + '.observation.json'), dict(journey=journey, capturedAt=stamp,
            uiaFile=journey + '.uia.json', framebufferFile=journey + '.png', framebufferSha256=native.ledger.digest(frame)))
    native.save(directory / 'windows-current-observation.json', dict(runId=42, runAttempt=2, sourceSha=context['sourceSha'],
        observer='windows-cim', version='10.0', bootTime='2026-09-20T07:25:00Z', capturedAt='2026-09-20T07:39:00Z'))


class NativeProducerTests(unittest.TestCase):
    def test_package_build_must_match_source_before_identity_is_emitted(self):
        source_sha = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip()
        other_sha = 'a' * 40 if source_sha != 'a' * 40 else 'b' * 40
        with tempfile.TemporaryDirectory() as name:
            package = Path(name)
            for filename in native.native_package.REQUIRED:
                path = package / filename
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b'synthetic-unit-package-file')
            native.native_package.write(package, source_sha, 'wootc', package / 'Branding/brand.json')
            with mock.patch.dict(os.environ, {'GITHUB_SHA': source_sha, 'GITHUB_RUN_ID': '42', 'GITHUB_RUN_ATTEMPT': '1'}):
                result = native.identity(package)
            self.assertEqual(result['sourceSha'], source_sha)
            self.assertEqual(result['identity']['artifactSha256'], native.ledger.digest((package / 'Wootc.Shell.exe').read_bytes()))
            with mock.patch.dict(os.environ, {'GITHUB_SHA': other_sha, 'GITHUB_RUN_ID': '42', 'GITHUB_RUN_ATTEMPT': '1'}):
                with self.assertRaisesRegex(ValueError, 'buildId differs'):
                    native.identity(package)
            (package / 'Wootc.Shell.exe').write_bytes(b'tampered-unit-package')
            with self.assertRaises(native.native_package.PackageError):
                native.require_package_source(package, source_sha)

    def test_assembler_uses_ledger_and_rejects_unbound_observations(self):
        mutations = ['valid', 'wrong-uia-attempt', 'wrong-process', 'wrong-summary', 'wrong-boot-id',
                     'old-windows', 'missing-frame', 'path-traversal', 'hidden-summary', 'source-mismatch']
        for mutation in mutations:
            with self.subTest(mutation=mutation), tempfile.TemporaryDirectory() as name:
                directory = Path(name)
                fixture(directory)
                if mutation == 'missing-frame':
                    (directory / 'install-confirmation.png').unlink()
                elif mutation == 'old-windows':
                    path = directory / 'windows-current-observation.json'
                    data = native.load(path)
                    data['bootTime'] = '2026-09-20T07:01:00Z'
                    native.save(path, data)
                elif mutation == 'path-traversal':
                    path = directory / 'install-confirmation.observation.json'
                    data = native.load(path)
                    data['uiaFile'] = '../other.json'
                    native.save(path, data)
                elif mutation != 'valid':
                    path = directory / 'installed-boot-summary.uia.json'
                    data = native.load(path)
                    if mutation == 'wrong-uia-attempt': data['runAttempt'] = 1
                    elif mutation == 'wrong-process': data['processPath'] = 'C:\\other\\Wootc.Shell.exe'
                    elif mutation == 'wrong-summary': data['controls'][0]['value'] = 'other:image'
                    elif mutation == 'wrong-boot-id':
                        next(control for control in data['controls'] if control['automationId'] == 'InstalledBootId')['value'] = '87654321-1234-1234-1234-123456789abc'
                    elif mutation == 'hidden-summary': data['controls'][0]['visible'] = False
                    elif mutation == 'source-mismatch': data['sourceSha'] = 'f' * 40
                    native.save(path, data)
                if mutation == 'valid':
                    with contextlib.redirect_stdout(io.StringIO()):
                        native.assemble(directory)
                    proof = native.load(directory / 'native-gui-proof.json')
                    self.assertEqual(proof['runAttempt'], 2)
                    bridge_check = next(check for observation in proof['observations'] for check in observation['checks'] if check['automationId'] == 'InstalledBootBridge')
                    self.assertEqual(bridge_check['expected'], 'boundFolders=2;matchedUsers=1;bitlockerUnlocked=false')
                else:
                    with self.assertRaises((ValueError, KeyError, FileNotFoundError)):
                        native.assemble(directory)

    def test_native_nonsoak_summary_uses_same_real_controls_without_github_identity(self):
        with tempfile.TemporaryDirectory() as name:
            directory = Path(name)
            fixture(directory)
            facts = native.load(directory / 'installed-boot-observation.json')
            record = dict(current=dict(kernel=facts['kernel'], bootId=facts['bootId'],
                image={'sourceRef': facts['sourceImage']}, writtenAt=facts['capturedAt'],
                bridge=dict(boundFolders=2, matchedUsers=1, bitlockerUnlocked=False)))
            record_path = directory / 'live-record.json'
            native.save(record_path, record)
            with contextlib.redirect_stdout(io.StringIO()):
                native.validate_summary(directory, record_path)
            record['current']['bridge']['matchedUsers'] = 2
            native.save(record_path, record)
            with self.assertRaises(ValueError):
                native.validate_summary(directory, record_path)

    def test_summary_shows_first_boot_bridge_after_a_folder_conversion(self):
        # Run 47392299250: ~/Music was converted after the first boot, so the
        # live count fell from 6 to 5 while the summary showed the record's 6.
        with tempfile.TemporaryDirectory() as name:
            directory = Path(name)
            fixture(directory)
            facts = native.load(directory / 'installed-boot-observation.json')
            boot = dict(kernel=facts['kernel'], bootId=facts['bootId'],
                        image={'sourceRef': facts['sourceImage']}, writtenAt=facts['capturedAt'])
            record = dict(persisted=dict(boot, bridge=dict(boundFolders=2, matchedUsers=1, bitlockerUnlocked=False)),
                          current=dict(boot, bridge=dict(boundFolders=1, matchedUsers=1, bitlockerUnlocked=False)))
            record_path = directory / 'live-record.json'
            native.save(record_path, record)
            with contextlib.redirect_stdout(io.StringIO()):
                native.validate_summary(directory, record_path)
            for field, value in (('boundFolders', 3), ('matchedUsers', 2), ('bitlockerUnlocked', True)):
                changed = json.loads(json.dumps(record))
                changed['current']['bridge'][field] = value
                native.save(record_path, changed)
                with self.subTest(field=field), self.assertRaises(ValueError):
                    native.validate_summary(directory, record_path)


class NativeSummaryCommandTests(unittest.TestCase):
    """The harness reads the exit code and one stderr line of `summary`."""

    def summary(self, change=None, journey='installed-boot-summary', record_change=None):
        with tempfile.TemporaryDirectory() as name:
            directory = Path(name)
            fixture(directory)
            facts = native.load(directory / 'installed-boot-observation.json')
            record = dict(current=dict(kernel=facts['kernel'], bootId=facts['bootId'],
                image={'sourceRef': facts['sourceImage']}, writtenAt=facts['capturedAt'],
                bridge=dict(boundFolders=2, matchedUsers=1, bitlockerUnlocked=False)))
            if record_change:
                record_change(record)
            native.save(directory / 'live-record.json', record)
            if change:
                path = directory / (journey if '.' in journey else journey + '.uia.json')
                data = native.load(path)
                change(data)
                native.save(path, data)
            result = subprocess.run([sys.executable, str(ROOT / 'tests/e2e/native-proof.py'), 'summary',
                                     str(directory), str(directory / 'live-record.json')], capture_output=True, text=True)
        if result.returncode:
            self.assertEqual(len(result.stderr.splitlines()), 1, result.stderr)
            self.assertNotIn('Validated', result.stdout)
        return result.returncode, result.stderr

    @staticmethod
    def control(data, control_id):
        return next(control for control in data['controls'] if control['automationId'] == control_id)

    def test_a_valid_summary_exits_0(self):
        self.assertEqual(self.summary(), (0, ''))

    def test_a_wrong_fact_names_control_expected_and_observed_and_exits_3(self):
        code, error = self.summary(lambda data: self.control(data, 'InstalledBootKernel').update(value='6.99'))
        self.assertEqual(code, 3)
        for part in ('InstalledBootKernel', "'6.12'", "'6.99'"):
            self.assertIn(part, error)
        self.assertNotIn('InstalledBootSource', error)

    def test_two_wrong_facts_are_both_named(self):
        def change(data):
            self.control(data, 'InstalledBootSource')['value'] = 'other:image'
            self.control(data, 'InstalledBootId')['value'] = 'other-boot'
        code, error = self.summary(change)
        self.assertEqual(code, 3)
        for part in ('InstalledBootSource', "'other:image'", 'InstalledBootId', "'other-boot'"):
            self.assertIn(part, error)

    def test_a_difference_that_is_only_white_space_can_be_seen(self):
        code, error = self.summary(lambda data: self.control(data, 'InstalledBootKernel').update(value='6.12\r\n'))
        self.assertEqual(code, 3)
        self.assertIn("'6.12\\r\\n'", error)

    def test_broken_evidence_exits_1_and_names_the_key(self):
        def hide(data): self.control(data, 'InstalledBootKernel')['visible'] = False
        def disable(data): self.control(data, 'InstalledBootKernel')['enabled'] = False
        def double(data): data['controls'].append(dict(self.control(data, 'InstalledBootKernel')))
        def remove(data): data['controls'].remove(self.control(data, 'InstalledBootKernel'))
        def no_text(data): self.control(data, 'InstalledBootKernel')['value'] = None
        summary, windows = 'installed-boot-summary', 'windows-current-observation.json'
        cases = [
            ('hidden', hide, summary, ('InstalledBootKernel', 'visible=False')),
            ('disabled', disable, summary, ('InstalledBootKernel', 'enabled=False')),
            ('duplicate', double, summary, ('InstalledBootKernel', 'matches=2')),
            ('missing', remove, summary, ('InstalledBootKernel', 'matches=0')),
            ('without text', no_text, summary, ('InstalledBootKernel', 'None')),
            ('process', lambda data: data.update(processPath='C:\\other\\Wootc.Shell.exe'), summary,
             ('processPath', "'C:\\other\\Wootc.Shell.exe'", "'C:\\Program Files\\test\\Wootc.Shell.exe'")),
            ('attempt', lambda data: data.update(runAttempt=1), summary, ('runAttempt', '1', '2')),
            ('no attempt', lambda data: data.pop('runAttempt'), summary, ('runAttempt', 'missing')),
            ('frame', lambda data: data.update(framebufferSha256='0' * 64), summary + '.observation.json', ('framebufferSha256', '0' * 64)),
            ('return', lambda data: self.control(data, 'WindowsReturnStatus').update(name='Not ready'), 'windows-return',
             ('WindowsReturnStatus', "'Not ready'", "'Windows is ready'")),
            ('old boot', lambda data: data.update(bootTime='2026-09-20T07:01:00Z'), windows,
             ('bootTime', '2026-09-20T07:01:00Z', '2026-09-20T07:20:00Z')),
        ]
        for name, change, target, parts in cases:
            with self.subTest(name=name):
                code, error = self.summary(change, target)
                self.assertEqual(code, 1)
                for part in parts:
                    self.assertIn(part, error)

    def test_a_wrong_fact_in_broken_evidence_is_named_but_gives_no_product_verdict(self):
        def change(data):
            self.control(data, 'InstalledBootSource')['value'] = 'other:image'
            data['sourceSha'] = 'f' * 40
        code, error = self.summary(change)
        self.assertEqual(code, 1)
        for part in ('sourceSha', "'other:image'"):
            self.assertIn(part, error)

    def test_a_live_bridge_beyond_conversions_exits_1_and_names_the_key(self):
        def change(record):
            record['persisted'] = json.loads(json.dumps(record['current']))
            record['current']['bridge']['matchedUsers'] = 7
        code, error = self.summary(record_change=change)
        self.assertEqual(code, 1)
        self.assertIn('matchedUsers', error)
        self.assertIn('7', error)

    def test_a_missing_or_empty_linux_fact_exits_1(self):
        for value in (None, ''):
            with self.subTest(value=value):
                code, _ = self.summary(record_change=lambda record: record['current'].update(kernel=value))
                self.assertEqual(code, 1)

    def test_a_missing_file_exits_1(self):
        result = subprocess.run([sys.executable, str(ROOT / 'tests/e2e/native-proof.py'), 'summary', '/nonexistent', '/nonexistent'],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(len(result.stderr.splitlines()), 1, result.stderr)


PWSH = shutil.which('pwsh')


@unittest.skipUnless(PWSH, 'pwsh not installed')
class ObserverContinueRouteTests(unittest.TestCase):
    """#294: a standard account's reopened app offers Continue before any
    engine connects. The observer presses what a person presses, no more."""

    def choose(self, connection, controls, mode='continue'):
        """(action, required) that the observer picks for this screen."""
        source = (ROOT / 'tests/e2e/native-proof-observer.ps1').read_text()
        functions = re.findall(r'^function Test-LogonContinueRoute\b.*?^}', source, re.M | re.S)
        block = re.search(r'^    \$actionId = \$null\n.*?(?=^    foreach \(\$id in \$Required\))', source, re.M | re.S)
        listed = ','.join("[pscustomobject]@{automationId='%s';name='%s';enabled=$%s}" % control
                          for control in [('ConnectionStatus', connection, 'true'), *controls])
        script = '\n'.join(["$ErrorActionPreference = 'Stop'", *functions, f"$Mode = '{mode}'",
                            f"$controls = @({listed})", '$elements = @{}',
                            "$Required = @('ResumeMessage','ContinueSetup')", '& {', block[0],
                            '"$actionId|$($Required -join \',\')"', '}', 'exit 0'])
        output = subprocess.check_output([PWSH, '-NoProfile', '-Command', script], text=True).strip()
        action, required = output.split('|')
        return action, required.split(',')

    CONTINUE = ('ContinueSetup', 'Continue', 'true')
    ADMINISTRATOR = ('ResumeAdministrator', 'needs a password', 'true')

    def test_continue_on_the_offline_route_connects_nothing_first(self):
        self.assertEqual(self.choose('Offline', [self.CONTINUE, self.ADMINISTRATOR]),
                         ('', ['ResumeAdministrator', 'ContinueSetup']))

    def test_any_other_offline_screen_still_connects(self):
        for controls in ([], [self.CONTINUE], [self.ADMINISTRATOR],
                         [('ContinueSetup', 'Continue', 'false'), self.ADMINISTRATOR],
                         [self.CONTINUE, self.CONTINUE, self.ADMINISTRATOR]):
            with self.subTest(controls=controls):
                self.assertEqual(self.choose('Offline', controls), ('ConnectEngine', ['ConnectEngine']))

    def test_the_connected_route_and_return_mode_are_unchanged(self):
        both = [self.CONTINUE, self.ADMINISTRATOR]
        self.assertEqual(self.choose('Ready', both), ('', ['ResumeMessage', 'ContinueSetup']))
        self.assertEqual(self.choose('Offline', both, mode='return'), ('ConnectEngine', ['ConnectEngine']))


@unittest.skipUnless(PWSH, 'pwsh not installed')
class ObserverContinueStatusTests(unittest.TestCase):
    """Run 51631045648: 'the screen said:' with nothing after it."""

    def line(self, names):
        source = (ROOT / 'tests/e2e/native-proof-observer.ps1').read_text()
        function = re.search(r'^function Get-ContinueLine\b.*?^}', source, re.M | re.S)
        self.assertIsNotNone(function, 'the observer records only the maintenance status')
        script = f"$ErrorActionPreference = 'Stop'\n{function[0]}\nGet-ContinueLine @{{{names}}}\nexit 0"
        return subprocess.check_output([PWSH, '-NoProfile', '-Command', script], text=True).rstrip('\n')

    def test_the_reason_and_the_connection_are_recorded(self):
        text = self.line("ContinueFailure=\"refused`r`nbecause\"; ConnectionStatus='Offline'")
        self.assertNotIn('\n', text)
        for part in ("ContinueFailure 'refused because'", "ConnectionStatus 'Offline'", 'MaintenanceStatus missing'):
            self.assertIn(part, text)

    def test_a_screen_without_any_of_them_still_says_so(self):
        text = self.line('')
        for part in ('MaintenanceStatus missing', 'ContinueFailure missing', 'ConnectionStatus missing'):
            self.assertIn(part, text)


@unittest.skipUnless(PWSH, 'pwsh not installed')
class ObserverScrollTests(unittest.TestCase):
    """The observer runs only on Windows; its scroll sweep is plain PowerShell."""

    def sweep(self, journey, tries):
        source = (ROOT / 'tests/e2e/native-proof-observer.ps1').read_text()
        function = re.search(r'^function Get-ScrollPercent.*?^}', source, re.M | re.S)
        self.assertIsNotNone(function, 'the observer has no scroll sweep')
        script = function[0] + f"\n0..{tries - 1} | ForEach-Object {{ Get-ScrollPercent '{journey}' $_ }}"
        output = subprocess.check_output([PWSH, '-NoProfile', '-Command', script], text=True)
        return [float(line) for line in output.split()]

    def test_the_sweep_reaches_a_summary_that_neither_end_of_the_page_shows(self):
        # One fixed percent asked for the same place until the wait ended.
        for journey, first in (('installed-boot-summary', 100), ('windows-return', 0), ('first-boot-continue', 0)):
            with self.subTest(journey=journey):
                percents = self.sweep(journey, 22)
                self.assertEqual(percents[0], first)
                self.assertEqual(sorted(percents[:11]), [float(p) for p in range(0, 101, 10)])
                self.assertEqual(percents[11:], percents[:11])


@unittest.skipUnless(PWSH, 'pwsh not installed')
class ObserverForegroundTests(unittest.TestCase):
    """A bare process ID says nothing once the VM is gone: name the window."""

    def describe(self, call):
        source = (ROOT / 'tests/e2e/native-proof-observer.ps1').read_text()
        function = re.search(r'^function Get-ForegroundText.*?^}', source, re.M | re.S)
        self.assertIsNotNone(function, 'the observer does not describe the window in front')
        script = "$ErrorActionPreference = 'Stop'\n" + function[0] + '\n' + call + '\nexit 0'
        return subprocess.check_output([PWSH, '-NoProfile', '-Command', script], text=True).rstrip('\n')

    def test_the_window_in_front_is_named_by_process_class_and_title(self):
        text = self.describe("Get-ForegroundText $PID 'BlockerClass' 'Blocker title'; (Get-Process -Id $PID).ProcessName; $PID")
        text, name, pid = text.split('\n')
        for part in (name, pid, 'BlockerClass', 'Blocker title'):
            self.assertIn(part, text)

    def test_a_process_that_is_gone_still_leaves_its_window(self):
        text = self.describe("Get-ForegroundText ([uint32]2147483646) 'BlockerClass' ''")
        self.assertIn('2147483646', text)
        self.assertIn('BlockerClass', text)

    def test_the_text_is_one_short_line(self):
        # The harness prints at most 300 characters of the observer's state.
        text = self.describe("Get-ForegroundText $PID ('c' * 256) (\"a`r`nb\" + ('t' * 5000))")
        self.assertNotIn('\n', text)
        self.assertNotIn('\r', text)
        self.assertLess(len(text), 220)


@unittest.skipUnless(PWSH, 'pwsh not installed')
class ObserverMissingControlTests(unittest.TestCase):
    """What the return screen shows instead of the control that is missing."""

    def describe(self, mode, controls, journey='installed-boot-summary', missing='InstalledBootSource', connection=None):
        source = (ROOT / 'tests/e2e/native-proof-observer.ps1').read_text()
        functions = re.findall(r'^function Get-(?:ConnectionText|MissingControlText)\b.*?^}', source, re.M | re.S)
        self.assertEqual(len(functions), 2, 'the observer does not describe a missing control')
        listed = ','.join("[ordered]@{automationId='%s';name='%s';enabled=$%s}" % control for control in controls)
        if connection:  # (name, HelpText) of ConnectionStatus, the one control with a recorded HelpText
            listed += ",[ordered]@{automationId='ConnectionStatus';name='%s';enabled=$true;helpText='%s'}" % connection
        script = ("$ErrorActionPreference = 'Stop'\n" + '\n'.join(functions) + "\n$controls = New-Object Collections.Generic.List[object]\n"
                  + f"foreach ($c in @({listed})) {{ $controls.Add($c) }}\n"
                  + f"Get-MissingControlText '{mode}' '{journey}' '{missing}' $controls\nexit 0")
        return subprocess.check_output([PWSH, '-NoProfile', '-Command', script], text=True).rstrip('\n')

    ROUTE = ('StartupRoute', 'Manage the existing installation', 'true')

    def test_the_three_states_can_be_told_apart(self):
        closed = self.describe('return', [self.ROUTE, ('ReadInstallation', 'Read', 'true')])
        unverified = self.describe('return', [self.ROUTE, ('ReadInstallation', 'Read', 'false'), ('ManageCardTitle', 'disk', 'true')])
        partly = self.describe('return', [self.ROUTE, ('ManageCardTitle', 'disk', 'true'), ('ManageInstalledTitle', 'verified', 'true'),
                                          ('ManageBootEvidence', 'evidence', 'true')])
        for text, shown in ((closed, 'no no no enabled'), (unverified, 'yes no no disabled'), (partly, 'yes yes yes missing')):
            card, installed, evidence, read = shown.split()
            for part in (f'ManageCardTitle {card}', f'ManageInstalledTitle {installed}', f'ManageBootEvidence {evidence}', f'ReadInstallation {read}'):
                self.assertIn(part, text)
                self.assertLess(text.index(part), text.index('Manage the existing installation'))
            self.assertIn('InstalledBootSource controls: 0', text)

    def test_the_whole_state_is_one_line_under_the_harness_cut(self):
        long = [('ManageCardTitle', 'disk', 'true'), ('ManageInstalledTitle', 'x', 'true'), ('ManageBootEvidence', 'x', 'true'),
                ('ReadInstallation', 'Read', 'false'), self.ROUTE, ('MaintenanceStatus', 'failed\n' * 200, 'true')]
        text = 'installed-boot-summary: ' + self.describe('return', long)
        self.assertNotIn('\n', text)
        self.assertLess(len(text), 300)
        self.assertIn('ReadInstallation disabled', text)
        self.assertIn('Manage the existing installation', text)

    def test_other_modes_keep_their_text(self):
        text = self.describe('continue', [self.ROUTE], 'first-boot-continue')
        self.assertNotIn('ManageCardTitle', text)
        self.assertIn('Manage the existing installation', text)

    CONNECTING = 'Requesting administrator permission'
    WAITING = [('ConnectEngine', 'Read startup status', 'false'),
               ('StartupRoute', 'Startup status has not been read', 'true')]

    def connecting(self, help_text, name=CONNECTING, mode='return', journey='installed-boot-summary'):
        return self.describe(mode, self.WAITING, journey, 'ConnectEngine', (name, help_text))

    def test_a_disabled_connect_button_names_the_connection_and_its_stage(self):
        help_text = 'Stage:pipe-open; Failure:none; HResult:0; NativeCode:0; Engine:retained-running; Cleanup:none; PrimaryRpc:none; PrimaryStartup:none'
        for mode, journey in (('return', 'installed-boot-summary'), ('continue', 'first-boot-continue')):
            with self.subTest(mode=mode):
                text = self.connecting(help_text, mode=mode, journey=journey)
                self.assertTrue(text.startswith(
                    f"ConnectEngine controls: 1, enabled: False; ConnectionStatus '{self.CONNECTING}', "
                    'Stage:pipe-open; Failure:none; HResult:0; NativeCode:0; Engine:retained-running; app says: '), text)
                self.assertIn('Startup status has not been read', text)
                for word in ('Manage', 'ReadInstallation', 'Cleanup', 'PrimaryRpc'):
                    self.assertNotIn(word, text)

    def test_a_long_connection_text_stays_one_line_under_the_harness_cut(self):
        help_text = 'Stage:rpc-lifecycle-response; Failure:' + 'failed\n' * 200 + '; Engine:exited:1; Cleanup:none'
        text = 'installed-boot-summary: ' + self.connecting(help_text, 'Unavailable: ' + 'long\n' * 200)
        self.assertNotIn('\n', text)
        self.assertLess(len(text), 300)
        # Only the failure and the name are cut, so the fields around them stay.
        for part in ("ConnectionStatus 'Unavailable: ", 'Stage:rpc-lifecycle-response; Failure:failed', 'Engine:exited:1', 'app says: StartupRoute'):
            self.assertIn(part, text)

    def test_a_connection_without_help_text_says_stage_unknown(self):
        self.assertIn(f"ConnectionStatus '{self.CONNECTING}', stage unknown", self.connecting(''))

    def test_help_text_is_recorded_for_the_connection_status_only(self):
        source = (ROOT / 'tests/e2e/native-proof-observer.ps1').read_text()
        # The statements that build one control record, run on stand-in elements.
        record = re.search(r'^            \$control = \[ordered\].*?(?=^            \$controls\.Add)', source, re.M | re.S)
        script = ("$ErrorActionPreference = 'Stop'\n$rect = @{X=0;Y=0;Width=1;Height=1}\n"
                  "foreach ($id in 'ConnectionStatus','ProductName') {\n"
                  "$current = [pscustomobject]@{AutomationId=$id;Name='n';HelpText='Stage:hello';IsOffscreen=$false;IsEnabled=$true;"
                  "ProcessId=1;ControlType=@{ProgrammaticName='t'}}\n" + record[0] + "\n\"$id=$($control.helpText)\" }\nexit 0")
        output = subprocess.check_output([PWSH, '-NoProfile', '-Command', script], text=True).split()
        self.assertEqual(output, ['ConnectionStatus=Stage:hello', 'ProductName='])


@unittest.skipUnless(PWSH, 'pwsh not installed')
class ObserverBehindTests(unittest.TestCase):
    """Run 51298043806: one method that never works must not be the only one."""

    BLOCKERS = (('explorer', 'ApplicationFrameWindow'), ('ApplicationFrameHost', 'ApplicationFrameWindow'))

    def steps(self, process, window_class, tries=200, title=''):
        """The step for each look, from the first look behind to the last."""
        source = (ROOT / 'tests/e2e/native-proof-observer.ps1').read_text()
        function = re.search(r'^function Get-BehindStep.*?^}', source, re.M | re.S)
        self.assertIsNotNone(function, 'the observer has only one way to bring the app forward')
        script = ("$ErrorActionPreference = 'Stop'\n" + function[0] +
                  f"\n1..{tries} | ForEach-Object {{ Get-BehindStep $_ '{process}' '{window_class}' '{title}' }}\nexit 0")
        output = subprocess.check_output([PWSH, '-NoProfile', '-Command', script], text=True).split()
        self.assertEqual(len(output), tries)
        return output

    def test_the_first_looks_only_press_alt_and_ask(self):
        for blocker in self.BLOCKERS:
            with self.subTest(blocker=blocker):
                self.assertEqual(set(self.steps(*blocker, tries=19)), {'ask'})

    def test_the_app_is_restored_before_the_blocker_is_minimised(self):
        for blocker in self.BLOCKERS:
            with self.subTest(blocker=blocker):
                steps = self.steps(*blocker)
                escalations = [step for step in steps if step != 'ask']
                self.assertEqual(escalations[:2], ['restore-app', 'minimise-blocker'])

    def test_closing_comes_only_after_restoring_and_several_minimisings(self):
        for blocker in self.BLOCKERS:
            with self.subTest(blocker=blocker):
                escalations = {look: step for look, step in enumerate(self.steps(*blocker, tries=360), 1)
                               if step != 'ask'}
                closes = [look for look, step in escalations.items() if step == 'close-blocker']
                self.assertEqual(closes, [200, 280, 360])
                before = [step for look, step in escalations.items() if look < 200]
                self.assertEqual(before, ['restore-app', 'minimise-blocker'] * 4 + ['restore-app'])
                self.assertEqual(escalations[240], 'minimise-blocker')

    def test_a_titled_frame_window_is_never_closed(self):
        for blocker in self.BLOCKERS:
            for title in ('Settings', ' '):
                with self.subTest(blocker=blocker, title=title):
                    self.assertEqual(set(self.steps(*blocker, tries=360, title=title)),
                                     {'ask', 'restore-app', 'minimise-blocker'})

    def test_escalations_are_at_least_twenty_looks_apart(self):
        steps = self.steps(*self.BLOCKERS[0])
        looks = [look for look, step in enumerate(steps, 1) if step != 'ask']
        self.assertGreater(len(looks), 2)
        self.assertTrue(all(b - a >= 20 for a, b in zip(looks, looks[1:])), looks)

    def test_no_other_window_is_ever_minimised_or_closed(self):
        for other in (('consent', 'ApplicationFrameWindow'), ('consent.exe', 'ApplicationFrameWindow'),
                      ('consent', 'Credential Dialog Xaml Host'), ('CredentialUIBroker', 'ApplicationFrameWindow'),
                      ('Wootc.Shell', 'ApplicationFrameWindow'), ('Wootc.Shell', 'WinUIDesktopWin32WindowClass'),
                      ('explorer', 'Shell_TrayWnd'), ('explorer', 'Progman'), ('explorer', 'CabinetWClass'),
                      ('explorer', ''), ('', 'ApplicationFrameWindow'), ('', ''), ('notepad', 'ApplicationFrameWindow')):
            with self.subTest(other=other):
                self.assertEqual(set(self.steps(*other, tries=360)), {'ask', 'restore-app'})


@unittest.skipUnless(PWSH, 'pwsh not installed')
class ObserverBehindActionTests(unittest.TestCase):
    """Runs the real start of Observe, up to its first control read, against a
    stand-in desktop: the shell is process 11 with window 1, and window 2 of
    process 22 is the blocker. The rest of Observe needs Windows."""

    DESKTOP = r"""
$ErrorActionPreference = 'Stop'
Add-Type @'
using System;
using System.Collections.Generic;
using System.Text;
public static class NativeProofDesktop {
    public static List<string> Log = new List<string>();
    public static int Front = 2;
    public static string Class = "";
    public static string Title = "";
    public static string[] Children = new string[0];
    // Child i has the handle 100 + i and the fields of Children[i].
    static string Field(IntPtr w, int i, string own) { return (int)w >= 100 ? Children[(int)w - 100].Split(':')[i] : own; }
    public static IntPtr FindWindowEx(IntPtr parent, IntPtr after, IntPtr c, IntPtr t) {
        int next = after == IntPtr.Zero ? 0 : (int)after - 99;
        return next < Children.Length ? (IntPtr)(100 + next) : IntPtr.Zero;
    }
    public static IntPtr GetForegroundWindow() { return (IntPtr)Front; }
    public static uint GetWindowThreadProcessId(IntPtr w, out uint p) { p = (int)w >= 100 ? UInt32.Parse(Field(w, 0, "")) : (uint)((int)w * 11); return 1; }
    public static int GetClassName(IntPtr w, StringBuilder t, int size) { t.Append(Field(w, 1, Class)); return t.Length; }
    public static int GetWindowText(IntPtr w, StringBuilder t, int size) { t.Append(Field(w, 2, Title)); return t.Length; }
    public static bool Visible = true;
    public static int Cloaked = 0;
    public static int DwmResult = 0;
    public static bool IsWindowVisible(IntPtr w) { return Visible; }
    public static int DwmGetWindowAttribute(IntPtr w, int a, out int v, int size) { v = Cloaked; return DwmResult; }
    public static bool SetForegroundWindow(IntPtr w) { Log.Add("front " + w); return false; }
    public static bool ShowWindow(IntPtr w, int c) { Log.Add("show " + w + " " + c); return true; }
    public static bool ShowWindowAsync(IntPtr w, int c) { Log.Add("async " + w + " " + c); return true; }
    public static bool PostMessage(IntPtr w, uint m, IntPtr a, IntPtr b) { Log.Add("post " + w + " " + m); return true; }
    public static bool BringWindowToTop(IntPtr w) { Log.Add("top " + w); return true; }
    public static void keybd_event(byte k, byte s, uint f, UIntPtr e) { Log.Add("key " + k + " " + f); }
}
namespace System.Windows.Automation {
    public enum TreeScope { Children }
    public class PropertyCondition { public PropertyCondition(object property, object value) {} }
    public class AutomationElement {
        public static object ProcessIdProperty = new object();
        public static AutomationElement RootElement = new AutomationElement();
        public object[] FindAll(TreeScope scope, object condition) { return new object[0]; }
    }
}
'@
$config = [pscustomobject]@{packagePath='shell.exe'; identity=[pscustomobject]@{artifactSha256='aa'}}
function Get-FileHash($LiteralPath, $Algorithm) { [pscustomobject]@{Hash='AA'} }
function Get-Process($Name, $Id, $ErrorAction) {
    if ($Name) { return [pscustomobject]@{Id=11; MainWindowHandle=[IntPtr]1; MainModule=[pscustomobject]@{FileName='shell.exe'}} }
    $child = [NativeProofDesktop]::Children | Where-Object { ($_ -split ':')[0] -eq "$Id" -and $Id -ne 22 } | Select-Object -First 1
    [pscustomobject]@{ProcessName=$(if ($child) { ($child -split ':')[3] } else { $blocker })}
}
$script:behindTry = 0
$script:behindStep = 'ask'
function Look($Front) {
    [NativeProofDesktop]::Front = $Front
    [NativeProofDesktop]::Log.Clear()
    $seen = Observe $journey @('WindowsReturnStatus')
    "$seen|$([NativeProofDesktop]::Log -join ',')|$script:why"
}
"""
    ASK = 'show 1 3,key 18 0,key 18 2,front 1'
    RESTORE = 'show 1 3,show 1 6,show 1 3,key 18 0,key 18 2,top 1,front 1'
    MINIMISE = 'show 1 3,async 2 6,key 18 0,key 18 2,front 1'
    CLOSE = 'show 1 3,post 2 16,key 18 0,key 18 2,front 1'

    def looks(self, mode, fronts, blocker='explorer', window_class='ApplicationFrameWindow', title='', hosted=(), journey='windows-return', dwm=0):
        """(calls, reason) of each look; `fronts` is the window in front at each."""
        source = (ROOT / 'tests/e2e/native-proof-observer.ps1').read_text()
        functions = [re.search(rf'^function {name}\b.*?^}}', source, re.M | re.S)[0]
                     for name in ('Get-ForegroundText', 'Get-BehindStep', 'Get-HostedText', 'Get-ShownText')
                     if re.search(rf'^function {name}\b', source, re.M)]
        observe = re.search(r'^function Observe\b.*?(?=^    \$controls = )', source, re.M | re.S)
        self.assertIsNotNone(observe, 'Observe does not start with the look for the window in front')
        script = '\n'.join([self.DESKTOP, *functions, observe[0] + "$script:why = 'reads controls'; return $false }",
                            f"$Mode = '{mode}'; $blocker = '{blocker}'; $journey = '{journey}'",
                            f"[NativeProofDesktop]::Class = '{window_class}'",
                            f"[NativeProofDesktop]::Title = '{title}'",
                            f"[NativeProofDesktop]::DwmResult = {dwm}",
                            # Child windows of the frame, as 'pid:class:title:process'.
                            f"[NativeProofDesktop]::Children = [string[]]@({','.join(repr(child) for child in hosted)})",
                            f"{','.join(map(str, fronts))} | ForEach-Object {{ Look $_ }}", 'exit 0'])
        output = subprocess.check_output([PWSH, '-NoProfile', '-Command', script], text=True).splitlines()
        self.assertEqual(len(output), len(fronts), output)
        looks = [line.split('|') for line in output]
        self.assertEqual({seen for seen, _, _ in looks}, {'False'})  # never a proof from behind
        return [(calls, why) for _, calls, why in looks]

    def test_each_step_acts_on_its_own_window(self):
        for mode in ('return', 'continue'):
            with self.subTest(mode=mode):
                looks = self.looks(mode, [2] * 40)
                self.assertEqual([calls for calls, _ in looks],
                                 [self.ASK] * 19 + [self.RESTORE] + [self.ASK] * 19 + [self.MINIMISE])
                why = looks[-1][1]
                self.assertIn('try 40, last step minimise-blocker', why)
                self.assertLess(why.index("'explorer'"), why.index('try 40'))

    def test_a_blocker_that_stays_is_sent_one_close_message(self):
        looks = self.looks('return', [2] * 200)
        self.assertEqual([(i, calls) for i, (calls, _) in enumerate(looks, 1) if 'post' in calls],
                         [(200, self.CLOSE)])
        self.assertIn('try 200, last step close-blocker', looks[-1][1])

    def test_a_titled_window_is_never_sent_a_close_message(self):
        looks = self.looks('return', [2] * 200, title='Settings')
        self.assertEqual([calls for calls, _ in looks if 'post' in calls], [])

    def test_a_uac_prompt_is_never_minimised_or_closed(self):
        looks = self.looks('return', [2] * 200, 'consent', 'Credential Dialog Xaml Host')
        self.assertEqual([calls for calls, _ in looks if 'async' in calls or 'post' in calls], [])

    def test_a_frame_window_says_what_it_hosts(self):
        # #1234: an untitled explorer frame alone does not name the window.
        hosted = ('22:ApplicationFrameInputSinkWindow::explorer', '15:Windows.UI.Core.CoreWindow:Sign in:SystemSettings')
        for process in ('explorer', 'ApplicationFrameHost'):
            with self.subTest(process=process):
                looks = self.looks('return', [2] * 200, process, hosted=hosted)
                self.assertIn("hosts 'SystemSettings', class 'Windows.UI.Core.CoreWindow', title 'Sign in'", looks[0][1])
                # The report adds no step and no window to act on.
                self.assertEqual([calls for calls, _ in looks], [calls for calls, _ in self.looks('return', [2] * 200, process)])

    def test_the_foreground_window_says_whether_it_can_be_seen(self):
        # #1234: the frame in front of run 53143169978 was in no captured frame.
        for visible, cloaked, dwm, said in (('$true', 0, 0, 'visible yes, cloaked no'), ('$false', 0, 0, 'visible no, cloaked no'),
                                            ('$true', 2, 0, 'visible yes, cloaked yes'),
                                            ('$true', 0, 1, 'visible yes, cloaked unknown')):
            with self.subTest(said=said):
                source = (ROOT / 'tests/e2e/native-proof-observer.ps1').read_text()
                function = re.search(r'^function Get-ShownText\b.*?^}', source, re.M | re.S)[0]
                script = '\n'.join([self.DESKTOP, function, f"[NativeProofDesktop]::Visible = {visible}",
                                    f"[NativeProofDesktop]::Cloaked = {cloaked}",
                                    f"[NativeProofDesktop]::DwmResult = {dwm}", 'Get-ShownText ([IntPtr]2)'])
                self.assertEqual(subprocess.check_output([PWSH, '-NoProfile', '-Command', script], text=True).strip(), said)
        why = self.looks('return', [2])[0][1]
        self.assertIn('visible yes, cloaked no', why)

    def test_a_frame_without_another_apps_window_says_so(self):
        why = self.looks('return', [2], hosted=('22:ApplicationFrameTitleBarWindow::explorer',))[0][1]
        self.assertIn("hosts no other app's window", why)

    def test_other_windows_are_not_said_to_host_anything(self):
        why = self.looks('return', [2], 'notepad', 'Notepad', hosted=('15:Windows.UI.Core.CoreWindow:x:y',))[0][1]
        self.assertNotIn('hosts', why)

    def test_the_hosted_window_keeps_the_state_under_the_harness_cut(self):
        hosted = (f"15:{'c' * 200}:{'t' * 200}:{'p' * 200}",)
        for title in ('', 'f' * 200):
            with self.subTest(title=title[:1]):
                why = self.looks('return', [2] * 200, 'ApplicationFrameHost', title=title, hosted=hosted,
                                 journey='installed-boot-summary', dwm=1)[-1][1]
                self.assertLess(len('installed-boot-summary: ' + why), 300)
                self.assertIn('visible yes, cloaked unknown', why)
                self.assertIn("hosts 'ppp", why)
                self.assertIn('try 200, last step', why)
        # Long class and title, so no frame is read: the foreground text alone is at its cap.
        why = self.looks('return', [2] * 200, window_class='c' * 200, title='f' * 200,
                         journey='installed-boot-summary', dwm=1)[-1][1]
        self.assertLess(len('installed-boot-summary: ' + why), 300)
        self.assertIn('visible yes, cloaked unknown', why)
        self.assertIn('try 200, last step', why)

    def test_install_only_asks(self):
        for calls, why in self.looks('install', [2] * 40):
            self.assertEqual(calls, 'show 1 3,front 1')
            self.assertNotIn('last step', why)

    def test_controls_are_read_only_in_front_and_the_count_starts_again(self):
        looks = self.looks('return', [2] * 20 + [1] + [2] * 20)
        self.assertEqual([i for i, (_, why) in enumerate(looks) if why == 'reads controls'], [20])
        self.assertEqual(looks[20][0], 'show 1 3')
        self.assertIn('try 1, last step ask', looks[21][1])
        self.assertEqual(looks[40][0], self.RESTORE)


if __name__ == '__main__':
    unittest.main()
