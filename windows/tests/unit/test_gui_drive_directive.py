#!/usr/bin/env python3
"""The harness's GUI install directive, per driven frontend."""
import base64
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[2]
BUILDER = ROOT / 'tests/e2e/gui-drive-directive.py'
RUNNER = ROOT / 'tests/e2e/run-e2e.sh'
FIXTURES = ROOT / 'tests/unit/fixtures/e2e-drive'
spec = importlib.util.spec_from_file_location('drive_directive', BUILDER)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
RUN = '20261015-native-fixture'
DIRECTIVE = '0123456789abcdef0123456789abcdef'
IMAGE = 'ghcr.io/tuna-os/yellowfin:gnome'


def build(*args):
    return subprocess.run(['python3', str(BUILDER), *args], text=True, capture_output=True)


class GuiDriveDirectiveTests(unittest.TestCase):
    def test_wails_directive_is_unchanged(self):
        # The construction run-e2e.sh used inline before the native shell.
        value = dict(schemaVersion=1, runId=RUN, directiveId=DIRECTIVE,
                     action='install', image=IMAGE, username='wootc',
                     password='wootc-e2e-pass', hostname='wootc-test')
        legacy = base64.b64encode(json.dumps(value, separators=(',', ':')).encode()).decode()
        result = build('wails', RUN, DIRECTIVE, IMAGE)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), legacy)
        self.assertNotIn('storageId', module.install_directive('wails', RUN, DIRECTIVE, IMAGE))

    def test_native_directive_is_the_shared_golden(self):
        # shell/Wootc.Shell.Tests and app/e2e_drive_receipt_test.go read these bytes.
        result = build('native', RUN, DIRECTIVE, IMAGE)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(base64.b64decode(result.stdout.strip()).decode(),
                         (FIXTURES / 'directive-install.json').read_text())
        self.assertEqual(json.loads(module.install_directive('native', RUN, DIRECTIVE, IMAGE))['storageId'], 'C:')

    def test_switch_keep_reaches_the_native_directive_only_when_asked(self):
        for value, expected in (('1', True), ('0', None), (None, None)):
            env = {k: v for k, v in os.environ.items() if k != 'WOOTC_E2E_SWITCH_KEEP'}
            if value is not None:
                env['WOOTC_E2E_SWITCH_KEEP'] = value
            result = subprocess.run(['python3', str(BUILDER), 'native', RUN, DIRECTIVE, IMAGE],
                                    text=True, capture_output=True, env=env)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIs(json.loads(base64.b64decode(result.stdout.strip())).get('switchKeep'), expected)

    def test_native_directive_migrates_like_a_person_and_records_it(self):
        # Windows-Style Mode on and two of the three seeded apps kept: without
        # them the look checks skip and the app install is never exercised.
        value = json.loads(module.install_directive('native', RUN, DIRECTIVE, IMAGE))
        self.assertIs(value['windowsLook'], True)
        self.assertEqual(value['flatpaks'], ['org.audacityteam.Audacity', 'org.inkscape.Inkscape'])
        result = subprocess.run(['python3', str(BUILDER), '--manifest', 'native'], text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), [
            '#windowsLook=1',
            '#flatpaksSelected=org.audacityteam.Audacity,org.inkscape.Inkscape',
            '#flatpaksDeselected=org.gimp.GIMP'])
        # The deselected app is one the seed makes Windows detect, never one
        # the directive also keeps.
        self.assertNotIn('org.gimp.GIMP', value['flatpaks'])
        self.assertIn('"GIMP 2.10.36"', (ROOT / 'tests/e2e/oem/seed-profile.ps1').read_text())
        wails = subprocess.run(['python3', str(BUILDER), '--manifest', 'wails'], text=True, capture_output=True)
        self.assertEqual((wails.returncode, wails.stdout), (0, ''))
        self.assertNotIn('flatpaks', module.install_directive('wails', RUN, DIRECTIVE, IMAGE))
        self.assertIn('gui-drive-directive.py" --manifest "$GUI_FRONTEND" >> "$MIGRATION_EXPECTED"', RUNNER.read_text())

    def test_refuses_unknown_frontends_and_identities(self):
        for args in (('gtk', RUN, DIRECTIVE, IMAGE), ('native', '', DIRECTIVE, IMAGE),
                     ('wails', RUN, DIRECTIVE.upper(), IMAGE), ('native', RUN, DIRECTIVE, ''),
                     ('native', 'r' * 129, DIRECTIVE, IMAGE), ('wails',)):
            result = build(*args)
            self.assertEqual(result.returncode, 2, args)
            self.assertEqual(result.stdout, '')
        # A long run identity still drives the Wails app as it always did.
        self.assertEqual(build('wails', 'r' * 129, DIRECTIVE, IMAGE).returncode, 0)

    def test_runner_writes_the_selected_frontends_directive(self):
        source = RUNNER.read_text()
        self.assertIn('GUI_FRONTEND="${WOOTC_E2E_GUI_FRONTEND:-native}"', source)
        self.assertIn('python3 "$SCRIPT_DIR/gui-drive-directive.py" "$GUI_FRONTEND" "$RUN_ID" "$drive_directive_id" "$IMAGE_REF"', source)
        self.assertNotIn("<<'PYDRIVE'", source)

    def test_runner_refuses_a_native_run_it_cannot_launch(self):
        # Driving the Wails app while recording a native run would be a green
        # built on a proxy. Without a valid native package (or without the GUI
        # path at all) the refusal comes before any VM work.
        if (ROOT / 'tests/e2e/wootc-files/native-shell/native-package.json').exists():
            self.skipTest('a native package is staged in this checkout')
        for value, args, words in (('native', ['--gui-install'], 'no valid native shell package'),
                                   ('native', [], 'needs --gui-install'),
                                   ('gtk', ['--gui-install'], 'must be native')):
            env = dict(os.environ, WOOTC_E2E_GUI_FRONTEND=value)
            result = subprocess.run(['bash', str(RUNNER), *args], env=env, text=True,
                                    capture_output=True, timeout=60)
            self.assertEqual(result.returncode, 1, result.stderr)
            self.assertIn(words, result.stderr)

    def test_runner_no_longer_refuses_native_outright(self):
        self.assertNotIn('cannot launch the native shell', RUNNER.read_text())


class ReplaceWindowsDirectiveTests(unittest.TestCase):
    """The "Replace Windows" proof (media-writer#35) adds one key, only on request."""

    def test_replace_windows_is_set_only_by_the_proof_cell(self):
        env = {k: v for k, v in os.environ.items() if k != 'WOOTC_E2E_REPLACE_WINDOWS'}
        plain = subprocess.run(['python3', str(BUILDER), 'native', RUN, DIRECTIVE, IMAGE], text=True, capture_output=True, env=env)
        self.assertNotIn('replaceWindows', json.loads(base64.b64decode(plain.stdout.strip())))
        proof = subprocess.run(['python3', str(BUILDER), 'native', RUN, DIRECTIVE, IMAGE], text=True, capture_output=True,
                               env={**env, 'WOOTC_E2E_REPLACE_WINDOWS': '1'})
        value = json.loads(base64.b64decode(proof.stdout.strip()))
        self.assertIs(value['replaceWindows'], True)
        wails = subprocess.run(['python3', str(BUILDER), 'wails', RUN, DIRECTIVE, IMAGE], text=True, capture_output=True,
                               env={**env, 'WOOTC_E2E_REPLACE_WINDOWS': '1'})
        self.assertNotIn('replaceWindows', json.loads(base64.b64decode(wails.stdout.strip())))

    def test_storage_names_the_volume_the_harness_made(self):
        # BitLocker axis (#232): C: is encrypted, so Linux goes on the
        # unencrypted volume the harness made, by its drive letter.
        env = {k: v for k, v in os.environ.items() if k != 'WOOTC_E2E_NATIVE_STORAGE'}
        run = lambda extra: subprocess.run(['python3', str(BUILDER), 'native', RUN, DIRECTIVE, IMAGE],
                                           text=True, capture_output=True, env={**env, **extra})
        self.assertEqual(json.loads(base64.b64decode(run({}).stdout.strip()))['storageId'], 'C:')
        self.assertEqual(json.loads(base64.b64decode(run({'WOOTC_E2E_NATIVE_STORAGE': 'e:'}).stdout.strip()))['storageId'], 'E:')
        self.assertEqual(run({'WOOTC_E2E_NATIVE_STORAGE': 'E:\\wootc'}).returncode, 2)

    def test_disk_size_is_the_directive_size(self):
        result = build('--disk-gb')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(int(result.stdout), json.loads(module.install_directive('native', RUN, DIRECTIVE, IMAGE))['diskSizeGb'])


class LuksPassphraseDirectiveTests(unittest.TestCase):
    """The passphrase lane (#604, run-e2e.sh --luks-passphrase) adds two keys, only on request."""
    ON = {'WOOTC_E2E_LUKS_PASSPHRASE_INSTALL': '1'}

    def build(self, *args, **extra):
        env = {k: v for k, v in os.environ.items() if not k.startswith('WOOTC_E2E_')}
        result = subprocess.run(['python3', str(BUILDER), *args], text=True, capture_output=True, env={**env, **extra})
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.strip()

    def directive(self, frontend, **extra):
        return base64.b64decode(self.build(frontend, RUN, DIRECTIVE, IMAGE, **extra)).decode()

    def test_the_lane_sets_the_encryption_and_the_passphrase_the_runner_types(self):
        value = json.loads(self.directive('native', **self.ON))
        typed = self.build('--luks-passphrase')
        self.assertEqual(value.pop('encryption'), 'luks-passphrase')
        self.assertEqual(value.pop('luksPassphrase'), typed)
        # Nothing else of the install changes.
        self.assertEqual(value, json.loads((FIXTURES / 'directive-install.json').read_text()))

    def test_without_the_variable_the_bytes_are_the_golden(self):
        golden = (FIXTURES / 'directive-install.json').read_text()
        self.assertEqual(self.directive('native'), golden)
        self.assertEqual(self.directive('native', WOOTC_E2E_LUKS_PASSPHRASE_INSTALL='0'), golden)
        self.assertEqual(self.directive('wails', **self.ON), self.directive('wails'))

    def test_the_passphrase_types_the_same_on_a_us_and_a_german_keyboard(self):
        self.assertRegex(self.build('--luks-passphrase'), r'\A[a-x0-9]{8,}\Z')


class WindowsStyleOffTests(unittest.TestCase):
    """The locale.json cell (#665): Windows-Style Mode stays off, as in the shell's default."""
    CASES = ROOT.parent / '.github/workflows'

    def build(self, *args, **extra):
        env = {k: v for k, v in os.environ.items() if not k.startswith('WOOTC_E2E_')}
        return subprocess.run(['python3', str(BUILDER), *args], text=True, capture_output=True, env={**env, **extra})

    def test_the_cell_turns_the_mode_off_and_records_the_path(self):
        off = {'WOOTC_E2E_WINDOWS_STYLE': 'off'}
        value = json.loads(base64.b64decode(self.build('native', RUN, DIRECTIVE, IMAGE, **off).stdout))
        self.assertIs(value['windowsLook'], False)
        lines = self.build('--manifest', 'native', **off).stdout.splitlines()
        self.assertIn('#windowsLook=0', lines)
        self.assertIn('#settingsPath=handoff', lines)
        # A standard account's run has the mode off too, but is not this cell.
        lines = self.build('--manifest', 'native', WOOTC_E2E_NATIVE_STANDARD_USER='1').stdout.splitlines()
        self.assertIn('#windowsLook=0', lines)
        self.assertNotIn('#settingsPath=handoff', lines)
        self.assertNotIn('settingsPath', self.build('--manifest', 'native').stdout)

    def test_the_runner_refuses_a_cell_that_proves_nothing(self):
        env = {k: v for k, v in os.environ.items() if not k.startswith('WOOTC_E2E_')}
        for extra, args in (({'WOOTC_E2E_WINDOWS_STYLE': 'off'}, []),
                            ({'WOOTC_E2E_WINDOWS_STYLE': 'maybe'}, ['--gui-install']),
                            ({'WOOTC_E2E_WINDOWS_LANGUAGE': 'xx-XX'}, ['--gui-install']),
                            ({'WOOTC_E2E_WINDOWS_STYLE': 'off'}, ['--gui-install', '--standard-user'])):
            result = subprocess.run(['bash', str(RUNNER), *args], env={**env, **extra}, text=True, capture_output=True, timeout=60)
            self.assertEqual(result.returncode, 2, (extra, args, result.stderr))
            self.assertIn('WOOTC_E2E_WINDOWS_', result.stderr)

    def test_the_matrix_has_a_latin_and_a_non_latin_cell_and_threads_them(self):
        rows = [l.split('\t') for l in (ROOT / 'tests/e2e/matrix.tsv').read_text().splitlines() if l and not l.startswith('#')]
        cells = {tuple(sorted(r[6].split(','))) for r in rows if len(r) > 6 and 'windows_style=off' in r[6]}
        self.assertEqual(cells, {('gui_install=on', 'windows_language=de-DE', 'windows_style=off'),
                                 ('gui_install=on', 'windows_language=ru-RU', 'windows_style=off')})
        matrix = (self.CASES / 'windows-e2e-matrix.yml').read_text()
        hosted = (self.CASES / 'windows-e2e-hosted.yml').read_text()
        for name in ('windows_style', 'windows_language'):
            self.assertIn(f'{name}: ${{{{ matrix.{name} }}}}', matrix)
            self.assertIn(f'WOOTC_E2E_{name.upper()}: ${{{{ inputs.{name} }}}}', hosted)


if __name__ == '__main__':
    unittest.main()
