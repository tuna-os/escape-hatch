#!/usr/bin/env python3
"""The native shell E2E: its protected package and the guest staging verdicts.

WOOTC_E2E_GUI_FRONTEND=native installs a package (shell + engine +
native-package.json) and drives it. Each check here is a counterexample the
harness must refuse: a gallery build, a package that differs from its
manifest, a copy that did not finish, a guest that was not provisioned, or a
shell running from somewhere other than the installed package.
"""
import hashlib
import json
import importlib.util
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PACKAGE = ROOT / 'tests/e2e/native-package.py'
MODULE = ROOT / 'tests/e2e/lib/gui-native.sh'
MSIX_MODULE = ROOT / 'tests/e2e/lib/msix.sh'
BRAND_SCRIPT = ROOT / 'tests/e2e/e2e-brand.sh'
WORKFLOW = (ROOT.parent / '.github/workflows/windows-e2e-hosted.yml').read_text()
BUILD = '0123456789abcdef0123456789abcdef01234567'


def package(*args):
    return subprocess.run(['python3', str(PACKAGE), *args], text=True, capture_output=True)


def shell(call, **env):
    return subprocess.run(['bash', '-c', f"source '{MODULE}'; {call}"],
                          env=dict(os.environ, **env), text=True, capture_output=True)


def msix_shell(call, **env):
    return subprocess.run(['bash', '-c', f"source '{MSIX_MODULE}'; {call}"],
                          env=dict(os.environ, **env), text=True, capture_output=True)


class NativePackageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name) / 'pkg'
        for name in ('wootc-engine.exe', 'Wootc.Shell.exe', 'Wootc.Shell.dll', 'Wootc.Shell.pri', 'Microsoft.UI.Xaml.dll'):
            (self.dir / name).parent.mkdir(parents=True, exist_ok=True)
            (self.dir / name).write_bytes(name.encode())
        (self.dir / 'Branding').mkdir()
        self.brand = ROOT / 'app/branding/bluefin/brand.json'
        (self.dir / 'Branding/brand.json').write_bytes(self.brand.read_bytes())

    def tearDown(self):
        self.tmp.cleanup()

    def write(self):
        return package('write', str(self.dir), BUILD, 'bluefin', str(self.brand))

    def test_write_then_check_round_trips_the_identity(self):
        self.assertEqual(self.write().returncode, 0)
        manifest = json.loads((self.dir / 'native-package.json').read_text())
        self.assertEqual(set(manifest), {'schemaVersion', 'protocolVersion', 'buildId', 'brandId', 'files'})
        self.assertEqual(manifest['files']['Branding/brand.json'], manifest['files']['Branding/brand.json'].lower())
        self.assertNotIn('native-package.json', manifest['files'])
        result = package('check', str(self.dir))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), f'buildId={BUILD} brandId=bluefin files=6')

    def test_the_gallery_build_is_refused(self):
        (self.dir / 'Wootc.Shell.Gallery.dll').write_bytes(b'g')
        result = self.write()
        self.assertEqual(result.returncode, 1)
        self.assertIn('screen gallery', result.stderr)
        (self.dir / 'Wootc.Shell.Gallery.dll').unlink()
        (self.dir / 'Fixtures/install-progress').mkdir(parents=True)
        (self.dir / 'Fixtures/install-progress/success.ndjson').write_bytes(b'{}')
        self.assertIn('screen gallery', self.write().stderr)

    def test_a_changed_or_added_file_fails_the_check(self):
        self.assertEqual(self.write().returncode, 0)
        (self.dir / 'wootc-engine.exe').write_bytes(b'replaced')
        result = package('check', str(self.dir))
        self.assertEqual(result.returncode, 1)
        self.assertIn('wootc-engine.exe', result.stderr)
        (self.dir / 'wootc-engine.exe').write_bytes(b'wootc-engine.exe')
        self.assertEqual(package('check', str(self.dir)).returncode, 0)
        (self.dir / 'extra.dll').write_bytes(b'x')
        self.assertIn('extra.dll', package('check', str(self.dir)).stderr)

    def test_a_missing_engine_or_wrong_brand_is_refused(self):
        self.assertEqual(package('write', str(self.dir), BUILD, 'bazzite', str(ROOT / 'app/branding/bazzite/brand.json')).returncode, 1)
        (self.dir / 'wootc-engine.exe').unlink()
        self.assertIn('wootc-engine.exe', self.write().stderr)

    def test_a_windows_checkout_brand_with_crlf_is_the_same_brand(self):
        # windows-latest checks out brand.json with CRLF (run 38843668488).
        crlf = self.brand.read_bytes().replace(b'\n', b'\r\n')
        self.assertNotEqual(crlf, self.brand.read_bytes())
        (self.dir / 'Branding/brand.json').write_bytes(crlf)
        self.assertEqual(self.write().returncode, 0)
        self.assertEqual(package('check', str(self.dir)).returncode, 0)

    def test_a_different_brand_content_is_still_refused(self):
        (self.dir / 'Branding/brand.json').write_bytes((ROOT / 'app/branding/bazzite/brand.json').read_bytes())
        self.assertIn('differs from the selected source brand', self.write().stderr)

    def test_identity_must_be_a_commit_and_a_known_brand(self):
        self.assertEqual(package('write', str(self.dir), BUILD.upper(), 'bluefin', str(self.brand)).returncode, 1)
        self.assertEqual(package('write', str(self.dir), BUILD, 'gtk', str(self.brand)).returncode, 1)

    def test_an_existing_manifest_is_never_overwritten(self):
        self.assertEqual(self.write().returncode, 0)
        self.assertIn('refusing to overwrite', self.write().stderr)

    def test_no_manifest_fails_the_check(self):
        self.assertIn('no manifest', package('check', str(self.dir)).stderr)


class GuestVerdictTests(unittest.TestCase):
    INSTALLED = '\r\n'.join([
        'package-files: recorded=212 present=212',
        'package-digests: Wootc.Shell.exe wootc-engine.exe',
        'package-brand: bluefin',
        'package-build: ' + BUILD,
        'install-method: inno',
        'inno-uninstall-entry: wootc-native-preview-bluefin_is1 C:\\Program Files\\wootc Native Preview\\bluefin\\',
        'inno-uninstallers: 1',
        'machine-env: WOOTC_E2E_DRIVE=1 WOOTC_PRELOAD=0',
        'uac: ConsentPromptBehaviorAdmin=0',
        'uac-lua: EnableLUA=1',
        'native-package-installed', ''])
    # What a robocopy leaves: no uninstall entry, no uninstaller.
    COPIED = (INSTALLED.replace('install-method: inno', 'install-method: robocopy')
              .replace('inno-uninstall-entry: wootc-native-preview-bluefin_is1 C:\\Program Files\\wootc Native Preview\\bluefin\\\r\n', '')
              .replace('inno-uninstallers: 1', 'inno-uninstallers: 0'))

    def installed(self, out, method='inno'):
        return shell('gui_native_installed_proven "$OUT"', OUT=out, NATIVE_BRAND='bluefin',
                     NATIVE_INSTALLER=method).returncode

    def test_a_whole_provisioned_package_passes(self):
        self.assertEqual(self.installed(self.INSTALLED), 0)
        self.assertEqual(self.installed(self.COPIED, 'robocopy'), 0)

    def test_an_inno_run_needs_what_only_the_installer_writes(self):
        # A copied package is never accepted as an installed one.
        self.assertNotEqual(self.installed(self.COPIED, 'inno'), 0)
        self.assertNotEqual(self.installed(self.INSTALLED.replace('inno-uninstallers: 1', 'inno-uninstallers: 2')), 0)
        self.assertNotEqual(self.installed(self.INSTALLED.replace('preview-bluefin_is1', 'preview-bazzite_is1')), 0)
        self.assertNotEqual(self.installed(self.INSTALLED.replace('install-method: inno', 'install-method: robocopy')), 0)
        # A robocopy run states its method; an unknown method passes nothing.
        self.assertNotEqual(self.installed(self.INSTALLED, 'robocopy'), 0)
        self.assertNotEqual(self.installed(self.INSTALLED, ''), 0)

    def test_installer_exit_codes(self):
        for raw, want in (('rc=0', 'ok'), ('rc=0\r\n', 'ok'), ('rc=1', 'failed'), ('rc=2', 'failed'), ('rc=7', 'failed'),
                          ('rc=8', 'failed'), ('rc=1223', 'failed'), ('rc=-1', 'failed'), ('rc=0x1', 'pending'), ('pending', 'pending'), ('', 'pending'), ('rc=', 'pending')):
            self.assertEqual(shell('gui_native_exit_verdict "$RAW"', RAW=raw).stdout.strip(), want, raw)

    def test_each_missing_proof_is_refused(self):
        for line in ('native-package-installed', 'machine-env: WOOTC_E2E_DRIVE=1 WOOTC_PRELOAD=0',
                     'uac: ConsentPromptBehaviorAdmin=0', 'package-brand: bluefin',
                     'package-digests: Wootc.Shell.exe wootc-engine.exe'):
            self.assertNotEqual(self.installed(self.INSTALLED.replace(line + '\r\n', '')), 0, line)
        self.assertNotEqual(self.installed(''), 0)

    def test_a_partial_copy_or_digest_mismatch_is_refused(self):
        self.assertNotEqual(self.installed(self.INSTALLED.replace('present=212', 'present=211')), 0)
        self.assertNotEqual(self.installed(self.INSTALLED.replace('recorded=212 present=212', 'recorded=0 present=0')), 0)
        self.assertNotEqual(self.installed(self.INSTALLED + 'PACKAGE-DIGEST-MISMATCH: wootc-engine.exe\r\n'), 0)
        self.assertNotEqual(self.installed(self.INSTALLED.replace('ConsentPromptBehaviorAdmin=0', 'ConsentPromptBehaviorAdmin=5')), 0)

    def test_btrfs_override_is_written_to_the_guest_machine_environment(self):
        with tempfile.TemporaryDirectory() as tmp:
            captured = Path(tmp) / 'powershell.txt'
            call = r'''
qga_powershell() {
    printf '%s' "$1" > "$CAPTURE"
    printf '%s\n' \
        'package-files: recorded=1 present=1' \
        'package-digests: Wootc.Shell.exe wootc-engine.exe' \
        'package-brand: bluefin' \
        'install-method: msix' \
        'msix-identity: EscapeHatch.EscapeHatch EscapeHatch.EscapeHatch_fjygz19jrdjsa CN=00398F6B-4DAD-4526-90A6-2903E9F842C0 0.0.1.0' \
        'machine-env: WOOTC_E2E_DRIVE=1 WOOTC_PRELOAD=0' \
        'machine-filesystem: btrfs' \
        'uac: ConsentPromptBehaviorAdmin=0' \
        'native-package-installed'
}
msix_install() { :; }
step() { :; }
pass() { :; }
gui_native_stage_package
'''
            result = shell(call, CAPTURE=str(captured), WOOTC_E2E_FILESYSTEM='btrfs',
                           NATIVE_BRAND='bluefin', NATIVE_INSTALLER='msix',
                           NATIVE_UNELEVATED='1')
            self.assertEqual(result.returncode, 0, result.stderr)
            script = captured.read_text()
            self.assertIn(
                "Set-ItemProperty -LiteralPath $envKey -Name WOOTC_E2E_FILESYSTEM -Value 'btrfs' -Type String",
                script,
            )
            self.assertIn('machine-filesystem: " + $e.WOOTC_E2E_FILESYSTEM', script)

    def test_robocopy_exit_codes(self):
        for raw, want in (('rc=0', 'ok'), ('rc=1\r\n', 'ok'), ('rc=7', 'ok'), ('rc=8', 'failed'),
                          ('rc=16', 'failed'), ('pending', 'pending'), ('', 'pending'), ('rc=', 'pending')):
            self.assertEqual(shell('gui_native_copy_verdict "$RAW"', RAW=raw).stdout.strip(), want, raw)

    def test_the_running_shell_must_be_the_installed_package(self):
        good = 'single-instance: 1 Wootc.Shell.exe\r\nnative-shell-path: C:\\Program Files\\wootc Native Preview\\bluefin\\bundle\\Wootc.Shell.exe\r\n'
        call = 'gui_native_shell_path_proven "$OUT"'
        self.assertEqual(shell(call, OUT=good, NATIVE_BRAND='bluefin').returncode, 0)
        for bad in (good.replace('bluefin', 'bazzite'), good.replace('Program Files', 'Users\\wootc\\Downloads'),
                    good.replace('native-shell-path: ', 'native-shell-path: '), 'single-instance: 1 Wootc.Shell.exe'):
            if bad == good:
                continue
            self.assertNotEqual(shell(call, OUT=bad, NATIVE_BRAND='bluefin').returncode, 0, bad)

    def test_the_bundle_path_is_where_the_preview_installer_puts_it(self):
        result = shell('gui_native_bundle_ps', NATIVE_BRAND='bluefin')
        self.assertEqual(result.returncode, 0)
        self.assertIn('$env:ProgramW6432', result.stdout)
        self.assertIn('$bundle = Join-Path $pf "wootc Native Preview\\bluefin\\bundle"', result.stdout)
        iss = (ROOT / 'shell/packaging/preview.iss').read_text()
        self.assertIn('DefaultDirName={autopf}\\wootc Native Preview\\{#BrandId}', iss)
        self.assertIn('DestDir: "{app}\\bundle"', iss)
        self.assertNotEqual(shell('gui_native_bundle_ps', NATIVE_BRAND='blue fin').returncode, 0)


class MsixReportingTests(unittest.TestCase):
    def test_checklist_items_keep_their_lines_and_report_workflow_annotations(self):
        with tempfile.TemporaryDirectory() as tmp:
            summary = Path(tmp) / 'summary.md'
            result = msix_shell(
                'msix_item FAIL 4 "diagnostic"; '
                'msix_item PASS 5 "diagnostic"; '
                'msix_item NOT_RUN 6 "diagnostic"',
                GITHUB_STEP_SUMMARY=str(summary))
            self.assertEqual(result.returncode, 0, result.stderr)
            for status, item in (('FAIL', 4), ('PASS', 5), ('NOT RUN', 6)):
                self.assertRegex(result.stdout, re.compile(
                    rf'^{status}: checklist item {item}:', re.MULTILINE))
            for command, item in (('error', 4), ('notice', 5), ('notice', 6)):
                self.assertRegex(result.stdout, re.compile(
                    rf'^::{command} title=MSIX checklist item {item}::', re.MULTILINE))
            summary_text = summary.read_text()
            self.assertIn('FAIL: checklist item 4:', summary_text)
            self.assertIn('::error title=MSIX checklist item 4::', summary_text)
            self.assertIn('PASS: checklist item 5:', summary_text)
            self.assertIn('::notice title=MSIX checklist item 5::', summary_text)
            self.assertIn('NOT RUN: checklist item 6:', summary_text)
            self.assertIn('::notice title=MSIX checklist item 6::', summary_text)

    def test_items_are_recorded_for_the_failure_annotation(self):
        with tempfile.TemporaryDirectory() as tmp:
            record = Path(tmp) / 'checklist'
            result = msix_shell(
                'set -Eeuo pipefail; msix_item PASS 5 "a"; msix_item FAIL 6 "b"; msix_not_run_items',
                WOOTC_MSIX_CHECKLIST=str(record), MSIX_USB_WRITE='true')
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(record.read_text().split(), ['5=PASS', '6=FAIL', '3=NOT_RUN', '8=NOT_RUN'])
            record.unlink()
            msix_shell('msix_not_run_items', WOOTC_MSIX_CHECKLIST=str(record), MSIX_USB_WRITE='false', MSIX_UPDATE='true')
            self.assertEqual(record.read_text().split(), ['3=NOT_RUN', '6=NOT_RUN'])

    def test_each_reason_is_kept_beside_the_checklist(self):
        with tempfile.TemporaryDirectory() as tmp:
            record = Path(tmp) / 'msix-checklist.txt'
            msix_shell('msix_item NOT_RUN "1 gui" $\'why-one\\nsecond-line\'; msix_not_run_items',
                       WOOTC_MSIX_CHECKLIST=str(record))
            reasons = (Path(tmp) / 'msix-checklist-reasons.txt').read_text().splitlines()
            self.assertEqual(reasons[0], '1 gui=NOT_RUN why-one second-line')
            self.assertEqual([line.split()[0] for line in reasons[1:]],
                             ['3=NOT_RUN', '6=NOT_RUN', '8=NOT_RUN'])
            self.assertEqual(record.read_text().splitlines(), ['1 gui=NOT_RUN', '3=NOT_RUN', '6=NOT_RUN', '8=NOT_RUN'])

    def test_an_unwritable_record_changes_nothing(self):
        call = 'set -Eeuo pipefail; trap "echo ABORTED" ERR; msix_item PASS 5 "a"; msix_not_run_items; echo DONE'
        plain = msix_shell(call)
        self.assertIn('DONE', plain.stdout)
        with tempfile.TemporaryDirectory() as tmp:
            broken = msix_shell(call, WOOTC_MSIX_CHECKLIST=tmp)
        self.assertEqual((broken.returncode, broken.stdout, broken.stderr), (0, plain.stdout, ''))


class FailureReportingTests(unittest.TestCase):
    def report(self, checklist):
        """The failure annotation, with the text checklist recorded (None: no file)."""
        with tempfile.TemporaryDirectory() as tmp:
            ledger, record = Path(tmp) / 'failures', Path(tmp) / 'checklist'
            ledger.write_text('the first failure\n')
            if checklist is not None:
                record.write_text(checklist)
            result = subprocess.run(
                ['bash', '-c', f"set -Eeuo pipefail; trap 'echo ABORTED' ERR; "
                 f"source '{ROOT / 'tests/e2e/lib/result-runner.sh'}'; wootc_report_failure 1"],
                env=dict(os.environ, WOOTC_FAILURE_LEDGER=str(ledger), WOOTC_MSIX_CHECKLIST=str(record)),
                text=True, capture_output=True)
        self.assertEqual((result.returncode, result.stderr), (0, ''))
        return result.stdout

    def test_the_annotation_has_the_checklist_results(self):
        plain = self.report(None)
        self.assertNotIn('checklist', plain)
        self.assertEqual(self.report(''), plain)
        self.assertEqual(self.report('torn line\n'), plain)
        # In item order; a FAIL stays when the same item is recorded again.
        self.assertEqual(self.report('6=PASS\n4=FAIL\n4=PASS\n8=NOT_RUN\n::error::x\n'),
                         plain.rstrip('\n') + '; MSIX checklist: 4=FAIL 6=PASS 8=NOT_RUN\n')

    def test_the_annotation_keeps_the_boot_result_of_item_6(self):
        plain = self.report(None).rstrip('\n')
        # As msix_item records them: the boot claim is apart from the write.
        for boot in ('PASS', 'FAIL'):
            with self.subTest(boot=boot), tempfile.TemporaryDirectory() as tmp:
                record = Path(tmp) / 'checklist'
                msix_shell(f'msix_item PASS 6 a; msix_item {boot} "6 boot" b; msix_item NOT_RUN 8 c',
                           WOOTC_MSIX_CHECKLIST=str(record))
                self.assertEqual(self.report(record.read_text()),
                                 plain + f'; MSIX checklist: 6=PASS 6 boot={boot} 8=NOT_RUN\n')
        self.assertEqual(self.report('6 boot=FAIL\n6 boot=PASS\n'), plain + '; MSIX checklist: 6 boot=FAIL\n')

    def test_the_runner_starts_with_no_old_checklist_record(self):
        runner = (ROOT / 'tests/e2e/run-e2e.sh').read_text()
        lines = [line for line in runner.splitlines() if 'WOOTC_MSIX_CHECKLIST' in line]
        with tempfile.TemporaryDirectory() as tmp:
            old = Path(tmp) / 'msix-checklist.txt'
            old.write_text('6=PASS\n')
            reasons = Path(tmp) / 'msix-checklist-reasons.txt'
            reasons.write_text('6=PASS from another run\n')
            result = subprocess.run(['bash', '-euc', '\n'.join([*lines, 'echo "$WOOTC_MSIX_CHECKLIST"'])],
                                    env=dict(os.environ, ARTIFACT_DIR=tmp), text=True, capture_output=True)
            self.assertEqual(result.stdout.strip(), str(old), result.stderr)
            self.assertFalse(old.exists())
            self.assertFalse(reasons.exists())

    def test_nonzero_run_annotation_names_the_step_and_first_ledger_entry(self):
        reporter = ROOT / 'tests/e2e/lib/result-runner.sh'
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Path(tmp) / 'failures'
            ledger.write_text('first measured failure\nlater failure\n')
            result = subprocess.run(
                ['bash', '-c',
                 'source "$1"; WOOTC_FAILURE_LEDGER="$2"; '
                 'WOOTC_LAST_STEP="MSIX install"; wootc_report_failure 1',
                 '_', str(reporter), str(ledger)],
                text=True, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            lines = result.stdout.splitlines()
            self.assertEqual(len(lines), 1)
            self.assertRegex(lines[0], r'^::error::')
            self.assertIn('MSIX install', lines[0])
            self.assertIn('first measured failure', lines[0])
            self.assertNotIn('later failure', lines[0])

            success = subprocess.run(
                ['bash', '-c',
                 'source "$1"; WOOTC_FAILURE_LEDGER="$2"; '
                 'WOOTC_LAST_STEP="MSIX install"; wootc_report_failure 0',
                 '_', str(reporter), str(ledger)],
                text=True, capture_output=True)
            self.assertEqual(success.returncode, 0, success.stderr)
            self.assertEqual(success.stdout, '')

        runner = (ROOT / 'tests/e2e/run-e2e.sh').read_text()
        self.assertIn('wootc_report_failure "$result"', runner)


class OptionTests(unittest.TestCase):
    def test_the_options_and_their_defaults(self):
        for installer, unelevated, ok in (('inno', '1', True), ('robocopy', '0', True), ('', '1', False),
                                          ('msi', '1', False), ('inno', '', False), ('inno', 'yes', False)):
            result = shell('gui_native_options_valid', NATIVE_INSTALLER=installer, NATIVE_UNELEVATED=unelevated)
            self.assertEqual(result.returncode == 0, ok, (installer, unelevated))
        runner = (ROOT / 'tests/e2e/run-e2e.sh').read_text()
        self.assertIn('NATIVE_INSTALLER="${WOOTC_E2E_NATIVE_INSTALLER:-inno}"', runner)
        self.assertIn('NATIVE_UNELEVATED="${WOOTC_E2E_NATIVE_UNELEVATED:-1}"', runner)

    def test_only_an_unelevated_native_run_drops_the_task_run_level(self):
        for frontend, unelevated, want in (('native', '1', 'LIMITED'), ('native', '0', 'HIGHEST'),
                                           ('wails', '1', 'HIGHEST'), ('wails', '', 'HIGHEST')):
            result = shell('gui_task_runlevel', GUI_FRONTEND=frontend, NATIVE_UNELEVATED=unelevated)
            self.assertEqual(result.stdout.strip(), want, (frontend, unelevated))

    def test_an_unelevated_launcher_is_readable_without_administrators(self):
        # Run 38888315334: the /RL LIMITED task could not read
        # C:\\wootc\\launch-gui.cmd (SYSTEM and Administrators only, and a
        # limited token holds Administrators deny-only), so it exited 1 and
        # the shell never started.
        state = (ROOT / 'tests/e2e/state-trust.ps1').read_text()
        self.assertIn("'O:BAG:BAD:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)'", state)
        limited = shell('gui_launcher_path', GUI_FRONTEND='native', NATIVE_UNELEVATED='1').stdout.strip()
        self.assertFalse(limited.lower().startswith('c:\\wootc\\'), limited)
        ps = shell('gui_launcher_ps', GUI_FRONTEND='native', NATIVE_UNELEVATED='1').stdout
        self.assertIn(f"$launcher = '{limited}'", ps)
        self.assertIn('(A;OICI;0x1200a9;;;BU)', ps)   # Users: read and execute only
        self.assertNotIn(';;;BU)(', ps.replace('(A;OICI;0x1200a9;;;BU)', ''))
        # The elevated launches keep their launcher where it was.
        for frontend, unelevated in (('native', '0'), ('wails', '1')):
            self.assertEqual(shell('gui_launcher_path', GUI_FRONTEND=frontend, NATIVE_UNELEVATED=unelevated).stdout.strip(),
                             'C:\\wootc\\launch-gui.cmd')
        runner = (ROOT / 'tests/e2e/run-e2e.sh').read_text()
        self.assertIn('"@ | Set-Content -Path $launcher -Encoding ascii', runner)
        self.assertIn('/TR $launcher /RU $who /IT /RL $rl /F', runner)
        self.assertNotIn('/TR C:\\wootc\\launch-gui.cmd', runner)


    def test_the_installer_is_the_one_for_this_build_and_brand(self):
        with tempfile.TemporaryDirectory() as tmp:
            call = 'gui_native_installer_file "$DIR" bluefin ' + BUILD
            self.assertNotEqual(shell(call, DIR=tmp).returncode, 0)
            want = Path(tmp) / f'bluefin-native-preview-{BUILD}.exe'
            want.write_bytes(b'MZ')
            result = shell(call, DIR=tmp)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.strip(), str(want))
            # Another brand's or build's installer is not this run's.
            self.assertNotEqual(shell('gui_native_installer_file "$DIR" bazzite ' + BUILD, DIR=tmp).returncode, 0)
            self.assertNotEqual(shell('gui_native_installer_file "$DIR" bluefin ' + '1' * 40, DIR=tmp).returncode, 0)
            # Two candidates are ambiguous; an empty file is no installer.
            (Path(tmp) / 'other.exe').write_bytes(b'MZ')
            self.assertNotEqual(shell(call, DIR=tmp).returncode, 0)
            (Path(tmp) / 'other.exe').unlink()
            want.write_bytes(b'')
            self.assertNotEqual(shell(call, DIR=tmp).returncode, 0)

    def test_the_installer_name_matches_preview_iss(self):
        iss = (ROOT / 'shell/packaging/preview.iss').read_text()
        self.assertIn('OutputBaseFilename={#BrandId}-native-preview-{#BuildId}', iss)
        self.assertIn('AppId=wootc-native-preview-{#BrandId}', iss)


class IntegrityTests(unittest.TestCase):
    SID = 'S-1-5-21-1111111111-2222222222-3333333333-1001'
    BUNDLE = 'C:\\Program Files\\wootc Native Preview\\bluefin\\bundle\\'
    GOOD = '\r\n'.join([
        f'native-integrity: role=shell pid=4100 rid=0x2000 elevated=0 sid={SID} path={BUNDLE}Wootc.Shell.exe',
        f'native-integrity: role=engine-config pid=4200 rid=0x3000 elevated=1 sid={SID} path={BUNDLE}wootc-engine.exe',
        f'native-integrity: role=engine-install pid=4300 rid=0x3000 elevated=1 sid={SID} path={BUNDLE}wootc-engine.exe',
        'native-integrity-done', ''])

    def proven(self, fn, out):
        return shell(f'{fn} "$OUT"', OUT=out, NATIVE_BRAND='bluefin').returncode

    def test_the_split_passes(self):
        self.assertEqual(self.proven('gui_native_shell_unelevated_proven', self.GOOD), 0)
        self.assertEqual(self.proven('gui_native_engine_elevated_proven', self.GOOD), 0)

    def test_an_elevated_shell_is_not_unelevated(self):
        # Exactly what the /RL HIGHEST launch of run 38857241312 would print.
        out = self.GOOD.replace('pid=4100 rid=0x2000 elevated=0', 'pid=4100 rid=0x3000 elevated=1')
        self.assertNotEqual(self.proven('gui_native_shell_unelevated_proven', out), 0)
        out = self.GOOD.replace('pid=4100 rid=0x2000 elevated=0', 'pid=4100 rid=0x2000 elevated=1')
        self.assertNotEqual(self.proven('gui_native_shell_unelevated_proven', out), 0)

    def test_the_engine_must_be_the_install_session_elevated_for_the_same_user(self):
        no_install = '\r\n'.join(l for l in self.GOOD.split('\r\n') if 'engine-install' not in l)
        self.assertNotEqual(self.proven('gui_native_engine_elevated_proven', no_install), 0)
        medium = self.GOOD.replace('pid=4300 rid=0x3000 elevated=1', 'pid=4300 rid=0x2000 elevated=0')
        self.assertNotEqual(self.proven('gui_native_engine_elevated_proven', medium), 0)
        other = self.GOOD.replace(f'pid=4300 rid=0x3000 elevated=1 sid={self.SID}',
                                  'pid=4300 rid=0x3000 elevated=1 sid=S-1-5-21-9-9-9-500')
        self.assertNotEqual(self.proven('gui_native_engine_elevated_proven', other), 0)
        system = self.GOOD.replace('pid=4300 rid=0x3000', 'pid=4300 rid=0x4000')
        self.assertNotEqual(self.proven('gui_native_engine_elevated_proven', system), 0)
        stray = self.GOOD.replace(f'pid=4300 rid=0x3000 elevated=1 sid={self.SID} path={self.BUNDLE}',
                                  f'pid=4300 rid=0x3000 elevated=1 sid={self.SID} path=C:\\Users\\wootc\\')
        self.assertNotEqual(self.proven('gui_native_engine_elevated_proven', stray), 0)

    def test_an_administrators_shared_engine_is_proven_like_an_install_engine(self):
        # ADR 0006, decision 2: the check engine also serves the first install.
        prove = lambda out: self.proven('gui_native_engine_elevated_proven', out)
        lines = [l for l in self.GOOD.split('\r\n') if 'engine-config' not in l]
        shared = '\r\n'.join(lines).replace('role=engine-install', 'role=engine-handoff')
        self.assertEqual(prove(shared), 0)
        engine = f'pid=4300 rid=0x3000 elevated=1 sid={self.SID} path={self.BUNDLE}'
        for bad in (engine.replace('rid=0x3000 elevated=1', 'rid=0x2000 elevated=0'),
                    engine.replace('elevated=1', 'elevated=0'),
                    engine.replace(self.SID, 'S-1-5-21-9-9-9-500'),
                    engine.replace(self.BUNDLE, 'C:\\Users\\wootc\\')):
            self.assertIn(engine, shared)
            self.assertNotEqual(prove(shared.replace(engine, bad)), 0, bad)
        self.assertNotEqual(prove(shared.replace('role=engine-handoff', 'role=engine-config')), 0)

    def test_silence_or_an_unreadable_token_proves_nothing(self):
        for fn in ('gui_native_shell_unelevated_proven', 'gui_native_engine_elevated_proven'):
            self.assertNotEqual(self.proven(fn, ''), 0)
            self.assertNotEqual(self.proven(fn, self.GOOD.replace('native-integrity-done', '')), 0)
            unreadable = self.GOOD.replace(f'rid=0x2000 elevated=0 sid={self.SID} path=', 'error=token-5 path=')
            self.assertNotEqual(self.proven(fn, unreadable), 0)

    def test_two_shells_are_refused(self):
        two = self.GOOD.replace('native-integrity-done', self.GOOD.split('\r\n')[0].replace('4100', '4101') + '\r\nnative-integrity-done')
        self.assertNotEqual(self.proven('gui_native_shell_unelevated_proven', two), 0)
        self.assertNotEqual(self.proven('gui_native_engine_elevated_proven', two), 0)

    def test_the_probe_reads_the_mandatory_label_and_the_install_purpose(self):
        probe = shell('gui_native_integrity_ps').stdout
        self.assertIn('Query(token, 25)', probe)          # TokenIntegrityLevel
        self.assertIn('Query(token, 20)', probe)          # TokenElevation
        self.assertIn('--purpose\\s+install', probe)
        self.assertIn('native-integrity-done', probe)
        self.assertNotIn("'@\n}", probe.replace("'@\n}\nforeach", ''))  # one here-string, closed at column 0
        runas = (ROOT / 'shell/Wootc.Shell.Native/RunasLaunch.cs').read_text()
        self.assertIn('start.ArgumentList.Add("--purpose"); start.ArgumentList.Add("install");', runas)

    def test_an_unelevated_run_requires_both_assertions(self):
        runner = (ROOT / 'tests/e2e/run-e2e.sh').read_text()
        self.assertIn('RESULT_REQUIRED="$RESULT_REQUIRED,native-shell-unelevated,native-engine-elevated"', runner)
        module = MODULE.read_text()
        self.assertIn('product_pass native-shell-unelevated ', module)
        self.assertIn('product_pass native-engine-elevated ', module)


class ResultLedgerTests(unittest.TestCase):
    def test_a_native_run_requires_the_native_shell_assertion(self):
        runner = (ROOT / 'tests/e2e/run-e2e.sh').read_text()
        self.assertIn('if [ "$GUI_FRONTEND" = native ]; then RESULT_REQUIRED=gui-install,native-shell; fi', runner)
        self.assertIn('product_pass native-shell ', runner)
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Path(tmp) / 'ledger.jsonl'
            result = subprocess.run(['python3', str(ROOT / 'tests/e2e/lib/results.py'), 'init', str(ledger), 'run-1',
                                     '--scenario', 'full-cycle', '--required', 'gui-install,native-shell'],
                                    text=True, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            started = json.loads(ledger.read_text().splitlines()[0])
            self.assertIn('native-shell', started['requiredAssertions'])


class ResultContractTests(unittest.TestCase):
    def test_every_optional_assertion_the_runner_requires_is_a_known_contract(self):
        # run 38884385205 refused at startup: results.py rejected
        # native-shell-unelevated as an unknown optional assertion.
        runner = (ROOT / 'tests/e2e/run-e2e.sh').read_text()
        names = set()
        for value in re.findall(r'RESULT_REQUIRED="?([^"\s;]+)"?', runner):
            names.update(n for n in value.split(',') if n and not n.startswith('$'))
        self.assertTrue({'gui-install', 'native-shell', 'native-shell-unelevated', 'native-engine-elevated'} <= names, names)
        with tempfile.TemporaryDirectory() as tmp:
            result = subprocess.run(['python3', str(ROOT / 'tests/e2e/lib/results.py'), 'init', str(Path(tmp) / 'l.jsonl'),
                                     'run-1', '--scenario', 'full-cycle', '--required', ','.join(sorted(names))],
                                    text=True, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)


class WorkflowTests(unittest.TestCase):
    def job(self, name):
        start = WORKFLOW.index(f'\n  {name}:\n')
        end = re.search(r'\n  [\w-]+:\n', WORKFLOW[start + 1:])
        return WORKFLOW[start:start + 1 + end.start()] if end else WORKFLOW[start:]

    def needs(self, name):
        found = re.search(r'^    needs: (.+)$', self.job(name), re.M)
        return set(re.findall(r'[\w-]+', found.group(1))) if found else set()

    def test_no_job_polls_for_another_jobs_artifact(self):
        # A polling job holds a runner slot for its whole wait (#361).
        self.assertNotIn('wait-run-artifact', WORKFLOW)
        self.assertNotRegex(WORKFLOW, r'actions/runs/\S*/artifacts')
        self.assertEqual(self.needs('native-shell'), set())
        self.assertEqual(self.needs('native-engine'), set())
        self.assertEqual(self.needs('native-installer'), {'native-shell', 'native-engine'})
        self.assertEqual(self.needs('e2e'), {'native-shell', 'native-engine', 'native-installer'})

    def test_every_consumer_takes_the_name_its_producer_published(self):
        # Names carry the producer's attempt. A consumer that made the name
        # from its own attempt would look for an artifact that a producer
        # carried over by "re-run failed jobs" never published (release run
        # 44920191678 attempt 2).
        names = re.findall(r'^\s+(NATIVE_\w+_ARTIFACT): (e2e-native-.*)$', WORKFLOW, re.M)
        self.assertEqual(len(names), 5, names)
        self.assertEqual(len(dict(names)), 5, names)
        for variable, value in names:
            self.assertTrue(value.endswith('-${{ github.run_id }}-${{ github.run_attempt }}'), (variable, value))
        downloads = 0
        for job in ('native-shell', 'native-engine', 'native-installer', 'e2e'):
            for name in re.findall(r'uses: actions/download-artifact@\S+\n\s+with:\n\s+name: (.*)', self.job(job)):
                downloads += 1
                source = re.fullmatch(r'\$\{\{ needs\.([\w-]+)\.outputs\.(\w+) \}\}', name)
                self.assertIsNotNone(source, name)
                self.assertIn(source.group(1), self.needs(job))
                # Empty unless that upload succeeded.
                self.assertRegex(self.job(source.group(1)),
                                 rf"\n      {source.group(2)}: \$\{{\{{ steps\.\w+\.outcome == 'success' && env\.NATIVE_\w+_ARTIFACT \|\| '' \}}\}}\n")
        self.assertEqual(downloads, 7)

    def caps(self, text):
        """(default, own-kernel replace_windows) minutes of a timeout-minutes line."""
        line = re.search(r'^\s+timeout-minutes: (.+)$', text, re.M)[1]
        if line.isdigit():
            return int(line), int(line)
        found = re.fullmatch(r'\$\{\{ \(inputs\.own_kernel && inputs\.replace_windows\) && (\d+) \|\| (\d+) \}\}', line)
        self.assertIsNotNone(found, line)
        return int(found[2]), int(found[1])

    def test_the_lowered_job_caps_stay_low(self):
        # About 1.5x the measured p95 (#359); these were 280 and 330 minutes.
        for job, ceiling in (('native-shell', 60), ('e2e', 150)):
            self.assertLessEqual(self.caps(self.job(job))[0], ceiling, job)

    def test_only_the_replace_windows_own_kernel_lane_gets_the_longer_e2e_cap(self):
        # Run 53242784286 exceeded 140 minutes and never reached
        # native-own-kernel-boot. Every other cell keeps the lower cap.
        e2e = self.job('e2e')
        default, own_kernel = self.caps(e2e)
        self.assertEqual((default, own_kernel), (140, 270))
        step = e2e[e2e.index('- name: Run the E2E (restores base image'):]
        step = step[:step.index('\n      - name:', 1)]
        step_default, step_own_kernel = self.caps(step)
        # The job limit covers the setup steps before the E2E step, the E2E
        # step itself and the always() evidence, diagnostic and upload steps.
        SETUP_RESERVE = 30
        EVIDENCE_RESERVE = 25
        self.assertLessEqual(step_own_kernel + SETUP_RESERVE + EVIDENCE_RESERVE, own_kernel)
        # Other cells: no new step cap, so the job cap alone bounds them (the
        # 128 min longest passing job leaves no room for a tighter step cap).
        self.assertEqual(step_default, 360)

    def test_the_e2e_job_still_reports_when_a_producer_failed_or_was_skipped(self):
        e2e = self.job('e2e')
        # A default `if` would skip the job: no red e2e, and no run at all for
        # the cells that skip the native jobs.
        self.assertIn('\n    if: ${{ !cancelled() }}\n', e2e)
        step = e2e[e2e.index('- name: Refuse a native run without its package'):]
        script = re.search(r'run: \|\n(.*?)\n\n', step, re.S).group(1)
        self.assertLess(e2e.index('- name: Refuse a native run'), e2e.index('actions/download-artifact'))
        names = dict.fromkeys(('SHELL_ARTIFACT', 'ENGINE_ARTIFACT', 'BOOT_ARTIFACT', 'INSTALLER_ARTIFACT'), 'x')
        run = lambda **env: subprocess.run(['bash', '-euc', script], env=dict(os.environ, **{**names, **env}),
                                           text=True, capture_output=True)
        self.assertEqual(run().returncode, 0)
        for name in names:
            result = run(**{name: ''})
            self.assertEqual(result.returncode, 1, name)
            self.assertIn('::error::', result.stdout)

    def test_the_installer_is_compiled_on_windows_around_the_run_engine(self):
        installer = self.job('native-installer')
        self.assertIn('runs-on: windows-latest', installer)
        self.assertIn('native-package.py write out/native-shell', installer)
        self.assertIn('python tests/e2e/native-package.py check out/native-shell', installer)
        self.assertIn('./shell/packaging/compile-preview.ps1 -BrandId $env:BRAND', installer)
        # Only an unavailable compiler may fall back, and it says so.
        self.assertIn("-notlike 'INNO-UNAVAILABLE:*') { throw }", installer)
        self.assertIn('::warning::', installer)

    def test_the_signing_seed_stays_in_the_engine_job(self):
        engine = self.job('native-engine')
        # build-boot-artifacts.sh signs and then deletes the seed; it runs
        # before anything is uploaded (test_boot_artifacts.py runs it).
        self.assertLess(engine.index('tests/e2e/build-boot-artifacts.sh'), engine.index('actions/upload-artifact'))
        for job in ('native-shell', 'native-installer', 'e2e'):
            self.assertNotIn('signmanifest', self.job(job))
            self.assertNotIn('MANIFEST_KEY', self.job(job))

    def test_the_e2e_job_uses_the_signed_boot_artifacts(self):
        e2e = self.job('e2e')
        self.assertIn('[ "$NATIVE" = true ] && FLAGS+=(--skip-build)', e2e)
        self.assertIn('WOOTC_E2E_PRESIGNED_PUBLIC=', e2e)
        self.assertIn('echo "WOOTC_E2E_NATIVE_INSTALLER=inno" >> "$GITHUB_ENV"', e2e)
        self.assertIn('echo "WOOTC_E2E_NATIVE_INSTALLER=robocopy" >> "$GITHUB_ENV"', e2e)
        self.assertIn('::error::the native-installer job did not produce the preview installer', e2e)
        self.assertIn("WOOTC_E2E_NATIVE_UNELEVATED: ${{ inputs.native_unelevated && '1' || '0' }}", e2e)

    def test_the_e2e_never_publishes_the_gallery(self):
        publishes = [line for line in WORKFLOW.splitlines() if 'dotnet publish' in line]
        self.assertEqual(len(publishes), 1)
        self.assertNotIn('NativeGallery', publishes[0])
        self.assertIn('-p:NativeBuildId=${{ github.sha }}', WORKFLOW)
        self.assertIn('-X main.nativeBuildID=${{ github.sha }}', WORKFLOW)

    def test_the_engine_carries_the_runs_manifest_key(self):
        self.assertIn('-X main.artifactPublicKey=$public', WORKFLOW)
        self.assertIn('native-package.py write', WORKFLOW)

    def test_brands_match_the_workflow_choice(self):
        for image, brand in (('ghcr.io/projectbluefin/bluefin:stable', 'bluefin'),
                             ('ghcr.io/projectbluefin/dakota:latest', 'bluefin'),
                             ('ghcr.io/example/unclaimed:latest', 'wootc'),
                             # The Bluefin installer offers only bluefin and
                             # dakota: an LTS run drives the generic installer,
                             # which offers it (run 49731253095).
                             ('ghcr.io/ublue-os/bluefin:lts', 'wootc'),
                             ('ghcr.io/tuna-os/yellowfin:gnome', 'wootc')):
            result = subprocess.run(['bash', str(BRAND_SCRIPT), image], text=True, capture_output=True)
            self.assertEqual(result.stdout.strip(), brand, result.stderr)


PACKAGE_ROOT = 'C:\\Program Files\\WindowsApps\\EscapeHatch.EscapeHatch_0.0.1.0_x64__fjygz19jrdjsa\\'
FAMILY = 'EscapeHatch.EscapeHatch_fjygz19jrdjsa'
PUBLISHER = 'CN=00398F6B-4DAD-4526-90A6-2903E9F842C0'


class MsixInstallTests(unittest.TestCase):
    """--msix-package: the guest installs the dev-signed MSIX instead of the
    preview installer (checklist item 3 of issue #92, windows/docs/msix.md)."""
    INSTALLED = '\r\n'.join([
        'package-files: recorded=212 present=212',
        'package-digests: Wootc.Shell.exe wootc-engine.exe',
        'package-brand: bluefin',
        'package-build: ' + BUILD,
        'install-method: msix',
        f'msix-identity: EscapeHatch.EscapeHatch {FAMILY} {PUBLISHER} 0.0.1.0',
        'machine-env: WOOTC_E2E_DRIVE=1 WOOTC_PRELOAD=0',
        'uac: ConsentPromptBehaviorAdmin=0',
        'native-package-installed', ''])

    def installed(self, out):
        return shell('gui_native_installed_proven "$OUT"', OUT=out, NATIVE_BRAND='bluefin',
                     NATIVE_INSTALLER='msix').returncode

    def test_non_msix_stage_script_defines_msix_false_with_only_gui_native_sourced(self):
        for method in ('inno', 'robocopy'):
            result = shell('msix_verify_ps', NATIVE_INSTALLER=method)
            self.assertEqual(result.returncode, 0)
            self.assertEqual(result.stdout.strip(), '$msix = $false')
            self.assertNotIn('command not found', result.stderr)

    def test_msix_is_a_valid_installer_option(self):
        self.assertEqual(shell('gui_native_options_valid', NATIVE_INSTALLER='msix', NATIVE_UNELEVATED='1').returncode, 0)

    def test_the_bundle_is_where_windows_put_the_package(self):
        result = shell('gui_native_bundle_ps', NATIVE_BRAND='bluefin', NATIVE_INSTALLER='msix')
        self.assertEqual(result.returncode, 0)
        self.assertIn('Get-AppxPackage -AllUsers -Name EscapeHatch.EscapeHatch', result.stdout)
        self.assertNotIn('ProgramW6432', result.stdout)

    def test_a_package_registered_under_the_reserved_identity_passes(self):
        self.assertEqual(self.installed(self.INSTALLED), 0)

    def test_a_wrong_identity_or_a_missing_identity_is_refused(self):
        self.assertNotEqual(self.installed(self.INSTALLED.replace(FAMILY, 'Other.App_abcdefghijklm')), 0)
        self.assertNotEqual(self.installed(self.INSTALLED.replace(PUBLISHER, 'CN=someone')), 0)
        self.assertNotEqual(self.installed(self.INSTALLED.replace(f'msix-identity: EscapeHatch.EscapeHatch {FAMILY} {PUBLISHER} 0.0.1.0\r\n', '')), 0)
        # An Inno install is not an MSIX install.
        self.assertNotEqual(self.installed(self.INSTALLED.replace('install-method: msix', 'install-method: inno')), 0)

    def test_the_shell_must_run_from_the_package_folder(self):
        call = 'gui_native_shell_path_proven "$OUT"'
        good = 'native-shell-path: ' + PACKAGE_ROOT + 'Wootc.Shell.exe\r\n'
        self.assertEqual(shell(call, OUT=good, NATIVE_BRAND='bluefin', NATIVE_INSTALLER='msix').returncode, 0)
        for bad in (good.replace('WindowsApps', 'Temp'), good.replace('EscapeHatch.EscapeHatch_', 'Other.App_'),
                    'native-shell-path: C:\\Program Files\\wootc Native Preview\\bluefin\\bundle\\Wootc.Shell.exe\r\n'):
            self.assertNotEqual(shell(call, OUT=bad, NATIVE_BRAND='bluefin', NATIVE_INSTALLER='msix').returncode, 0, bad)
        # The preview installer's folder is no longer the right one.
        self.assertNotEqual(shell(call, OUT=good, NATIVE_BRAND='bluefin', NATIVE_INSTALLER='inno').returncode, 0)

    def test_the_elevated_engine_must_run_from_the_package_folder(self):
        sid = 'S-1-5-21-1-2-3-1001'
        shell_line = f'native-integrity: role=shell pid=4 rid=0x2000 elevated=0 sid={sid} path={PACKAGE_ROOT}Wootc.Shell.exe'
        engine = f'native-integrity: role=engine-install pid=9 rid=0x3000 elevated=1 sid={sid} path={PACKAGE_ROOT}wootc-engine.exe'
        call = 'gui_native_engine_elevated_proven "$OUT"'
        out = '\r\n'.join([shell_line, engine, 'native-integrity-done', ''])
        self.assertEqual(shell(call, OUT=out, NATIVE_BRAND='bluefin', NATIVE_INSTALLER='msix').returncode, 0)
        moved = out.replace(PACKAGE_ROOT + 'wootc-engine.exe', 'C:\\wootc\\install\\wootc-engine.exe')
        self.assertNotEqual(shell(call, OUT=moved, NATIVE_BRAND='bluefin', NATIVE_INSTALLER='msix').returncode, 0)


class StandardAccountEngineTests(unittest.TestCase):
    """#294: a standard account's check engine also serves the install session."""
    PERSON = 'S-1-5-21-1-2-3-1002'
    ADMIN = 'S-1-5-21-1-2-3-1001'

    def proven(self, role, sid):
        bundle = IntegrityTests.BUNDLE
        out = '\r\n'.join([
            f'native-integrity: role=shell pid=4 rid=0x2000 elevated=0 sid={self.PERSON} path={bundle}Wootc.Shell.exe',
            f'native-integrity: role={role} pid=9 rid=0x3000 elevated=1 sid={sid} path={bundle}wootc-engine.exe',
            'native-integrity-done', ''])
        module = MODULE.parent / 'standard-user.sh'
        return subprocess.run(['bash', '-c', f"source '{MODULE}'; source '{module}'; STANDARD_USER_SID={self.PERSON}; "
                               'gui_native_engine_elevated_for_standard_user "$OUT"'],
                              env=dict(os.environ, OUT=out, NATIVE_BRAND='bluefin')).returncode == 0

    def test_the_shared_engine_is_an_install_engine_of_the_administrator(self):
        self.assertTrue(self.proven('engine-handoff', self.ADMIN))
        self.assertTrue(self.proven('engine-install', self.ADMIN))
        self.assertFalse(self.proven('engine-config', self.ADMIN))
        self.assertFalse(self.proven('engine-handoff', self.PERSON))

    def test_the_probe_names_the_shared_engine_from_its_launch_argument(self):
        self.assertIn('--then-install(\\s|$)', shell('gui_native_integrity_ps').stdout)
        self.assertIn('start.ArgumentList.Add("--then-install");', (ROOT / 'shell/Wootc.Shell.Native/RunasLaunch.cs').read_text())


class MsixChecklistTests(unittest.TestCase):
    """Each checklist line is PASS, FAIL or NOT RUN with its item number."""

    def item(self, call, **env):
        return subprocess.run(['bash', '-c', f"source '{MODULE}'; source '{MSIX_MODULE}'; {call}"],
                              env=dict(os.environ, **env), text=True, capture_output=True)

    def test_manual_items_print_not_run_with_their_number_and_reason(self):
        out = self.item('msix_not_run_items').stdout
        self.assertIn('NOT RUN: manual checklist item 6:', out)
        self.assertIn('NOT RUN: manual checklist item 8:', out)
        self.assertIn('USB', out)
        self.assertIn('recovery task', out)

    def test_item_lines_name_the_item(self):
        pass_out = self.item('msix_item NOT_RUN 7 "needs uninstall_check"').stdout
        self.assertTrue(pass_out.startswith('NOT RUN: checklist item 7:'))
        self.assertIn('::notice title=MSIX checklist item 7::', pass_out)

    def test_msix_launcher_uses_machine_environment_not_explorer_handoff(self):
        msix = shell('gui_native_launcher_environment', NATIVE_INSTALLER='msix')
        self.assertEqual(msix.returncode, 0)
        self.assertEqual(msix.stdout, '')
        preview = shell('gui_native_launcher_environment', NATIVE_INSTALLER='inno')
        self.assertEqual(preview.returncode, 0)
        self.assertEqual(preview.stdout.splitlines(), [
            'set WOOTC_E2E_DRIVE=1',
            'set WOOTC_PRELOAD=0',
        ])

    def test_missing_activated_shell_drive_mode_fails_checklist_item_four(self):
        missing = self.item('msix_drive_mode_failure "$OUT"', OUT='shell-env: WOOTC_E2E_DRIVE=0 WOOTC_PRELOAD=0')
        self.assertEqual(missing.returncode, 0)
        self.assertRegex(missing.stdout, r'^FAIL: checklist item 4: .+')
        present = self.item('msix_drive_mode_failure "$OUT"', OUT='shell-env: WOOTC_E2E_DRIVE=1 WOOTC_PRELOAD=0')
        self.assertNotEqual(present.returncode, 0)

    def test_missing_shell_environment_probe_is_not_a_checklist_failure(self):
        result = self.item('msix_drive_mode_failure "$OUT"', OUT='shell-env: unavailable')
        self.assertEqual(result.returncode, 2)
        self.assertNotIn('FAIL: checklist item 4:', result.stdout)

    def test_failed_qga_shell_environment_query_is_infrastructure_failure(self):
        result = self.item(
            'qga_powershell() { printf "guest agent unavailable\\n"; return 37; }; '
            'infra_fail() { printf "INFRA: %s\\n" "$*"; }; '
            'product_fail() { printf "PRODUCT: %s\\n" "$*"; }; '
            'msix_drive_mode_check'
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn('INFRA:', result.stdout)
        self.assertIn('QGA', result.stdout)
        self.assertIn('37', result.stdout)
        self.assertIn('guest agent unavailable', result.stdout)
        self.assertNotIn('FAIL: checklist item 4:', result.stdout)
        self.assertNotIn('PRODUCT:', result.stdout)

    def test_successful_qga_query_with_missing_shell_drive_mode_is_checklist_failure(self):
        result = self.item(
            'qga_powershell() { printf "shell-env: WOOTC_E2E_DRIVE=0 WOOTC_PRELOAD=0\\n"; }; '
            'infra_fail() { printf "INFRA: %s\\n" "$*"; }; '
            'product_fail() { printf "PRODUCT: %s\\n" "$*"; }; '
            'msix_drive_mode_check'
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn('FAIL: checklist item 4:', result.stdout)
        self.assertIn('PRODUCT:', result.stdout)
        self.assertNotIn('INFRA:', result.stdout)

    def test_registry_correct_but_activated_shell_environment_missing_is_checklist_failure(self):
        result = self.item(
            'qga_powershell() { printf "machine-env: WOOTC_E2E_DRIVE=1 WOOTC_PRELOAD=0\\n"; '
            'printf "shell-env: WOOTC_E2E_DRIVE=0 WOOTC_PRELOAD=0\\n"; }; '
            'infra_fail() { printf "INFRA: %s\\n" "$*"; }; '
            'product_fail() { printf "PRODUCT: %s\\n" "$*"; }; '
            'msix_drive_mode_check'
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn('FAIL: checklist item 4:', result.stdout)
        self.assertIn('PRODUCT:', result.stdout)
        self.assertNotIn('INFRA:', result.stdout)

    def test_activated_shell_environment_is_authoritative_over_machine_registry(self):
        result = self.item(
            'qga_powershell() { printf "machine-env: WOOTC_E2E_DRIVE=0 WOOTC_PRELOAD=0\\n"; '
            'printf "shell-env: WOOTC_E2E_DRIVE=1 WOOTC_PRELOAD=0\\n"; }; '
            'infra_fail() { printf "INFRA: %s\\n" "$*"; }; '
            'product_fail() { printf "PRODUCT: %s\\n" "$*"; }; '
            'msix_drive_mode_check'
        )
        self.assertEqual(result.returncode, 0)
        self.assertNotIn('FAIL: checklist item 4:', result.stdout)
        self.assertNotIn('INFRA:', result.stdout)

    def test_absent_shell_probe_is_not_classified_before_startup(self):
        result = self.item(
            'qga_powershell() { printf "machine-env: WOOTC_E2E_DRIVE=1 WOOTC_PRELOAD=0\\n"; '
            'printf "shell-env: unavailable\\n"; }; '
            'infra_fail() { printf "INFRA: %s\\n" "$*"; }; '
            'product_fail() { printf "PRODUCT: %s\\n" "$*"; }; '
            'info() { printf "INFO: %s\\n" "$*"; }; '
            'msix_drive_mode_check'
        )
        self.assertEqual(result.returncode, 0)
        self.assertNotIn('PRODUCT:', result.stdout)
        self.assertNotIn('INFO:', result.stdout)

    def test_the_package_removal_proof_needs_every_claim(self):
        good = '\r\n'.join(['msix-removed: registered=0', 'msix-folder: gone', 'msix-scheme: unresolved',
                            'wootc-state: install=absent state=absent', 'msix-removal-done', ''])
        run = lambda out: self.item('msix_removal_proven "$OUT"', OUT=out).returncode
        self.assertEqual(run(good), 0)
        for line in ('msix-removed: registered=0', 'msix-folder: gone', 'msix-scheme: unresolved', 'msix-removal-done'):
            self.assertNotEqual(run(good.replace(line + '\r\n', '')), 0, line)
        self.assertNotEqual(run(good.replace('registered=0', 'registered=1')), 0)
        self.assertNotEqual(run(good.replace('install=absent', 'install=present')), 0)
        self.assertNotEqual(run(''), 0)

    REMOVAL_CLAIMS = ('registration', 'package-folder', 'link-scheme', r'C:\wootc\install',
                      r'C:\wootc\state.json', 'done-marker')

    def test_the_removal_failure_names_each_claim_that_does_not_hold(self):
        good = '\r\n'.join(['msix-removed: registered=0', 'msix-folder: gone', 'msix-scheme: unresolved',
                            'wootc-state: install=absent state=absent', 'msix-removal-done', ''])

        def failures(out):
            result = self.item('set -euo pipefail; msix_removal_failures "$OUT"', OUT=out)
            self.assertEqual(result.returncode, 0, result.stderr)
            return dict(entry.rsplit('=', 1) for entry in result.stdout.split())

        self.assertEqual(failures(good), {})
        for old, new, claim in (('registered=0', 'registered=1', 'registration'),
                                ('msix-folder: gone', 'msix-folder: present', 'package-folder'),
                                ('msix-scheme: unresolved', 'msix-scheme: resolved', 'link-scheme'),
                                ('install=absent', 'install=present', r'C:\wootc\install'),
                                ('state=absent', 'state=present', r'C:\wootc\state.json')):
            with self.subTest(changed=new):
                self.assertEqual(failures(good.replace(old, new)), {claim: 'present'})
        for line, claims in (('msix-removed: registered=0', ['registration']),
                             ('msix-folder: gone', ['package-folder']),
                             ('msix-scheme: unresolved', ['link-scheme']),
                             ('wootc-state: install=absent state=absent',
                              [r'C:\wootc\install', r'C:\wootc\state.json']),
                             ('msix-removal-done', ['done-marker'])):
            with self.subTest(removed=line):
                self.assertEqual(failures(good.replace(line + '\r\n', '')),
                                 dict.fromkeys(claims, 'not-observed'))
        self.assertEqual(failures(''), dict.fromkeys(self.REMOVAL_CLAIMS, 'not-observed'))

    def test_the_item_seven_failure_line_carries_the_failed_claims(self):
        result = self.item(
            'set -euo pipefail; step() { :; }; product_fail() { printf "PRODUCT: %s\\n" "$*"; }; '
            'msix_user_run() { MSIX_USER_OUT=$(printf "msix-removed: registered=0\\nmsix-folder: gone"); }; '
            'qga_powershell() { printf "wootc-state: install=present state=absent\\r\\nmsix-removal-done\\r\\n"; }; '
            'msix_removal_check', WOOTC_E2E_UNINSTALL='1')
        self.assertEqual(result.returncode, 0, result.stderr)
        line = next(l for l in result.stdout.splitlines() if l.startswith('FAIL: checklist item 7:'))
        self.assertEqual(dict(re.findall(r'(\S+)=(present|not-observed)(?!\S)', line)),
                         {r'C:\wootc\install': 'present', 'link-scheme': 'not-observed'})
        self.assertIn('PRODUCT:', result.stdout)


class MsixGuiCheckTests(unittest.TestCase):
    """Items 1 to 3 on the VM desktop: a PASS needs an observed result."""
    LINK = 'tunaos-media-writer://build/?target=yellowfin%3Agnome%3Alinux%2Famd64'

    def verdict(self, name, out):
        result = msix_shell(f'set -euo pipefail; msix_gui_{name}_verdict "$OUT"', OUT=out.replace('\n', '\r\n'))
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.split()[0]

    def test_the_settings_entry_needs_a_searched_settings_window(self):
        seen = 'settings-window: found\nsettings-search: done\n'
        self.assertEqual(self.verdict('settings', seen + 'settings-entry: present\nsettings-done'), 'PASS')
        absent = seen + 'settings-entry: absent\n'
        self.assertEqual(self.verdict('settings', absent + 'settings-list: readable\nsettings-done'), 'FAIL')
        # Absent from a list in which no entry at all can be read proves nothing.
        self.assertEqual(self.verdict('settings', absent + 'settings-done'), 'NOT_RUN')
        for out in ('', 'settings-done', 'settings-window: found\nsettings-done', seen):
            self.assertEqual(self.verdict('settings', out), 'NOT_RUN', out)

    def test_a_settings_check_that_is_not_run_names_the_step_that_failed(self):
        window = 'settings-window: found\n'
        searched = window + 'settings-search: done\n'
        for out, step in (
                ('', 'window'), ('settings-done', 'window'),
                (window + 'settings-done', 'search-box'),
                (window + 'settings-failed: set-text\nsettings-done', 'set-text'),
                (searched + 'settings-entry: absent\nsettings-failed: set-text\nsettings-done', 'set-text'),
                (searched + 'settings-entry: absent\nsettings-done', 'list-not-readable'),
                (searched + 'settings-failed: read-list\nsettings-done', 'list-not-readable'),
                (searched, 'list-not-readable')):
            with self.subTest(out=out):
                result = msix_shell('set -euo pipefail; msix_gui_settings_verdict "$OUT"', OUT=out)
                self.assertEqual(result.stdout.split()[:2], ['NOT_RUN', f'step={step}:'], result.stderr)

    # Stands in for UI Automation, which only Windows has. $env:FAULT says what
    # breaks. An element tree that changes under a read throws.
    SETTINGS_FAKES = r'''
function El($type, $name) { [pscustomobject]@{ Current = [pscustomobject]@{ ControlType = [pscustomobject]@{ ProgrammaticName = "ControlType.$type" }; Name = $name; AutomationId = "" } } }
$tree = [pscustomobject]@{}
$tree | Add-Member ScriptMethod FindAll { El "Button" "Back"; El "Text" ""; El "Text" "Apps heading"; El "ListItem" "Some App, 1.0"; El "Edit" "Search apps" }
$Automation = [pscustomobject]@{ RootElement = $tree }
$script:calls = @{}
function Test-Fault([string]$step) {
    $script:calls[$step]++
    if ($env:FAULT -eq "$step-throws" -or ($env:FAULT -eq "$step-flaky" -and $script:calls[$step] -le 2)) { throw "gone: $step" }
}
function Start-Sleep { }
function Start-Process { Test-Fault "start" }
function Find-Window { Test-Fault "window"; $tree }
function Find-SearchBox { $tree }
function Set-Search($box, [string]$text) { if ($text -eq "Microsoft Edge") { Test-Fault "set-edge" } else { Test-Fault "set" } }
function Find-Entry($window, [string]$name) {
    if ($name -eq "Microsoft Edge") { Test-Fault "edge"; if ($env:FAULT -ne "edge-missing") { $true } }
    else { Test-Fault "entry"; if ($env:FAULT -notlike "*edge*" -and $env:FAULT -ne "entry-flaky") { $true } }
}
'''

    def settings_run(self, fault):
        script = msix_shell('msix_gui_settings_ps').stdout
        script = re.sub(r'(?m)^(Add-Type|\$Automation =).*\n', '', script)
        script = script.replace('[System.Windows.Automation.Condition]::TrueCondition', '$null')
        script = script.replace('$Automation::RootElement', '$Automation.RootElement')
        head, start, flow = script.partition('Start-Process "ms-settings:appsfeatures"')
        self.assertTrue(start)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'settings.ps1'
            path.write_text(head + self.SETTINGS_FAKES + start + flow)
            result = subprocess.run(['pwsh', '-NoProfile', '-File', str(path)], text=True, capture_output=True,
                                    env=dict(os.environ, FAULT=fault), timeout=120)
        verdict = msix_shell('set -euo pipefail; msix_gui_settings_verdict "$OUT"', OUT=result.stdout)
        return ' '.join(verdict.stdout.split()[:2]), result.stdout

    @unittest.skipUnless(shutil.which('pwsh'), 'pwsh not installed')
    def test_each_settings_failure_names_its_step_and_keeps_its_cause(self):
        for fault, step, cause in (
                ('start-throws', 'window', 'gone: start'),
                ('window-throws', 'window', 'gone: window'),
                ('set-throws', 'set-text', 'gone: set'),
                ('entry-throws', 'list-not-readable', 'gone: entry'),
                ('set-edge-throws', 'set-text', 'gone: set-edge'),
                ('edge-throws', 'list-not-readable', 'gone: edge'),
                ('edge-missing', 'list-not-readable', None)):
            with self.subTest(fault):
                verdict, out = self.settings_run(fault)
                self.assertEqual(verdict, f'NOT_RUN step={step}:', out)
                # Before a window there is no tree to list.
                if fault != 'start-throws':
                    self.assertIn('settings-diag: candidates=', out)
                if cause:
                    self.assertRegex(out, rf'(?m)^settings-diag: error=.*{cause}')

    @unittest.skipUnless(shutil.which('pwsh'), 'pwsh not installed')
    def test_a_list_that_cannot_be_read_shows_what_the_page_has(self):
        _, out = self.settings_run('edge-missing')
        entries = [line for line in out.splitlines() if line.startswith('settings-diag: type=')]
        # The list entries first, so that the limit of 30 does not cut them off.
        self.assertIn('type=ControlType.ListItem name=Some App, 1.0 ', entries[0])
        self.assertIn('name=Apps heading ', out)
        self.assertNotIn('type=ControlType.Text name= ', out)

    @unittest.skipUnless(shutil.which('pwsh'), 'pwsh not installed')
    def test_a_settings_tree_that_settles_is_read_again(self):
        for fault, verdict in (('', 'PASS'), ('window-flaky', 'PASS'),
                               # Read cleanly after the errors, and not there.
                               ('entry-flaky', 'FAIL'), ('edge-flaky', 'FAIL')):
            with self.subTest(fault=fault):
                seen, out = self.settings_run(fault)
                self.assertEqual(seen.split()[0], verdict, out)

    # The Installed apps page as run 52806910813 listed it. The search box is an
    # Edit named only "Search", and the text typed into it shows inside it.
    INSTALLED_APPS_FAKES = r'''
Add-Type -TypeDefinition @"
namespace System.Windows.Automation {
    public class ControlType {
        public string ProgrammaticName;
        ControlType(string name) { ProgrammaticName = "ControlType." + name; }
        public static readonly ControlType Edit = new ControlType("Edit");
        public static readonly ControlType Text = new ControlType("Text");
        public static readonly ControlType ComboBox = new ControlType("ComboBox");
        public static readonly ControlType ListItem = new ControlType("ListItem");
    }
}
"@
function El([string]$type, [string]$name, [string]$id = "", $children = @()) {
    $e = [pscustomobject]@{ Current = [pscustomobject]@{ ControlType = [System.Windows.Automation.ControlType]::$type; Name = $name; AutomationId = $id }; Children = @($children) }
    $e | Add-Member ScriptMethod FindAll { foreach ($c in $this.Children) { $c; $c.FindAll($null, $null) } } -PassThru
}
$typed = El "Text" ""
$find = El "Edit" "Search box, Find a setting" "CommandSearchTextBox"
$other = El "Edit" "Search" "SomeOtherBox"
$apps = El "Edit" "Search" "SystemSettings_StorageSense_AppSizesListFilter_DisplayStringValue" @($typed)
$entry = @(if ($env:FAULT -eq "installed") { El "ListItem" "$product, TunaOS" })
$children = @($find; $other; if ($env:FAULT -ne "no-box") { $apps }; El "ComboBox" "Sort options"; $entry)
$tree = El "Text" "Settings" "" $children
function Start-Sleep { }
function Start-Process { }
function Find-Window { $tree }
function Set-Search($box, [string]$text) {
    Write-Output ("fake-set: id=" + $box.Current.AutomationId)
    $typed.Current.Name = $text
}
'''

    def installed_apps_run(self, fault):
        script = msix_shell('msix_gui_settings_ps').stdout
        script = re.sub(r'(?m)^(Add-Type|\$Automation =).*\n', '', script)
        script = script.replace('[System.Windows.Automation.Condition]::TrueCondition', '$null')
        head, start, flow = script.partition('Start-Process "ms-settings:appsfeatures"')
        self.assertTrue(start)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'settings.ps1'
            path.write_text(head + self.INSTALLED_APPS_FAKES + start + flow)
            result = subprocess.run(['pwsh', '-NoProfile', '-File', str(path)], text=True, capture_output=True,
                                    env=dict(os.environ, FAULT=fault), timeout=120)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    @unittest.skipUnless(shutil.which('pwsh'), 'pwsh not installed')
    def test_the_search_box_of_installed_apps_is_found_by_its_automation_id(self):
        out = self.installed_apps_run('installed')
        self.assertIn('fake-set: id=SystemSettings_StorageSense_AppSizesListFilter_DisplayStringValue\n', out)
        self.assertIn('settings-entry: present\n', out)
        # A box that is only named "Search" is not the one.
        out = self.installed_apps_run('no-box')
        self.assertNotIn('fake-set:', out)
        self.assertNotIn('settings-search: done', out)

    @unittest.skipUnless(shutil.which('pwsh'), 'pwsh not installed')
    def test_the_text_typed_into_the_search_box_is_not_an_entry(self):
        out = self.installed_apps_run('')
        self.assertIn('settings-entry: absent\n', out)
        self.assertNotIn('settings-list: readable', out)

    def test_the_settings_diagnostics_are_kept_and_bounded(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = ''.join(f'settings-diag: type=Edit name=n{i} id=i\r\n' for i in range(100))
            result = self.checks(
                qga_powershell='printf "msix-gui-closed\\napp-observed\\n"',
                msix_user_run='MSIX_USER_OUT=""; [ "$1" != settings ] || MSIX_USER_OUT="$DIAG"',
                env={'DIAG': out, 'WOOTC_MSIX_CHECKLIST': str(Path(tmp) / 'msix-checklist.txt')})
            self.assertEqual(result.returncode, 0, result.stderr)
            kept = (Path(tmp) / 'msix-checklist-reasons.txt').read_text()
            self.assertIn('settings-diag: type=Edit name=n0 id=i\n', kept)
            self.assertNotIn('name=n99 ', kept)
            self.assertNotIn('\r', kept)

    def test_the_start_menu_needs_a_new_packaged_process_with_a_window(self):
        process = 'app-process: pid=41 cmd="Wootc.Shell.exe"\napp-observed\n'
        self.assertEqual(self.verdict('start', process + 'app-window: pid=41 handle=66\nwindow-observed'), 'PASS')
        self.assertEqual(self.verdict('start', 'start-search: shows-app\napp-observed'), 'FAIL')
        self.assertEqual(self.verdict('start', 'app-observed'), 'NOT_RUN')
        for window in ('app-window: pid=41 handle=0', 'app-window: pid=4 handle=66'):
            self.assertEqual(self.verdict('start', process + window + '\nwindow-observed'), 'FAIL', window)
        for out in ('', process, 'app-process: pid=41 cmd=x'):
            self.assertEqual(self.verdict('start', out), 'NOT_RUN', out)

    def test_the_browser_link_needs_the_link_on_the_app_command_line(self):
        page = 'edge-page: shown\nedge-link: clicked\nedge-prompt: accepted\n'
        app = lambda cmd: f'app-process: pid=41 cmd="Wootc.Shell.exe" {cmd}\napp-observed'
        self.assertEqual(self.verdict('link', page + app(self.LINK)), 'PASS')
        self.assertEqual(self.verdict('link', page + app('')), 'FAIL')
        self.assertEqual(self.verdict('link', page + app(self.LINK.replace('yellowfin', 'bonito'))), 'FAIL')
        self.assertEqual(self.verdict('link', page + 'app-observed'), 'FAIL')
        unaccepted = page.replace('edge-prompt: accepted\n', '')
        self.assertEqual(self.verdict('link', unaccepted + 'app-observed'), 'NOT_RUN')
        self.assertEqual(self.verdict('link', unaccepted + app(self.LINK)), 'PASS')
        for out in ('', app(self.LINK), 'edge-page: shown\n' + app(self.LINK), page):
            self.assertEqual(self.verdict('link', out), 'NOT_RUN', out)

    def checks(self, env=None, **stubs):
        body = {'qga_powershell': 'printf "app-observed\\n"', 'msix_user_run': 'MSIX_USER_OUT=""; return 1',
                'demo_sendkeys': 'return 1', 'vm_screendump': ':', 'step': ':', 'sleep': ':',
                'product_fail': 'printf "PRODUCT: %s\\n" "$*"',
                'infra_fail': ':', 'info': ':', **stubs}
        return msix_shell('set -Eeuo pipefail; trap "echo ABORTED" ERR; '
                          + ''.join(f'{name}() {{ {code}; }}; ' for name, code in body.items())
                          + 'msix_gui_checks; echo DONE', **(env or {}))

    def test_a_guest_that_cannot_be_driven_is_not_run_and_never_passes(self):
        result = self.checks()
        self.assertEqual(result.returncode, 0, result.stderr)
        for item in (1, 2, 3):
            self.assertRegex(result.stdout, re.compile(rf'^NOT RUN: checklist item {item} gui:', re.MULTILINE))
        self.assertNotIn('PASS', result.stdout)
        self.assertNotIn('ABORTED', result.stdout)
        self.assertIn('DONE', result.stdout)

    def test_a_desktop_that_showed_nothing_is_not_a_product_failure(self):
        result = self.checks(qga_powershell='printf "msix-gui-closed\\napp-observed\\n"', demo_sendkeys=':')
        self.assertEqual(result.returncode, 0, result.stderr)
        for item in (1, 2, 3):
            self.assertRegex(result.stdout, re.compile(rf'^NOT RUN: checklist item {item} gui:', re.MULTILINE))
        self.assertNotIn('PASS', result.stdout)
        self.assertNotIn('PRODUCT:', result.stdout)
        self.assertIn('DONE', result.stdout)

    def test_a_search_that_showed_the_app_and_started_nothing_fails(self):
        result = self.checks(qga_powershell='printf "msix-gui-closed\\napp-observed\\n"', demo_sendkeys=':',
                             msix_user_run='MSIX_USER_OUT=""; [ "$1" != start ] || MSIX_USER_OUT="start-search: shows-app"')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertRegex(result.stdout, re.compile(r'^FAIL: checklist item 2 gui:', re.MULTILINE))
        self.assertIn('PRODUCT: MSIX checklist item 2', result.stdout)
        self.assertNotIn('ABORTED', result.stdout)

    def test_keys_that_were_not_sent_are_not_run(self):
        result = self.checks(qga_powershell='printf "msix-gui-closed\\napp-observed\\n"',
                             msix_user_run='MSIX_USER_OUT="start-search: shows-app"')
        self.assertRegex(result.stdout, re.compile(r'^NOT RUN: checklist item 2 gui:', re.MULTILINE))
        self.assertNotIn('ABORTED', result.stdout + result.stderr)
        self.assertNotIn('PRODUCT:', result.stdout)

    def test_the_wait_for_the_app_fits_in_the_guest_call(self):
        # The host ends a guest call at its limit (60 s by default), and then
        # nothing the guest would have printed arrives.
        stub = ('qga_powershell() { local wait=${1#*AddSeconds(}; wait=${wait%%)*}; '
                '[ "$wait" -lt "${WOOTC_QGA_CALL_TIMEOUT:-60}" ] || return 124; echo app-observed; }; ')
        result = msix_shell(stub + 'msix_gui_observe_app')
        self.assertEqual(result.stdout.strip(), 'app-observed', result.stderr)

    def test_the_typed_and_searched_name_is_the_brand_product_name(self):
        product = json.loads((ROOT.parent / 'brand/brand.json').read_text())['productName']
        result = msix_shell('printf "%s" "$MSIX_GUI_NAME"')
        self.assertEqual(result.stdout, product)
        keys = msix_shell('msix_gui_keys "Ab 9-c."')
        self.assertEqual(keys.stdout.split(), ['a', 'b', 'spc', '9', 'minus', 'c', 'dot'])
        self.assertNotEqual(msix_shell('msix_gui_keys "A&B"').returncode, 0)
        for script in ('settings', 'search'):
            out = msix_shell(f'MSIX_GUI_NAME="Kim\'s Disk"; msix_gui_{script}_ps').stdout
            self.assertIn("$product = 'Kim''s Disk'", out)

    def test_the_results_are_apart_from_items_1_to_3_in_the_summary(self):
        reporter = ROOT / 'tests/e2e/lib/result-runner.sh'
        with tempfile.TemporaryDirectory() as tmp:
            record = Path(tmp) / 'checklist'
            record.write_text('1=PASS\n1 gui=FAIL\n3=NOT_RUN\n3 gui=PASS\n')
            result = subprocess.run(['bash', '-c', f"source '{reporter}'; wootc_msix_checklist_summary"],
                                    env=dict(os.environ, WOOTC_MSIX_CHECKLIST=str(record)),
                                    text=True, capture_output=True)
            self.assertEqual(result.stdout, '; MSIX checklist: 1=PASS 1 gui=FAIL 3=NOT_RUN 3 gui=PASS')

    def test_the_pictures_are_in_the_small_results_artifact(self):
        upload = WORKFLOW.split('- name: Upload the MSIX checklist results', 1)[1].split('- name:', 1)[0]
        self.assertIn('/tmp/evidence/*/msix-gui-*.png', upload)
        self.assertIn('/tmp/evidence/*/msix-checklist-reasons.txt', upload)


class MsixReadinessWarningTests(unittest.TestCase):
    """An MSIX run that misses readiness says what the guest shows, in one
    annotation, and the original failure stands."""
    REPORTER = ROOT / 'tests/e2e/lib/result-runner.sh'

    def warn(self, qga):
        return subprocess.run(['bash', '-c', f"set -euo pipefail; source '{self.REPORTER}'; source '{MSIX_MODULE}'; "
                               f'qga_powershell() {{ {qga}; }}; msix_readiness_warning'],
                              text=True, capture_output=True)

    def annotation(self, result):
        self.assertEqual(result.returncode, 0, result.stderr)
        lines = [l for l in result.stdout.splitlines() if l.startswith('::')]
        self.assertEqual(len(lines), 1, result.stdout)
        self.assertTrue(lines[0].startswith('::warning::'))
        return lines[0]

    def test_the_guest_answer_becomes_one_escaped_warning(self):
        line = self.annotation(self.warn(
            "printf 'processes: shell=1 engine=0\\r\\nshell-env: WOOTC_E2E_DRIVE=1 WOOTC_PRELOAD=0\\r\\n"
            "unrecorded: refused=1 (Assets/100%%.png)\\r\\n'"))
        for part in ('shell=1 engine=0', 'shell-env: WOOTC_E2E_DRIVE=1 WOOTC_PRELOAD=0', 'refused=1 (Assets/100%25.png)'):
            self.assertIn(part, line)

    def test_a_failed_query_still_warns_and_returns_success(self):
        line = self.annotation(self.warn("printf 'guest agent unavailable\\n'; return 37"))
        self.assertIn('guest agent unavailable', line)
        self.assertIn('shell-env: unavailable', line)

    def test_the_runner_warns_before_it_reports_the_missed_readiness(self):
        runner = (ROOT / 'tests/e2e/run-e2e.sh').read_text()
        self.assertEqual(runner.count('msix_readiness_warning'), 1)
        missed = runner.index("if ! qga_read 'C:\\wootc\\e2e-ready.json'")
        warned = runner.index('msix_readiness_warning')
        self.assertLess(missed, warned)
        self.assertLess(warned, runner.index('fail "$GUI_PROCESS.exe did not render within'))


class MsixPackageRulesTests(unittest.TestCase):
    """The shell, the engine, the install test and the E2E query hold the same
    list of files that Windows owns, and the same package folder."""
    CS = (ROOT / 'shell/Wootc.Shell.Native/ProtectedPackage.cs').read_text()
    GO = (ROOT / 'app/native_package_store.go').read_text()
    OWNED = ['AppxManifest.xml', 'AppxBlockMap.xml', 'AppxSignature.p7x', '[Content_Types].xml',
             'AppxMetadata/CodeIntegrity.cat']

    def quoted(self, text, start, end):
        body = text[text.index(start) + len(start):]
        return re.findall(r"""["']([^"']+)["']""", body[:body.index(end)])

    def test_every_list_of_windows_owned_files_is_the_same(self):
        self.assertEqual(self.quoted(self.CS, 'string[] StoreOwnedFiles =', '};'), self.OWNED)
        self.assertEqual(self.quoted(self.GO, 'var storeOwnedFiles = []string{', '\n}'), self.OWNED)
        install = (ROOT / 'shell/packaging/msix/test-msix-install.ps1').read_text()
        self.assertEqual(self.quoted(install, '$owned=@(', ')'), self.OWNED)
        self.assertEqual(self.quoted(MSIX_MODULE.read_text(), '$owned = ', '\n'), self.OWNED)

    def test_the_shell_and_the_engine_name_the_same_package_folder(self):
        for cs, go in (('StorePackagesFolder = @', 'storePackagesFolder = '), ('StorePackagePrefix = ', 'storePackagePrefix  = '),
                       ('StorePackageSuffix = ', 'storePackageSuffix  = ')):
            shell_value = re.search(re.escape(cs) + r'"([^"]+)"', self.CS)[1]
            engine_value = re.search(re.escape(go) + r'["`]([^"`]+)["`]', self.GO)[1]
            self.assertEqual(shell_value, engine_value)
        family = re.search(r'StorePackageSuffix = "__([^"]+)"', self.CS)[1]
        self.assertTrue(FAMILY.endswith('_' + family))


class MsixWiringTests(unittest.TestCase):
    RUNNER = (ROOT / 'tests/e2e/run-e2e.sh').read_text()
    SHELL_SOURCE = (ROOT / 'shell/Wootc.Shell/MainWindow.xaml.cs').read_text()
    CALLER = ROOT.parent / '.github/workflows/windows-e2e-msix.yml'

    def test_msix_launch_probe_captures_environment_from_the_activated_shell(self):
        self.assertIn('shell-environment.request', self.SHELL_SOURCE)
        self.assertIn('Environment.GetEnvironmentVariable("WOOTC_E2E_DRIVE")', self.SHELL_SOURCE)
        self.assertIn('Environment.GetEnvironmentVariable("WOOTC_PRELOAD")', self.SHELL_SOURCE)
        self.assertIn('shell-environment.txt', self.SHELL_SOURCE)
        self.assertIn('shell-environment.request', self.RUNNER)
        self.assertRegex(self.SHELL_SOURCE, r'public MainWindow\(\)\s*\{\s*WriteE2EEnvironmentProbe\(\);')

    def test_the_reusable_workflow_takes_msix_package_and_defaults_it_off(self):
        self.assertIn('msix_package: { type: boolean, default: false }', WORKFLOW)
        self.assertIn('[ "${{ inputs.msix_package }}" = "true" ] && FLAGS+=(--msix-package)', WORKFLOW)
        self.assertIn("WOOTC_E2E_NATIVE_INSTALLER: ${{ inputs.msix_package && 'msix' || env.WOOTC_E2E_NATIVE_INSTALLER }}", WORKFLOW)

    def test_the_msix_is_packed_in_the_installer_job_from_the_same_bundle(self):
        start = WORKFLOW.index('\n  native-installer:\n')
        native = WORKFLOW[start:WORKFLOW.index('\n  e2e:\n')]
        self.assertIn('./shell/packaging/msix/build-msix.ps1', native)
        self.assertIn('-PackageDirectory out/native-shell', native)
        # Dev-signed as the spike does: no certificate, no unsigned package.
        self.assertNotIn('-Unsigned', native)
        self.assertNotIn('-CertificatePfx', native)
        # A run that has its installer artifact has its MSIX too.
        self.assertLess(native.index('name: ${{ env.NATIVE_MSIX_ARTIFACT }}'), native.index('name: ${{ env.NATIVE_INSTALLER_ARTIFACT }}'))

    def test_the_runner_requires_the_msix_items(self):
        self.assertIn('--msix-package)', self.RUNNER)
        self.assertIn('RESULT_REQUIRED="$RESULT_REQUIRED,msix-item-4,msix-item-5"', self.RUNNER)
        self.assertIn('msix-item-7', self.RUNNER)
        results = (ROOT / 'tests/e2e/lib/results.py').read_text()
        for name in ('msix-item-4', 'msix-item-5', 'msix-item-7'):
            self.assertIn(f"'{name}'", results)

    def test_the_entry_point_calls_the_reusable_workflow(self):
        text = self.CALLER.read_text()
        self.assertIn('workflow_dispatch:', text)
        # A merge that changes the run or its script starts it once (#927).
        triggers = text[text.index('\non:\n'):text.index('\npermissions:')]
        self.assertIn('\n  push:\n    branches: [main]\n    paths:\n'
                      '      - .github/workflows/windows-e2e-msix.yml\n'
                      '      - windows/tests/e2e/lib/msix.sh\n', triggers)
        self.assertEqual(re.findall(r'(?m)^  (\w+):', triggers), ['push', 'workflow_dispatch'])
        self.assertNotIn('schedule:', text)
        self.assertNotIn('pull_request', text)
        self.assertRegex(text, r'uses: \S*/\.github/workflows/windows-e2e-hosted\.yml')
        self.assertIn('msix_package: true', text)
        self.assertIn('gui_install: true', text)
        top = text[text.index('\npermissions:'):text.index('\njobs:')]
        self.assertIn('contents: read', top)
        self.assertNotIn('write', top)
        self.assertNotIn('secrets', text)

    def test_the_nightly_and_release_gate_are_unchanged(self):
        for name in ('windows-e2e-nightly.yml', 'windows-release.yml'):
            self.assertNotIn('msix_package', (ROOT.parent / '.github/workflows' / name).read_text(), name)


class MsixUpdateTests(unittest.TestCase):
    """--msix-update: checklist item 8, a higher version installed over the
    first one while the move is armed (windows/docs/msix.md)."""
    HASH = 'ab' * 32
    USER = ['msix-update-from: 0.0.1.0', 'msix-update-to: registered=1 version=0.0.2.0']
    ALL_USERS = 'all-users: EscapeHatch.EscapeHatch_0.0.2.0_x64__fjygz19jrdjsa'
    SYSTEM = [ALL_USERS,
              r'recovery-task: wootc-recovery actions=1 execute=C:\wootc\install\wootc.exe arguments=recover --startup',
              r'recovery-task: wootc-recovery-prompt actions=1 execute=C:\wootc\install\wootc.exe arguments=recover --prompt',
              f'engine-copy: actual={HASH} armed={HASH}',
              'bcd-one-shot: armed',
              'msix-update-observed']
    BEFORE = ['before-' + line for line in SYSTEM[1:3]]
    CLAIMS = ['first-version', 'startup-task-before', 'logon-task-before', 'one-package-at-0.0.2.0', 'one-package-machine-wide', 'startup-task', 'logon-task',
              'engine-copy-hash', 'one-shot', 'done-marker']
    STUBS = ('set -euo pipefail; step() { :; }; info() { :; }; '
             'product_pass() { printf "PRODUCT-PASS: %s\n" "$1"; }; product_fail() { printf "PRODUCT-FAIL: %s\n" "$*"; }; '
             'msix_user_run() { printf "USER-RUN\n"; MSIX_USER_OUT="$USER_OUT"; return "${USER_RC:-0}"; }; '
             # Each guest call is told apart by the marker its script prints.
             'qga_powershell() { case "$1" in '
             '*msix-app-closed*) printf "%s\r\n" "$CLOSED" ;; '
             '*msix-update-observed*) printf "%s\r\n" "$SYS_OUT" ;; '
             '*msix-restart-scheduled*) printf "%s\r\n" "$RESTART" ;; esac; }; ')

    def failures(self, lines):
        result = msix_shell('set -euo pipefail; msix_update_failures "$OUT"', OUT='\r\n'.join([*lines, '']))
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.split()

    def check(self, closed=None, user=None, system=None, before=None, **env):
        with tempfile.TemporaryDirectory() as tmp:
            for name in ('EscapeHatch-update.msix', 'EscapeHatch-update-dev.cer'):
                (Path(tmp) / name).write_bytes(name.encode())
            if closed is None:
                closed = '\r\n'.join([
                    'msix-digest: ' + hashlib.sha256(b'EscapeHatch-update.msix').hexdigest(),
                    'cer-digest: ' + hashlib.sha256(b'EscapeHatch-update-dev.cer').hexdigest(),
                    'trusted: ' + 'A1' * 20, 'msix-app-closed',
                    *(self.BEFORE if before is None else before)])
            return msix_shell(self.STUBS + 'msix_update_check', MSIX_DIR=tmp, CLOSED=closed,
                              USER_OUT='\n'.join(user or self.USER), SYS_OUT='\r\n'.join(system or self.SYSTEM), **env)

    def test_a_complete_update_proves_every_claim(self):
        self.assertEqual(self.failures(self.USER + self.BEFORE + self.SYSTEM), [])

    def test_nothing_observed_proves_nothing(self):
        self.assertEqual(self.failures([]), self.CLAIMS)

    def test_each_wrong_observation_fails_its_own_claim(self):
        good = '\n'.join(self.USER + self.BEFORE + self.SYSTEM)
        for old, new, claim in (
                ('update-from: 0.0.1.0', 'update-from: 0.0.2.0', 'first-version'),
                ('registered=1', 'registered=2', 'one-package-at-0.0.2.0'),
                ('version=0.0.2.0', 'version=0.0.1.0', 'one-package-at-0.0.2.0'),
                ('\nrecovery-task: wootc-recovery actions=1', '\nrecovery-task: wootc-recovery actions=2', 'startup-task'),
                ('\nrecovery-task: wootc-recovery-prompt actions=1', '\nrecovery-task: wootc-recovery-prompt actions=2', 'logon-task'),
                ('before-recovery-task: wootc-recovery actions=1', 'before-recovery-task: wootc-recovery actions=2', 'startup-task-before'),
                ('before-recovery-task: wootc-recovery-prompt actions=1', 'before-recovery-task-missing: wootc-recovery-prompt', 'logon-task-before'),
                ('armed=ab', 'armed=cd', 'engine-copy-hash'),
                (f'actual={self.HASH} armed={self.HASH}', 'actual= armed=', 'engine-copy-hash'),
                ('bcd-one-shot: armed', 'bcd-one-shot: absent', 'one-shot')):
            with self.subTest(new=new):
                self.assertIn(old, good)
                self.assertEqual(self.failures(good.replace(old, new).split('\n')), [claim])

    def test_the_machine_wide_registrations_are_exactly_the_update(self):
        old = self.ALL_USERS.replace('0.0.2.0', '0.0.1.0')
        for name, lines in (('none', []), ('only the old version', [old]),
                            ('old version left, listed first', [old, self.ALL_USERS]),
                            ('old version left, listed last', [self.ALL_USERS, old]),
                            ('two at the new version', [self.ALL_USERS, self.ALL_USERS]),
                            ('second architecture', [self.ALL_USERS, self.ALL_USERS.replace('_x64_', '_arm64_')]),
                            ('other publisher', [self.ALL_USERS.replace('fjygz19jrdjsa', 'aaaaaaaaaaaaa')])):
            with self.subTest(name):
                self.assertEqual(self.failures(self.USER + self.BEFORE + lines + self.SYSTEM[1:]), ['one-package-machine-wide'])
                result = self.check(system=lines + self.SYSTEM[1:])
                self.assertRegex(result.stdout, r'(?m)^FAIL: checklist item 8:.*one-package-machine-wide')
                self.assertNotIn('PRODUCT-PASS', result.stdout)

    def test_a_proven_update_passes_item_eight(self):
        result = self.check()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertRegex(result.stdout, r'(?m)^PASS: checklist item 8:')
        self.assertIn('PRODUCT-PASS: msix-item-8', result.stdout)
        self.assertNotIn('FAIL', result.stdout)

    def test_a_wrong_observation_fails_item_eight(self):
        for env in ({'system': self.SYSTEM[1:]}, {'system': self.SYSTEM[:1] + self.SYSTEM[2:]}, {'user': self.USER[:1]}, {'USER_RC': '1'}):
            with self.subTest(env=env):
                result = self.check(**env)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertRegex(result.stdout, r'(?m)^FAIL: checklist item 8:')
                self.assertIn('PRODUCT-FAIL:', result.stdout)
                self.assertNotIn('PRODUCT-PASS', result.stdout)

    def test_no_update_is_installed_over_a_running_app_or_a_partial_copy(self):
        for closed in ('', 'msix-app-closed'):
            with self.subTest(closed=closed):
                result = self.check(closed=closed)
                self.assertRegex(result.stdout, r'(?m)^FAIL: checklist item 8:')
                self.assertNotIn('USER-RUN', result.stdout)

    def test_item_eight_needs_the_tasks_read_before_the_update(self):
        result = self.check(before=[])
        self.assertRegex(result.stdout, r'(?m)^FAIL: checklist item 8:.*startup-task-before logon-task-before')
        self.assertNotIn('PRODUCT-PASS', result.stdout)
        script = msix_shell('msix_update_prepare_ps').stdout
        self.assertIn('before-recovery-task: ', script)
        self.assertIn('"wootc-recovery","wootc-recovery-prompt"', script)

    @unittest.skipUnless(shutil.which('pwsh'), 'pwsh not installed')
    def test_a_task_that_cannot_be_read_leaves_its_error_in_the_task_lines(self):
        script = msix_shell('msix_recovery_tasks_ps before-').stdout
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'tasks.ps1'
            path.write_text('$ErrorActionPreference = "Stop"\nfunction Get-ScheduledTask { throw "access`ndenied" }\n' + script)
            out = subprocess.run(['pwsh', '-NoProfile', '-File', str(path)], text=True, capture_output=True,
                                 timeout=120).stdout.splitlines()
        self.assertEqual(out, [f'before-recovery-task-error: {name} access denied'
                               for name in ('wootc-recovery', 'wootc-recovery-prompt')])

    def test_the_task_lines_of_before_and_after_are_kept(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.check(WOOTC_MSIX_CHECKLIST=str(Path(tmp) / 'msix-checklist.txt'))
            kept = (Path(tmp) / 'msix-checklist-reasons.txt').read_text().splitlines()
            for line in self.BEFORE + self.SYSTEM[1:3]:
                self.assertIn(line, kept)

    def test_the_restart_needs_its_acknowledgment(self):
        call = self.STUBS + 'infra_fail() { :; }; msix_update_restart'
        self.assertEqual(msix_shell(call, RESTART='msix-restart-scheduled').returncode, 0)
        self.assertNotEqual(msix_shell(call, RESTART='').returncode, 0)

    def test_item_eight_is_not_run_only_without_the_update(self):
        off = msix_shell('set -euo pipefail; msix_not_run_items').stdout
        self.assertIn('NOT RUN: manual checklist item 8:', off)
        on = msix_shell('set -euo pipefail; MSIX_UPDATE=true; msix_not_run_items').stdout
        self.assertNotIn('item 8', on)
        self.assertIn('NOT RUN: manual checklist item 6:', on)


class MsixUpdateWiringTests(unittest.TestCase):
    RUNNER = (ROOT / 'tests/e2e/run-e2e.sh').read_text()
    CALLER = (ROOT.parent / '.github/workflows/windows-e2e-msix.yml').read_text()

    def test_a_push_runs_the_disposable_vm_checks(self):
        # A push has no inputs, so each value is explicit (#927).
        for line in ("use_base_image: ${{ github.event_name == 'push' || inputs.use_base_image }}",
                     "uninstall_check: ${{ github.event_name == 'push' || inputs.uninstall_check }}",
                     "msix_update: ${{ github.event_name == 'push' || inputs.update_check }}",
                     'msix_usb_write: ${{ inputs.usb_write || false }}'):
            self.assertIn(line, self.CALLER)

    def test_the_input_is_off_by_default_everywhere(self):
        self.assertRegex(self.CALLER, r'update_check: \{[^\n]*type: boolean, default: false \}')
        self.assertIn('msix_update: { type: boolean, default: false }', WORKFLOW)
        self.assertIn('[ "${{ inputs.msix_update }}" = "true" ] && FLAGS+=(--msix-update)', WORKFLOW)
        self.assertRegex(self.RUNNER, r'(?m)^MSIX_UPDATE=false$')

    def test_the_second_package_is_packed_only_for_the_update(self):
        step = WORKFLOW[WORKFLOW.index('- name: Pack the higher-version MSIX'):]
        step = step[:step.index('\n      - name:', 1)]
        self.assertIn('if: ${{ inputs.msix_package && inputs.msix_update }}', step)
        self.assertIn('-PackageDirectory out/native-shell', step)
        version = re.search(r'-Version (\S+) -FileName EscapeHatch-update\.msix', step)[1]
        module = MSIX_MODULE.read_text()
        self.assertIn(f"MSIX_UPDATE_VERSION='{version}.0'", module)
        first = re.search(r'-Version (\S+) -FileName EscapeHatch\.msix', WORKFLOW)[1]
        self.assertIn(f"MSIX_FIRST_VERSION='{first}.0'", module)

    def test_the_run_requires_item_eight_only_with_the_update(self):
        block = self.RUNNER[self.RUNNER.index('    if [ "$MSIX_PACKAGE" = true ]; then\n        RESULT_REQUIRED='):]
        block = block[:block.index('\n    fi\n') + 8]
        for update in ('true', 'false'):
            result = subprocess.run(['bash', '-c', 'set -eu; ' + block + '\nprintf %s "$RESULT_REQUIRED"'], text=True, capture_output=True,
                                    env=dict(os.environ, MSIX_PACKAGE='true', MSIX_USB_WRITE='false', MSIX_UPDATE=update,
                                             RESULT_REQUIRED='gui-install'))
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual('msix-item-8' in result.stdout.split(','), update == 'true')
        self.assertIn("'msix-item-8'", (ROOT / 'tests/e2e/lib/results.py').read_text())

    def test_the_update_runs_while_armed_and_before_the_restart(self):
        armed = self.RUNNER.index('pass "BCD one-shot armed after GUI install')
        update = self.RUNNER.index('msix_update_check\n')
        restart = self.RUNNER.index('msix_update_restart')
        handover = self.RUNNER.index('gui_wait_handover 600')
        self.assertLess(armed, update)
        self.assertLess(update, restart)
        self.assertLess(restart, handover)


class MsixUsbWriteTests(unittest.TestCase):
    """Checklist item 6 on a virtual USB disk (#672, --msix-usb-write)."""
    BOOTED = 'usb-boot: vm-started\nusb-boot: installer-running pid=812\n'
    HELPER = (r'usb-helper: pid=77 rid=0x3000 elevated=1 sid=S-1-5-21-1-2-3-1001 device=\\.\PHYSICALDRIVE1|8587192320|WOOTCUSB1 '
              r'path=C:\Program Files\WindowsApps\EscapeHatch.EscapeHatch_0.0.1.0_x64__fjygz19jrdjsa\tunaos-media-helper.exe')
    SHA, OTHER = 'a' * 64, 'b' * 64
    GOOD = '\r\n'.join([
        'usb-disks-before: 0', 'usb-target: 1', 'disk-head-before: 0 ' + 'c' * 64, HELPER,
        f'usb-image: bytes=2218049536 sha256={SHA}', 'usb-watch-done', 'disk-head-after: 0 ' + 'c' * 64,
        f'usb-written: bytes=2218049536 sha256={SHA}', ''])

    def item(self, call, **env):
        return subprocess.run(['bash', '-c', f"source '{MODULE}'; source '{MSIX_MODULE}'; {call}"],
                              env=dict(os.environ, NATIVE_INSTALLER='msix', **env), text=True, capture_output=True)

    def failures(self, out):
        result = self.item('set -euo pipefail; msix_usb_failures "$OUT"', OUT=out)
        self.assertEqual(result.returncode, 0, result.stderr)
        return dict(entry.rsplit('=', 1) for entry in result.stdout.split())

    def test_whole_evidence_proves_every_claim(self):
        self.assertEqual(self.failures(self.GOOD), {})

    def test_silence_proves_nothing(self):
        self.assertEqual(self.failures(''), dict.fromkeys(('elevated-helper', 'only-virtual-disk', 'written-bytes'), 'not-observed'))
        # The watcher must have finished, or it can have missed a helper.
        self.assertEqual(self.failures(self.GOOD.replace('usb-watch-done', '')),
                         {'elevated-helper': 'not-observed', 'only-virtual-disk': 'not-observed'})

    def test_each_regression_names_its_claim(self):
        second = self.HELPER.replace('PHYSICALDRIVE1', 'PHYSICALDRIVE0').replace('pid=77', 'pid=78')
        for old, new, claim, status in (
                ('rid=0x3000 elevated=1', 'rid=0x2000 elevated=0', 'elevated-helper', 'refuted'),
                (r'C:\Program Files\WindowsApps', r'C:\Temp', 'elevated-helper', 'refuted'),
                ('PHYSICALDRIVE1', 'PHYSICALDRIVE0', 'only-virtual-disk', 'refuted'),
                ('PHYSICALDRIVE1', 'PHYSICALDRIVE10', 'only-virtual-disk', 'refuted'),
                (self.HELPER, self.HELPER + '\r\n' + second, 'only-virtual-disk', 'refuted'),
                ('usb-disks-before: 0', 'usb-disks-before: 1', 'only-virtual-disk', 'refuted'),
                ('disk-head-after: 0 c', 'disk-head-after: 0 d', 'only-virtual-disk', 'refuted'),
                ('disk-head-after: 0 ' + 'c' * 64, '', 'only-virtual-disk', 'not-observed'),
                (f'usb-written: bytes=2218049536 sha256={self.SHA}', f'usb-written: bytes=2218049536 sha256={self.OTHER}', 'written-bytes', 'refuted'),
                ('usb-image: bytes=2218049536', 'usb-image: bytes=0', 'written-bytes', 'not-observed'),
                (f'usb-image: bytes=2218049536 sha256={self.SHA}', '', 'written-bytes', 'not-observed')):
            with self.subTest(new=new, claim=claim):
                self.assertIn(old, self.GOOD)
                self.assertEqual(self.failures(self.GOOD.replace(old, new)), {claim: status})

    def verdict(self, evidence):
        return self.item('product_pass() { echo "PRODUCT-PASS: $*"; }; product_fail() { echo "PRODUCT-FAIL: $*"; }; '
                         'msix_usb_verdict "$OUT"', OUT=evidence).stdout

    def test_the_line_is_pass_or_fail_and_names_the_failing_claim(self):
        out = self.verdict(self.GOOD)
        self.assertRegex(out, r'(?m)^PASS: checklist item 6: .*virtual USB disk')
        self.assertIn('PRODUCT-PASS: msix-item-6 ', out)
        out = self.verdict(self.GOOD.replace('PHYSICALDRIVE1', 'PHYSICALDRIVE0'))
        self.assertRegex(out, r'(?m)^FAIL: checklist item 6: .*virtual USB disk.* only-virtual-disk=refuted')
        self.assertNotIn('written-bytes', out)
        self.assertIn('PRODUCT-FAIL: ', out)

    TOKEN = 'rid=0x3000 elevated=1 sid=S-1-5-21-1-2-3-1001'
    PATH = HELPER.split(' path=')[1]

    def helpers(self, *changes):
        """GOOD with one helper line for each list of replacements."""
        lines = []
        for pid, change in enumerate(changes, 77):
            line = self.HELPER.replace('pid=77', f'pid={pid}')
            for old, new in change:
                self.assertIn(old, line)
                line = line.replace(old, new)
            lines.append(line)
        return self.GOOD.replace(self.HELPER, '\r\n'.join(lines))

    def test_an_unreadable_helper_is_not_a_contradicted_one(self):
        unread, no_path = (self.TOKEN, 'error=token-5'), (self.PATH, '')
        medium, outside = ('rid=0x3000 elevated=1', 'rid=0x2000 elevated=0'), (r'C:\Program Files\WindowsApps', r'C:\Temp')
        no_sid, system = ('S-1-5-21-1-2-3-1001', 'unknown'), ('S-1-5-21-1-2-3-1001', 'S-1-5-18')
        for status, *lines in (
                ('not-observed', [unread]), ('not-observed', [no_path]), ('not-observed', [no_sid]),
                ('not-observed', [unread, no_path]), ('not-observed', [], [unread]), ('not-observed', [no_path], []),
                ('refuted', [medium]), ('refuted', [outside]), ('refuted', [system]),
                ('refuted', [('elevated=1', 'elevated=0')]), ('refuted', [('rid=0x3000', 'rid=0x4000')]),
                ('refuted', [unread, outside]), ('refuted', [medium, no_path]), ('refuted', [medium, no_sid]),
                ('refuted', [medium], [unread]), ('refuted', [unread], [medium]), ('refuted', [], [outside])):
            with self.subTest(lines=lines):
                self.assertEqual(self.failures(self.helpers(*lines)), {'elevated-helper': status})

    def test_a_failed_helper_claim_says_what_the_probe_read(self):
        evidence = self.helpers([(self.TOKEN, 'error=token-5')], [], [('rid=0x3000 elevated=1', 'rid=0x2000 elevated=0'), (self.PATH, '')],
                                [('S-1-5-21-1-2-3-1001', 'S-1-5-18')])
        out = self.verdict(evidence)
        for start in ('FAIL: checklist item 6:', '::error ', 'PRODUCT-FAIL: '):
            line = next(line for line in out.splitlines() if line.startswith(start))
            for part in ('elevated-helper=refuted', 'pid=77', 'error=token-5', self.PATH, 'pid=79 rid=0x2000 elevated=0', 'account=user', 'path=empty'):
                self.assertIn(part, line)
            # A good helper needs no reason, and two bad ones are sufficient.
            self.assertNotIn('pid=78', line)
            self.assertNotIn('pid=80', line)
        self.assertNotIn('S-1-5-', out)
        out = self.verdict(self.helpers([('S-1-5-21-1-2-3-1001', 'S-1-5-18')]))
        self.assertIn('account=other', out)
        self.assertNotIn('S-1-5-', out)
        self.assertIn('account=unknown', self.verdict(self.helpers([('S-1-5-21-1-2-3-1001', 'unknown')])))
        # The path is the guest's: the annotation has it escaped.
        self.assertRegex(self.verdict(self.helpers([(self.PATH, r'C:\100%\x.exe')])), r'(?m)^::error .*path=C:\\100%25\\x\.exe')

    def test_both_reasons_fit_on_the_line(self):
        bad = [(self.TOKEN, 'error=token-5'), (self.PATH, 'C:\\' + 'p' * 3000)]
        evidence = self.helpers(bad, bad).replace('PHYSICALDRIVE1', 'PHYSICALDRIVE0').replace(
            f'usb-written: bytes=2218049536 sha256={self.SHA}', f'usb-written: bytes=2218049536 sha256={self.OTHER}')
        runs = ''.join(f'usb-diff-bytes-run: {n}-{n} x; image={"0" * 64} disk={"f" * 64}\r\n' for n in range(16))
        out = self.verdict(evidence + 'usb-ui: result ' + 'x' * 500 + '\r\n' + self.BYTES + runs)
        self.assertLess(max(map(len, out.splitlines())), 1200)
        for start in ('FAIL: checklist item 6:', 'PRODUCT-FAIL: '):
            line = next(line for line in out.splitlines() if line.startswith(start))
            places = [line.index(part) for part in ('written-bytes=refuted', 'pid=77', 'pid=78', 'the app showed', 'differ=1/2116')]
            self.assertEqual(places, sorted(places))

    REFUTED = GOOD.replace(f'usb-written: bytes=2218049536 sha256={SHA}', f'usb-written: bytes=2218049536 sha256={OTHER}')

    def test_a_refuted_write_says_what_the_app_showed_and_where_the_bytes_differ(self):
        diagnosis = '\r\n'.join([
            'usb-ui: result The 100% title', 'usb-ui: detail The detail',
            'usb-diff: chunks=2116 differ=3 first=0 last=9437183',
            'usb-diff-range: 0-1048575 overlaps partition table area; content=data',
            'usb-diff-range: 4194304-5242879 overlaps partition 1 (EFI system); content=data',
            'usb-diff-range: 8388608-9437183 overlaps partition 2 (0x83); content=all-zero', ''])
        out = self.verdict(self.REFUTED + diagnosis)
        for start in ('FAIL: checklist item 6:', 'PRODUCT-FAIL: '):
            line = next(line for line in out.splitlines() if line.startswith(start))
            for part in ('written-bytes=refuted', 'The 100% title', 'differ=3/2116', '0-1048575 overlaps partition table area',
                         '4194304-5242879 overlaps partition 1 (EFI system)'):
                self.assertIn(part, line)
            self.assertNotIn('8388608', line)
        self.assertRegex(out, r'(?m)^::error .*The 100%25 title')
        # The app's text is the guest's: it must not fill the annotation.
        out = self.verdict(self.REFUTED + diagnosis.replace('title', 'x' * 5000))
        self.assertLess(max(map(len, out.splitlines())), 1200)
        self.assertIn('differ=3/2116', out)
        error = self.verdict(self.REFUTED + 'usb-ui: error the drive stopped\r\n')
        self.assertIn('the drive stopped', error)

    BYTES = '\r\n'.join([
        'usb-diff: chunks=2116 differ=1 first=0 last=1048575',
        'usb-diff-range: 0-1048575 overlaps partition table area; content=data',
        'usb-diff-bytes: compared=1048576 differ=8 runs=2',
        'usb-diff-bytes-run: 440-443 MBR disk signature; image=00000000 disk=a1b2c3d4',
        'usb-diff-bytes-run: 528-531 GPT header CRC; image=01020304 disk=05060708', ''])

    def test_a_refuted_write_names_the_changed_bytes_before_the_ranges(self):
        out = self.verdict(self.REFUTED + self.BYTES)
        for start in ('FAIL: checklist item 6:', 'PRODUCT-FAIL: '):
            line = next(line for line in out.splitlines() if line.startswith(start))
            places = [line.index(part) for part in (
                'differ=1/2116', 'differ=8 runs=2', '440-443 MBR disk signature; image=00000000 disk=a1b2c3d4',
                '528-531 GPT header CRC; image=01020304 disk=05060708', '0-1048575 overlaps')]
            self.assertEqual(places, sorted(places))
        # Long runs do not lift the hard limit of the line.
        runs = ''.join(f'usb-diff-bytes-run: {n}-{n} x; image={"0" * 64} disk={"f" * 64}\r\n' for n in range(16))
        out = self.verdict(self.REFUTED + 'usb-ui: result ' + 'x' * 500 + '\r\n' + self.BYTES + runs)
        self.assertLess(max(map(len, out.splitlines())), 1200)
        out = self.verdict(self.REFUTED + self.BYTES.split('usb-diff-bytes')[0] + 'usb-diff-bytes: unavailable (no head)\r\n')
        self.assertIn('bytes: unavailable (no head); 0-1048575 overlaps', out)

    def test_the_diagnosis_changes_no_verdict(self):
        good_diff = 'usb-ui: result Done\r\nusb-diff: chunks=2116 differ=0 first=none last=none\r\n'
        bad_diff = 'usb-ui: error x\r\nusb-diff: chunks=2116 differ=9 first=0 last=9437183\r\nusb-diff: unavailable (x)\r\n'
        again = f'usb-written-again: bytes=2218049536 sha256={self.SHA}\r\n'
        self.assertEqual(self.failures(self.REFUTED), {'written-bytes': 'refuted'})
        self.assertEqual(self.failures(self.REFUTED + good_diff + again), {'written-bytes': 'refuted'})
        self.assertEqual(self.failures(self.GOOD + bad_diff + again.replace(self.SHA, self.OTHER)), {})
        self.assertIn('PRODUCT-PASS: ', self.verdict(self.GOOD + bad_diff))
        self.assertEqual(self.failures(self.REFUTED + self.BYTES), {'written-bytes': 'refuted'})
        self.assertEqual(self.failures(self.GOOD + self.BYTES), {})
        self.assertRegex(self.verdict(self.REFUTED), r'(?m)^FAIL: checklist item 6: .*written-bytes=refuted')

    RELOCATED = f'usb-gpt-relocated: bytes=2218049536 sha256={SHA}\r\n'

    def test_only_a_relocated_gpt_explains_another_hash(self):
        self.assertEqual(self.failures(self.REFUTED + self.BYTES + self.RELOCATED), {})
        no = 'usb-gpt-relocated: no (some reason)\r\n'
        for lines in (self.RELOCATED.replace(self.SHA, self.OTHER), self.RELOCATED.replace('2218049536', '2218049024'),
                      self.RELOCATED * 2, self.RELOCATED + self.RELOCATED.replace(self.SHA, self.OTHER), no, self.RELOCATED + no,
                      self.RELOCATED.replace('\r\n', ' x\r\n'), 'x ' + self.RELOCATED, self.RELOCATED.replace(self.SHA, self.SHA[1:]),
                      'usb-gpt-relocated: \r\n', self.BYTES):
            with self.subTest(lines=lines):
                self.assertEqual(self.failures(self.REFUTED + lines), {'written-bytes': 'refuted'})
        # The raw hash of the disk and the hash of the image are still necessary.
        for name in ('usb-image', 'usb-written'):
            evidence = re.sub(rf'(?m)^{name}: .*$', '', self.REFUTED)
            self.assertEqual(self.failures(evidence + self.RELOCATED), {'written-bytes': 'not-observed'})

    def test_a_pass_names_the_relocation_only_when_it_rests_on_it(self):
        out = self.verdict(self.REFUTED + self.BYTES + self.RELOCATED)
        line = re.search(r'(?m)^PASS: checklist item 6: .*$', out)[0]
        for part in ('GPT header', 'CRC', 'backup LBA', 'last usable LBA'):
            self.assertIn(part, line)
        self.assertNotIn('identical', line)
        self.assertIn('PRODUCT-PASS: msix-item-6 ', out)
        self.assertNotIn('FAIL', out)
        for evidence in (self.GOOD, self.GOOD + self.RELOCATED):
            self.assertNotIn('GPT', self.verdict(evidence))

    def test_a_refuted_write_says_early_why_it_is_no_relocation(self):
        out = self.verdict(self.REFUTED + 'usb-ui: result ' + 'x' * 500 + '\r\n' + self.BYTES + 'usb-gpt-relocated: no (the reason)\r\n')
        for start in ('FAIL: checklist item 6:', 'PRODUCT-FAIL: '):
            line = next(line for line in out.splitlines() if line.startswith(start))
            self.assertLess(line.index('no (the reason)'), line.index('differ=8 runs=2'))
        out = self.verdict(self.REFUTED + self.BYTES + 'usb-gpt-relocated: no (' + 'y' * 5000 + ')\r\n')
        self.assertLess(max(map(len, out.splitlines())), 1200)
        self.assertIn('differ=8 runs=2', out)

    def full_write(self, tmp, user_out, user_rc=0, diff='echo "usb-diff: chunks=2116 differ=1 first=0 last=1048575"', chunks_rc=0, head_rc=0, head_cp=0,
                   boot=BOOTED):
        """msix_usb_check with a guest that wrote the disk; returns (result, evidence, container calls)."""
        log = '\n'.join(['usb-watching', self.HELPER, f'usb-image: bytes=2218049536 sha256={self.SHA}', 'usb-watch-done'])
        result = self.item(
            'set -Eeuo pipefail; step() { :; }; info() { :; }; infra_fail() { echo "INFRA: $*"; }; '
            'product_fail() { echo "PRODUCT-FAIL: $*"; }; product_pass() { echo "PRODUCT-PASS: $*"; }; migration_put() { :; }; '
            'msix_user_run() { MSIX_USER_OUT="$USER_OUT"; return "$USER_RC"; }; '
            'qga_powershell() { case "$1" in '
            '*disk-head-*) printf "disk-head-%s: 0 %s\\r\\n" "$(grep -q "when = .before" <<< "$1" && echo before || echo after)" "$HEAD_SHA" ;; '
            '*usb-disks*) if grep -q attach "$ARTIFACT_DIR/docker" 2>/dev/null; then printf "usb-disks: 1\\nusb-disk: 1 size=8\\n"; else echo "usb-disks: 0"; fi ;; esac; }; '
            'qga_read() { case "$1" in *chunks.txt) echo digest; return "$CHUNKS_RC" ;; *head.txt) echo aGVhZA==; return "$HEAD_RC" ;; *) printf "%s\\n" "$LOG" ;; esac; }; '
            'docker_stub() { echo "$*" >> "$ARTIFACT_DIR/docker"; case "$*" in "exec "*usb-image-diff.py*) ' + diff + ' ;; '
            '"cp "*usb-image-head.txt*) return "$HEAD_CP" ;; '
            '*sha256sum*) echo "$DISK_SHA  -" ;; "exec "*" python3 /tmp/usb-boot-check.py "*) printf "%s" "$BOOT" ;; esac; }; '
            'DOCKER=docker_stub; CONTAINER_NAME=vm; msix_usb_check; echo UNINSTALL',
            MSIX_USB_WRITE='true', ARTIFACT_DIR=tmp, SCRIPT_DIR=str(ROOT / 'tests/e2e'), USER_OUT=user_out, USER_RC=str(user_rc),
            CHUNKS_RC=str(chunks_rc), HEAD_RC=str(head_rc), HEAD_CP=str(head_cp), LOG=log, HEAD_SHA='c' * 64, DISK_SHA=self.OTHER, BOOT=boot)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result, (Path(tmp) / 'msix-usb-evidence.txt').read_text(), (Path(tmp) / 'docker').read_text()

    def test_the_evidence_has_the_app_result_and_the_comparison(self):
        with tempfile.TemporaryDirectory() as tmp:
            result, evidence, calls = self.full_write(tmp, 'usb-ui: offers X\r\nusb-ui: result T\r\nusb-ui: detail D\r\n')
        lines = evidence.splitlines()
        for line in ('usb-ui: result T', 'usb-ui: detail D', 'usb-diff: chunks=2116 differ=1 first=0 last=1048575',
                     f'usb-written-again: bytes=2218049536 sha256={self.OTHER}'):
            self.assertIn(line, lines)
        self.assertNotIn('usb-ui: error', evidence)
        self.assertIn('differ=1/2116', result.stdout)
        # On the disk as the run left it: before the detach and the removal.
        self.assertLess(calls.index('python3 /tmp/usb-image-diff.py'), calls.index('qmp-usb-disk.py detach'))

    def test_the_relocation_line_reaches_the_verdict(self):
        diff = f'echo "usb-diff: chunks=2116 differ=1 first=0 last=1048575"; echo "{self.RELOCATED.strip()}"'
        with tempfile.TemporaryDirectory() as tmp:
            result, evidence, _ = self.full_write(tmp, '', diff=diff)
        self.assertIn(self.RELOCATED.strip(), evidence.splitlines())
        # The raw hash stays in the evidence.
        self.assertIn(f'usb-written: bytes=2218049536 sha256={self.OTHER}', evidence.splitlines())
        self.assertRegex(result.stdout, r'(?m)^PASS: checklist item 6: .*GPT header')

    def test_a_drive_script_that_threw_leaves_one_short_error_line(self):
        thrown = ('usb-ui: pressed WriterErase\r\nWriterResultTitle was not ready in 2400 s; the \r\napp shows nothing\r\n'
                  'At C:\\ProgramData\\wootc-e2e-msix\\usbwrite.ps1:44 char:5\r\n+     throw ($Id)\r\n')
        with tempfile.TemporaryDirectory() as tmp:
            _, evidence, _ = self.full_write(tmp, thrown, user_rc=1)
        errors = [line for line in evidence.splitlines() if line.startswith('usb-ui: error ')]
        self.assertEqual(len(errors), 1)
        self.assertIn('WriterResultTitle was not ready in 2400 s; the app shows nothing', errors[0])
        self.assertNotIn('char:5', errors[0])
        self.assertNotIn('pressed', errors[0])

    def test_text_in_another_code_page_hides_no_evidence(self):
        # grep prints no lines of a file that it takes for binary.
        text = os.fsdecode(b'usb-ui: result Can\x92t write\r\nusb-ui: detail \xff\x01\r\n')
        with tempfile.TemporaryDirectory() as tmp:
            result, evidence, _ = self.full_write(tmp, text)
        self.assertRegex(evidence, r'(?m)^usb-ui: result Can.t write$')
        self.assertRegex(result.stdout, r'(?m)^FAIL: checklist item 6: .*not proven: written-bytes=refuted')

    def test_a_failed_comparison_keeps_the_verdict_and_the_detach(self):
        for case in ({'diff': 'return 1'}, {'diff': 'echo Traceback; return 1'}, {'chunks_rc': 1}):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as tmp:
                result, evidence, calls = self.full_write(tmp, '', **case)
                self.assertRegex(evidence, r'(?m)^usb-diff: unavailable \(.+\)$')
                self.assertNotIn('Traceback', evidence)
                self.assertRegex(result.stdout, r'(?m)^FAIL: checklist item 6: .*not proven: written-bytes=refuted')
                self.assertIn('qmp-usb-disk.py detach', calls)
                self.assertIn('UNINSTALL', result.stdout)

    def test_the_comparison_gets_the_head_of_the_image(self):
        with tempfile.TemporaryDirectory() as tmp:
            _, _, calls = self.full_write(tmp, '')
        copy = 'usb-image-head.txt vm:/tmp/usb-image-head.txt'
        run = re.search(r'usb-image-diff\.py \S+ 2218049536 /tmp/usb-image-chunks\.txt /tmp/usb-image-head\.txt', calls)
        self.assertIn(copy, calls)
        self.assertLess(calls.index(copy), run.start())

    def test_a_missing_head_keeps_the_chunk_comparison_and_the_detach(self):
        for case in ({'head_rc': 1}, {'head_cp': 1}):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as tmp:
                result, evidence, calls = self.full_write(tmp, '', **case)
                self.assertIn('usb-diff: chunks=2116 differ=1 first=0 last=1048575', evidence.splitlines())
                self.assertRegex(result.stdout, r'(?m)^FAIL: checklist item 6: .*not proven: written-bytes=refuted')
                self.assertIn('qmp-usb-disk.py detach', calls)
                self.assertIn('UNINSTALL', result.stdout)
                # A part of a head must not reach the container.
                self.assertEqual('usb-image-head.txt vm:' in calls, 'head_cp' in case)

    @unittest.skipUnless(shutil.which('pwsh'), 'pwsh not installed')
    def test_the_watch_saves_the_head_of_the_image(self):
        import base64
        stubs = ('Add-Type -TypeDefinition "public static class WootcIntegrity { public static string Probe(int p) { return \\"rid=0\\"; } }"\n'
                 'function Get-CimInstance { Set-Content -LiteralPath (Join-Path $PSScriptRoot "usb-watch.stop") -Value stop\n'
                 '[pscustomobject]@{ ProcessId = 7; ExecutablePath = "helper"; CommandLine = "helper write --iso ""$PSScriptRoot/image"" --device D" } }\n'
                 ).replace('\\"', '`"')
        mib = 1024 * 1024
        for size, blocked in ((2 * mib + 5, None), (mib, None), (700, None),
                              (700, 'usb-image-head.txt'), (700, 'usb-image-chunks.txt')):
            with self.subTest(size=size, blocked=blocked), tempfile.TemporaryDirectory() as tmp:
                folder = Path(tmp)
                image = (bytes(range(251)) * (size // 251 + 1))[:size]
                (folder / 'image').write_bytes(image)
                (folder / 'watch.ps1').write_text(stubs + (ROOT / 'tests/e2e/msix-usb-watch.ps1').read_text())
                if blocked:
                    (folder / blocked).mkdir()
                subprocess.run(['pwsh', '-NoProfile', '-File', str(folder / 'watch.ps1')], check=True, capture_output=True, timeout=120)
                log = (folder / 'usb-watch.log').read_text().splitlines()
                self.assertIn(f'usb-image: bytes={size} sha256={hashlib.sha256(image).hexdigest()}', log)
                self.assertEqual(log[-1], 'usb-watch-done')
                self.assertEqual(sum('-failed: ' in line for line in log), int(blocked is not None))
                if blocked != 'usb-image-head.txt':
                    self.assertEqual(base64.b64decode((folder / 'usb-image-head.txt').read_text(), validate=True), image[:mib])
                if blocked != 'usb-image-chunks.txt':
                    self.assertEqual((folder / 'usb-image-chunks.txt').read_text().split(),
                                     [hashlib.sha256(image[at:at + mib]).hexdigest() for at in range(0, size, mib)])

    def watch(self, probes, passes):
        """The log of the watch: probe N gives PROBES[N] (then the last one), pass N lists the (pid, path) pairs PASSES[N]; the last pass stops it."""
        quote = lambda text: "'" + text + "'"  # noqa: E731
        lists = ''.join('[void]$script:passes.Add(@(' + ', '.join(f'[pscustomobject]@{{ ProcessId = {pid}; ExecutablePath = {quote(path)}; '
                                          'CommandLine = "helper write --iso ""$PSScriptRoot/image"" --device D" }' for pid, path in listed) + '))\n'
                        for listed in passes)
        stubs = ("Add-Type -TypeDefinition 'public static class WootcIntegrity { public static string[] Reads; static int n; "
                 "public static string Probe(int p) { string r = Reads[System.Math.Min(n, Reads.Length - 1)]; n++; return r; } }'\n"
                 f"[WootcIntegrity]::Reads = [string[]]@({', '.join(map(quote, probes))})\n"
                 f'$script:pass = 0; $script:passes = New-Object Collections.ArrayList\n{lists}'
                 'function Get-CimInstance { $listed = $script:passes[$script:pass]; $script:pass++\n'
                 'if ($script:pass -eq $script:passes.Count) { Set-Content -LiteralPath (Join-Path $PSScriptRoot "usb-watch.stop") -Value stop }\n'
                 '$listed }\n')
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / 'image').write_bytes(b'image')
            (folder / 'watch.ps1').write_text(stubs + (ROOT / 'tests/e2e/msix-usb-watch.ps1').read_text())
            subprocess.run(['pwsh', '-NoProfile', '-File', str(folder / 'watch.ps1')], check=True, capture_output=True, timeout=120)
            log = (folder / 'usb-watch.log').read_text().splitlines()
        self.assertEqual(log[-1], 'usb-watch-done')
        self.assertTrue(log[-2].startswith('usb-image: '), log)
        return [line for line in log if line.startswith('usb-helper: ')]

    @unittest.skipUnless(shutil.which('pwsh'), 'pwsh not installed')
    def test_the_watch_reads_an_incomplete_helper_again(self):
        good, medium = self.TOKEN, 'rid=0x2000 elevated=0 sid=S-1-5-21-1'
        line = 'usb-helper: pid={} {} device=D path={}'.format
        here = [(7, 'P')]
        for name, probes, passes, expected in (
                ('token', ['error=token-5', 'rid=0x3000 elevated=1 sid=unknown', good, medium], [here] * 5, [line(7, good, 'P')]),
                ('path', [good], [[(7, '')], here, here], [line(7, good, 'P')]),
                ('a complete read is final', [medium, good], [here] * 3, [line(7, medium, 'P')]),
                ('gone', ['error=open-87', good], [here, [], here], [line(7, 'error=open-87', 'P')]),
                ('another helper', ['error=token-5', 'error=token-6', good], [here, [(7, 'P'), (8, 'Q')], [(7, 'P'), (8, 'Q')]],
                 [line(8, good, 'Q'), line(7, good, 'P')])):
            with self.subTest(name):
                self.assertEqual(self.watch(probes, passes), expected)

    @unittest.skipUnless(shutil.which('pwsh'), 'pwsh not installed')
    def test_a_stop_during_an_incomplete_read_keeps_its_line(self):
        self.assertEqual(self.watch(['error=token-5'], [[(7, '')]]), ['usb-helper: pid=7 error=token-5 device=D path='])

    def test_the_manual_line_goes_only_when_the_run_has_its_own(self):
        manual = 'NOT RUN: manual checklist item 6:'
        self.assertIn(manual, self.item('msix_not_run_items').stdout)
        self.assertIn(manual, self.item('msix_not_run_items', MSIX_USB_WRITE='false').stdout)
        on = self.item('msix_not_run_items', MSIX_USB_WRITE='true').stdout
        self.assertNotIn(manual, on)
        self.assertIn('NOT RUN: manual checklist item 8:', on)

    def boot_verdict(self, out):
        return self.item('product_pass() { echo "PRODUCT-PASS: $*"; }; product_fail() { echo "PRODUCT-FAIL: $*"; }; '
                         'infra_fail() { echo "INFRA: $*"; }; msix_usb_boot_verdict "$OUT"', OUT=out).stdout

    def test_the_boot_line_passes_only_when_the_installer_runs(self):
        out = self.boot_verdict(self.BOOTED)
        self.assertRegex(out, r'(?m)^PASS: checklist item 6 boot: .*virtual USB disk.*no physical stick')
        self.assertIn('PRODUCT-PASS: msix-item-6-boot ', out)

    def test_the_boot_line_fails_when_the_installer_did_not_start(self):
        out = self.boot_verdict('usb-boot: vm-started\nusb-boot: installer-absent\n')
        self.assertRegex(out, r'(?m)^FAIL: checklist item 6 boot: .*virtual USB disk.*installer-start=refuted')
        self.assertIn('PRODUCT-FAIL: ', out)
        self.assertNotRegex(out, r'(?m)^PASS|PRODUCT-PASS')

    def test_no_boot_evidence_is_never_a_pass(self):
        for out, blame in (('', 'INFRA: '), ('usb-boot: vm-failed qemu exited 1\n', 'INFRA: '),
                           # The script was cut off, or the second VM broke: the runner's fault.
                           ('usb-boot: vm-started\n', 'INFRA: '),
                           ('usb-boot: vm-started\nusb-boot: vm-failed qemu exited -9 without a report\n', 'INFRA: '),
                           ('usb-boot: vm-started\nusb-boot: no-evidence no report in 720 s\n', 'PRODUCT-FAIL: '),
                           # A report without the VM's own start line is not evidence.
                           ('usb-boot: installer-running pid=812\n', 'INFRA: ')):
            with self.subTest(out=out):
                got = self.boot_verdict(out)
                self.assertRegex(got, r'(?m)^FAIL: checklist item 6 boot: .*installer-start=not-observed')
                self.assertIn(blame, got)
                self.assertNotRegex(got, r'(?m)^PASS|PRODUCT-PASS')

    def test_the_written_disk_boots_after_the_detach_and_before_its_removal(self):
        with tempfile.TemporaryDirectory() as tmp:
            result, _, calls = self.full_write(tmp, '')
        self.assertLess(calls.index('qmp-usb-disk.py detach'), calls.index('python3 /tmp/usb-boot-check.py /storage/msix-usb.img'))
        self.assertLess(calls.index('python3 /tmp/usb-boot-check.py'), calls.index('exec vm rm -f /storage/msix-usb.img'))
        self.assertIn('wootc-usb-boot-evidence', calls)
        # One line for the write claims, one for the boot claim.
        self.assertRegex(result.stdout, r'(?m)^FAIL: checklist item 6: .*written-bytes=refuted')
        self.assertRegex(result.stdout, r'(?m)^PASS: checklist item 6 boot: ')

    def test_a_disk_without_an_image_or_still_attached_is_not_booted(self):
        for detach in (0, 1):
            with self.subTest(detach=detach), tempfile.TemporaryDirectory() as tmp:
                result = self.usb_check(tmp, detach)
                self.assertNotIn('usb-boot-check.py /storage', (Path(tmp) / 'docker').read_text())
                self.assertRegex(result.stdout, r'(?m)^FAIL: checklist item 6 boot: .*installer-start=not-observed')

    def boot_vm(self, tmp, body, budget=20):
        """usb-boot-check.py with a fake QEMU whose serial file it writes."""
        tmp = Path(tmp)
        qemu = tmp / 'qemu'
        qemu.write_text('#!/usr/bin/env python3\nimport base64, os, re, sys, time\n'
                        f'open({str(tmp / "pid")!r}, "w").write(str(os.getpid()))\n'
                        f'open({str(tmp / "args")!r}, "w").write("\\n".join(sys.argv[1:]))\n'
                        'serial = next(a for a in sys.argv if a.startswith("file:"))[5:]\n'
                        'creds = dict(a.split("io.systemd.credential.binary:", 1)[1].split("=", 1) for a in sys.argv if "io.systemd.credential" in a)\n'
                        'probe = base64.b64decode(creds["wootc.probe"]).decode()\n'
                        'nonce = re.search(r"wootc-usb-boot: (\\w+)", probe).group(1)\n' + body)
        qemu.chmod(0o755)
        for name in ('code', 'vars', 'disk.img'):
            (tmp / name).write_bytes(b'x')
        env = dict(os.environ, WOOTC_USB_BOOT_QEMU=str(qemu), WOOTC_USB_BOOT_CODE=str(tmp / 'code'),
                   WOOTC_USB_BOOT_VARS=str(tmp / 'vars'), TMPDIR=str(tmp))
        result = subprocess.run(['python3', str(ROOT / 'tests/e2e/usb-boot-check.py'), str(tmp / 'disk.img'),
                                 str(tmp / 'evidence'), str(budget)], env=env, text=True, capture_output=True, timeout=120)
        self.assertEqual(result.returncode, 0, result.stderr)
        # The second VM and its work files are gone; the disk is as it was.
        with self.assertRaises(ProcessLookupError):
            os.kill(int((tmp / 'pid').read_text()), 0)
        self.assertEqual(list(tmp.glob('wootc-usb-boot-work-*')), [])
        self.assertEqual((tmp / 'disk.img').read_bytes(), b'x')
        return result.stdout, (tmp / 'args').read_text(), tmp / 'evidence'

    SAY = 'def say(line):\n    with open(serial, "a") as f: f.write(line + "\\r\\n")\n'

    def test_the_second_vm_has_only_the_usb_disk_on_a_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            out, args, evidence = self.boot_vm(tmp, self.SAY + 'say("wootc-usb-boot: " + nonce + " installer-running pid=812")\ntime.sleep(300)\n')
            self.assertIn('wootc-usb-boot', (evidence / 'serial.log').read_text())
        self.assertEqual(out.splitlines(), ['usb-boot: vm-started', 'usb-boot: installer-running pid=812'])
        drives = [line for line in args.splitlines() if 'disk.img' in line]
        self.assertEqual(len(drives), 1)
        self.assertIn('snapshot=on', drives[0])
        self.assertIn('usb-storage,drive=stick,removable=on,bootindex=1', args)
        self.assertIn('-nic\nnone', args)

    def test_only_this_runs_report_counts(self):
        for body, want in (
                ('say("wootc-usb-boot: " + nonce + " installer-absent")\ntime.sleep(300)\n', 'usb-boot: installer-absent'),
                # Firmware, a boot menu or another run: no evidence.
                ('say("BdsDxe: starting Boot0001 UEFI QEMU USB HARDDRIVE")\nsay("wootc-usb-boot: other installer-running pid=1")\n'
                 'time.sleep(300)\n', 'usb-boot: no-evidence'),
                ('say("wootc-usb-boot: " + nonce + " probe-started")\ntime.sleep(300)\n', 'usb-boot: no-evidence')):
            with self.subTest(want=want), tempfile.TemporaryDirectory() as tmp:
                out, _, _ = self.boot_vm(tmp, self.SAY + body, budget=3)
                self.assertTrue(out.splitlines()[-1].startswith(want), out)
                self.assertNotIn('installer-running', out)

    def test_a_second_vm_that_breaks_is_not_blamed_on_the_disk(self):
        for body, want in (
                ('time.sleep(5)\nos.kill(os.getpid(), 9)\n', 'usb-boot: vm-failed qemu exited -9'),
                ('time.sleep(5)\nsys.exit(1)\n', 'usb-boot: vm-failed qemu exited 1'),
                # QEMU exits 0 when another process ends it with SIGTERM.
                ('print("qemu: terminating on signal 15 from pid 1", file=sys.stderr, flush=True)\ntime.sleep(5)\n',
                 'usb-boot: vm-failed qemu exited 0'),
                # The guest rebooted or powered off (-no-reboot).
                ('time.sleep(5)\n', 'usb-boot: no-evidence qemu exited 0')):
            with self.subTest(want=want), tempfile.TemporaryDirectory() as tmp:
                out, _, _ = self.boot_vm(tmp, body)
                self.assertEqual(out.splitlines()[0], 'usb-boot: vm-started')
                self.assertTrue(out.splitlines()[-1].startswith(want), out)

    def probe(self, tmp, pgrep):
        """The guest probe with a fake clock; returns (serial lines, seconds)."""
        spec = importlib.util.spec_from_file_location('usb_boot_check', ROOT / 'tests/e2e/usb-boot-check.py')
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        uptime, serial = Path(tmp) / 'uptime', Path(tmp) / 'serial'
        uptime.write_text('100.00 50.00\n')
        script = module.PROBE.replace('/proc/uptime', str(uptime)).replace('> /dev/ttyS0', f'>> {serial}')
        # A sleep moves the clock only. A loop without an end stops at 2000 s.
        stubs = (f'sleep() {{ read -r t _ < {uptime}; t=$((${{t%.*}} + $1)); echo "$t.00 0" > {uptime}; '
                 '[ "$t" -lt 2100 ] || exit 3; }\n' f'pgrep() {{ {pgrep}; }}\n')
        subprocess.run(['sh', '-c', stubs + script], timeout=60)
        return serial.read_text(), int(float(uptime.read_text().split()[0])) - 100

    def test_the_probe_gives_up_in_time_also_when_the_installer_keeps_crashing(self):
        # Never there, or there and gone before the second look.
        for pgrep in ('return 1', 'echo 999999999'):
            with self.subTest(pgrep=pgrep), tempfile.TemporaryDirectory() as tmp:
                out, seconds = self.probe(tmp, pgrep)
                self.assertIn('installer-absent', out)
                self.assertNotIn('installer-running', out)
                self.assertGreaterEqual(seconds, 480)
                self.assertLessEqual(seconds, 510)

    def test_a_qemu_that_does_not_start_is_reported(self):
        with tempfile.TemporaryDirectory() as tmp:
            out, _, evidence = self.boot_vm(tmp, 'sys.exit("no kvm")\n')
            self.assertIn('no kvm', (evidence / 'qemu.log').read_text())
        self.assertNotIn('usb-boot: vm-started', out)
        self.assertIn('usb-boot: vm-failed', out)

    def test_without_the_flag_nothing_touches_the_guest(self):
        result = self.item('step() { echo TOUCHED; }; qga_powershell() { echo TOUCHED; }; DOCKER=echo; msix_usb_check')
        self.assertEqual((result.returncode, result.stdout), (0, ''))

    def test_a_disk_that_never_appears_fails_the_item_and_is_detached(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = self.item(
                'set -euo pipefail; step() { :; }; info() { echo "INFO: $*"; }; infra_fail() { echo "INFRA: $*"; }; '
                'product_fail() { echo "PRODUCT-FAIL: $*"; }; product_pass() { echo "PRODUCT-PASS: $*"; }; '
                'qga_powershell() { echo "usb-disks: 0"; }; docker_stub() { echo "DOCKER: $*" >> "$ARTIFACT_DIR/docker"; }; '
                'DOCKER=docker_stub; CONTAINER_NAME=vm; msix_usb_check',
                MSIX_USB_WRITE='true', ARTIFACT_DIR=tmp, SCRIPT_DIR=str(ROOT / 'tests/e2e'), MSIX_USB_APPEAR_BUDGET='1')
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('FAIL: checklist item 6:', result.stdout)
            self.assertNotIn('PRODUCT-PASS', result.stdout)
            calls = (Path(tmp) / 'docker').read_text()
            self.assertLess(calls.index('qmp-usb-disk.py attach'), calls.index('qmp-usb-disk.py detach'))

    def usb_check(self, tmp, detach):
        """msix_usb_check as run-e2e.sh calls it, with a recorded container."""
        return self.item(
            'set -Eeuo pipefail; step() { :; }; info() { :; }; infra_fail() { echo "INFRA: $*"; }; '
            'product_fail() { echo "PRODUCT-FAIL: $*"; }; product_pass() { :; }; msix_usb_write() { :; }; '
            'qga_powershell() { echo "usb-disks: 0"; }; '
            'docker_stub() { echo "$*" >> "$ARTIFACT_DIR/docker"; case "$*" in *" detach") return "$DETACH" ;; esac; }; '
            'DOCKER=docker_stub; CONTAINER_NAME=vm; msix_usb_check || { echo STOPPED; exit 1; }; echo UNINSTALL',
            MSIX_USB_WRITE='true', ARTIFACT_DIR=tmp, SCRIPT_DIR=str(ROOT / 'tests/e2e'), DETACH=str(detach))

    def test_a_failed_detach_stops_the_run_before_the_uninstall(self):
        # The uninstall restarts Windows, and the firmware could start the
        # installer on a disk that is still attached.
        with tempfile.TemporaryDirectory() as tmp:
            result = self.usb_check(tmp, 1)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn('STOPPED', result.stdout)
        self.assertNotIn('UNINSTALL', result.stdout)
        self.assertIn('INFRA: ', result.stdout)
        # Every item that has no result still has its line.
        for line in ('FAIL: checklist item 6:', 'NOT RUN: checklist item 7:', 'NOT RUN: manual checklist item 8:'):
            self.assertIn(line, result.stdout)

    def test_a_good_detach_goes_on_to_the_uninstall(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = self.usb_check(tmp, 0)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('UNINSTALL', result.stdout)
        self.assertNotIn('checklist item 7:', result.stdout)

    def test_the_runner_stops_when_the_usb_check_does(self):
        self.assertRegex(MsixWiringTests.RUNNER, r'msix_usb_check \|\| \{[^}]*exit 1; \}')

    # The UI Automation patterns that each WinUI control of the page has.
    PATTERNS = {'Button': {'Invoke'}, 'ComboBox': {'ExpandCollapse', 'Selection', 'Value'},
                'ListView': {'Selection', 'Scroll'}, 'TextBlock': set(), 'InfoBar': set()}

    def test_the_drive_script_uses_only_what_the_page_has(self):
        import xml.etree.ElementTree as ET
        page = ET.parse(ROOT / 'shell/Wootc.Shell/MediaWriter/MediaWriterView.xaml')
        kinds = {e.get('AutomationProperties.AutomationId'): e.tag.rsplit('}', 1)[-1] for e in page.iter()}
        script = (ROOT / 'tests/e2e/msix-usb-drive.ps1').read_text()
        ids = set(re.findall(r"'(Writer\w+)'", script))
        self.assertTrue(ids)
        self.assertEqual(ids - kinds.keys(), set())
        for name in re.findall(r"(?m)^Invoke-Control '(\w+)'", script):
            self.assertIn('Invoke', self.PATTERNS[kinds[name]], name)
        controls = dict(re.findall(r"\$(\w+) = (?:Find|Wait)-Control '(\w+)'", script))
        for variable, name in controls.items():
            used = set(re.findall(r'\$' + variable + r'\.GetCurrentPattern\(\[Windows\.Automation\.(\w+)Pattern\]', script))
            self.assertLessEqual(used, self.PATTERNS[kinds[name]], f'{name} is a {kinds[name]}')

    def test_the_option_is_off_by_default_and_reaches_the_runner(self):
        caller = MsixWiringTests.CALLER.read_text()
        self.assertRegex(caller, r'(?m)^      usb_write: \{.*type: boolean, default: false \}$')
        self.assertIn('msix_usb_write: ${{ inputs.usb_write || false }}', caller)
        self.assertIn('msix_usb_write: { type: boolean, default: false }', WORKFLOW)
        self.assertIn('[ "${{ inputs.msix_usb_write }}" = "true" ] && FLAGS+=(--msix-usb-write)', WORKFLOW)
        env = {k: v for k, v in os.environ.items() if not k.startswith('WOOTC_E2E_')}
        result = subprocess.run(['bash', str(ROOT / 'tests/e2e/run-e2e.sh'), '--msix-usb-write'], env=env,
                                text=True, capture_output=True, timeout=60)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn('--msix-package', result.stderr)

    def test_the_write_comes_before_the_uninstall(self):
        runner = MsixWiringTests.RUNNER
        self.assertLess(runner.index('\n        msix_usb_check || '), runner.index('\n    uninstall_check\n'))
        self.assertIn('RESULT_REQUIRED="$RESULT_REQUIRED,msix-item-6,msix-item-6-boot"', runner)


class UsbImageDiffTests(unittest.TestCase):
    """Where the written disk differs from the image (usb-image-diff.py)."""
    MIB = 1024 * 1024
    ESP = 'C12A7328-F81F-11D2-BA4B-00A0C93EC93B'

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

    def image(self, chunks=20, tail=512):
        """A GPT image: partition 1 (ESP) at 2-4 MiB, partition 2 at 4-10 MiB."""
        import struct
        import uuid
        import zlib
        data = bytearray(b'\x5a' * (chunks * self.MIB + tail))
        entries = b''.join(struct.pack('<16s16sQQQ72s', uuid.UUID(kind).bytes_le, uuid.uuid4().bytes_le, first, last, 0, b'')
                           for kind, first, last in ((self.ESP, 4096, 8191), ('0FC63DAF-8483-4772-8E79-3D69D8477DE4', 8192, 20479)))
        entries = entries.ljust(128 * 128, b'\0')
        header = struct.pack('<8sIIIIQQQQ16sQIII', b'EFI PART', 0x10000, 92, 0, 0, 1, len(data) // 512 - 1, 34, 20480,
                             b'\1' * 16, 2, 128, 128, zlib.crc32(entries))
        header = header[:16] + struct.pack('<I', zlib.crc32(header)) + header[20:]
        data[:512] = bytes(446) + struct.pack('<B3sB3sII', 0, b'', 0xEE, b'', 1, 0xFFFFFFFF) + bytes(48) + b'\x55\xaa'
        data[512:1024] = header.ljust(512, b'\0')
        data[1024:1024 + len(entries)] = entries
        return data

    def diff(self, image, disk, digests=None, size=None, head=None, spare=bytes(3 * MIB)):
        lines = [hashlib.sha256(image[at:at + self.MIB]).hexdigest() for at in range(0, len(image), self.MIB)]
        (self.tmp / 'disk').write_bytes(bytes(disk) + bytes(spare))
        (self.tmp / 'chunks').write_text('\n'.join(lines if digests is None else digests(lines)) + '\n')
        result = subprocess.run(['python3', str(ROOT / 'tests/e2e/usb-image-diff.py'), str(self.tmp / 'disk'),
                                 str(len(image) if size is None else size), str(self.tmp / 'chunks'), *([] if head is None else [str(head)])],
                                text=True, capture_output=True)
        self.assertNotIn('Traceback', result.stderr)
        return result.stdout.splitlines()

    def byte_diff(self, image, disk, head=None):
        """The lines after the chunk lines, with the head of the image (or the text HEAD)."""
        import base64
        path = self.tmp / 'head'
        path.write_text(base64.b64encode(bytes(image[:self.MIB])).decode() if head is None else head)
        lines = self.diff(image, disk, head=path)
        # The head adds lines; it changes none of the others.
        plain = self.diff(image, disk)
        self.assertEqual(lines[:len(plain)], plain)
        relocated = [line for line in lines if line.startswith('usb-gpt-relocated')]
        for line in relocated:
            self.assertRegex(line, self.NOT_RELOCATED)
        return [line for line in lines[len(plain):] if line not in relocated]

    NOT_RELOCATED = r'^usb-gpt-relocated: no \([^()]{1,100}\)$'

    @staticmethod
    def seal(disk, at):
        """Gives the GPT header at the byte AT a correct CRC."""
        import struct
        import zlib
        disk[at + 16:at + 20] = bytes(4)
        disk[at + 16:at + 20] = struct.pack('<I', zlib.crc32(disk[at:at + 92]))

    def relocated_disk(self, image, spare=3 * MIB):
        """A larger disk with IMAGE on it, and its backup GPT at the end of the disk."""
        import struct
        disk = bytearray(image) + bytes(spare)
        last = len(disk) // 512 - 1
        usable, = struct.unpack_from('<Q', image, 560)
        struct.pack_into('<Q', disk, 544, last)
        struct.pack_into('<Q', disk, 560, usable + spare // 512)
        self.seal(disk, 512)
        end = last * 512
        disk[end:] = disk[512:1024]
        struct.pack_into('<QQ', disk, end + 24, last, 1)
        struct.pack_into('<Q', disk, end + 72, last - 32)
        self.seal(disk, end)
        disk[end - 32 * 512:end] = disk[1024:1024 + 32 * 512]
        return disk

    def relocation(self, image, disk):
        """The one usb-gpt-relocated line for the whole disk DISK."""
        import base64
        path = self.tmp / 'head'
        path.write_text(base64.b64encode(bytes(image[:self.MIB])).decode())
        lines = self.diff(image, disk[:len(image)], head=path, spare=disk[len(image):])
        line, = [line for line in lines if line.startswith('usb-gpt-relocated')]
        self.assertTrue(lines[0].startswith('usb-diff: chunks='), lines)
        return line

    @staticmethod
    def accepted(image):
        return f'usb-gpt-relocated: bytes={len(image)} sha256={hashlib.sha256(image).hexdigest()}'

    def test_a_relocated_gpt_gives_the_hash_of_the_image(self):
        image = self.image()
        disk = self.relocated_disk(image)
        self.assertNotEqual(disk[:len(image)], image)
        self.assertEqual(self.relocation(image, disk), self.accepted(image))

    def test_a_relocation_does_not_hide_a_later_change(self):
        image = self.image()
        for at in (5 * self.MIB + 9, len(image) - 1):
            with self.subTest(at=at):
                disk = self.relocated_disk(image)
                disk[at] ^= 1
                line = self.relocation(image, disk)
                self.assertRegex(line, rf'^usb-gpt-relocated: bytes={len(image)} sha256=[0-9a-f]{{64}}$')
                self.assertEqual(line.rsplit('=', 1)[1], hashlib.sha256(image[:at] + disk[at:at + 1] + image[at + 1:]).hexdigest())
                self.assertNotEqual(line, self.accepted(image))

    def test_anything_but_a_whole_relocation_is_refused(self):
        import struct
        image = self.image()
        end = len(image) + 3 * self.MIB - 512
        both, array = (512, end), end - 32 * 512

        def flip(*places, seal=()):
            def change(disk):
                for at in places:
                    disk[at] ^= 1
                for at in seal:
                    self.seal(disk, at)
            return change

        def put(offset, value, headers=both, form='<Q'):
            def change(disk):
                for at in headers:
                    struct.pack_into(form, disk, at + offset, value)
                    self.seal(disk, at)
            return change

        def blank(start, stop):
            def change(disk):
                disk[start:stop] = bytes(stop - start)
            return change

        for name, change, word in (
                ('MBR byte', flip(440), '440'),
                ('byte after the tables', flip(600000), '600000'),
                ('byte after the header', flip(512 + 200), '712'),
                ('partition entry', flip(1024 + 40), ''),
                ('partition entry in both arrays', flip(1024 + 40, array + 40), ''),
                ('disk GUID', flip(512 + 56, seal=(512,)), '568'),
                ('disk GUID in both headers', flip(512 + 56, end + 56, seal=both), '568'),
                ('first usable LBA', flip(512 + 40, end + 40, seal=both), '552'),
                ('primary CRC', flip(512 + 16), 'CRC'),
                ('primary signature', flip(512), 'signature'),
                ('backup LBA before the end', put(32, end // 512 - 1, (512,)), 'backup LBA'),
                ('backup LBA far away', put(32, 2 ** 64 - 1, (512,)), 'backup LBA'),
                ('last usable LBA with another delta', put(48, 20480 + 6144 - 1), 'last usable'),
                ('last usable LBA not moved', put(48, 20480), 'last usable'),
                ('no backup header', blank(end, end + 512), 'backup header'),
                ('backup CRC', flip(end + 16), 'CRC'),
                ('backup current LBA', put(24, 1, (end,)), 'backup header'),
                ('backup alternate LBA', put(32, 2, (end,)), 'backup header'),
                ('backup disk GUID', flip(end + 56, seal=(end,)), 'backup header'),
                ('backup first usable LBA', flip(end + 40, seal=(end,)), 'backup header'),
                ('backup last usable LBA', put(48, 20480, (end,)), 'backup header'),
                ('backup entry count', put(80, 127, (end,), '<I'), 'backup header'),
                ('backup entry size', put(84, 256, (end,), '<I'), 'backup header'),
                ('backup entries CRC', flip(end + 88, seal=(end,)), 'backup header'),
                ('backup entries are the primary ones', put(72, 2, (end,)), 'array'),
                ('backup entries over the header', put(72, end // 512 - 31, (end,)), 'array'),
                ('backup entries far away', put(72, 2 ** 64 - 1, (end,)), 'array'),
                ('no backup entries', blank(array, end), 'array'),
                ('one byte of the backup entries', flip(end - 1), 'array')):
            with self.subTest(name=name):
                disk = self.relocated_disk(image)
                change(disk)
                line = self.relocation(image, disk)
                self.assertRegex(line, self.NOT_RELOCATED)
                self.assertIn(word, line)

    def test_a_relocation_needs_a_good_gpt_in_the_image(self):
        import struct
        for offset, form, value in ((0, '<Q', 0), (12, '<I', 2 ** 32 - 1), (12, '<I', 20), (24, '<Q', 2), (32, '<Q', 40000),
                                    (72, '<Q', 2 ** 64 - 1), (80, '<I', 2 ** 32 - 1), (80, '<I', 0), (84, '<I', 2 ** 32 - 1), (84, '<I', 0)):
            with self.subTest(offset=offset, value=value):
                image = self.image()
                struct.pack_into(form, image, 512 + offset, value)
                self.seal(image, 512)
                self.assertRegex(self.relocation(image, self.relocated_disk(image)), self.NOT_RELOCATED)
        image = self.image()
        image[512 + 16] ^= 1
        self.assertRegex(self.relocation(image, self.relocated_disk(image)), self.NOT_RELOCATED)
        # Smaller than its own tables, and with no room for a header.
        for size in (100 * 512, 700):
            image = self.image()[:size]
            disk = self.relocated_disk(self.image())
            self.assertRegex(self.relocation(image, disk), self.NOT_RELOCATED)

    def test_no_relocation_line_without_a_change_or_a_proven_head(self):
        image = self.image()
        self.assertNotIn('usb-gpt', '\n'.join(self.diff(image, image)))
        path = self.tmp / 'bad-head'
        path.write_text('aGVhZA==')
        disk = self.relocated_disk(image)
        for head in (None, path, self.tmp / 'absent'):
            lines = self.diff(image, disk[:len(image)], head=head, spare=disk[len(image):])
            self.assertIn('differ=1 ', lines[0])
            self.assertNotIn('usb-gpt', '\n'.join(lines))

    def test_a_changed_mbr_disk_signature_is_named(self):
        image = self.image()
        disk = bytearray(image)
        disk[440:444] = b'\xa1\xb2\xc3\xd4'
        self.assertEqual(self.byte_diff(image, disk), [
            f'usb-diff-bytes: compared={self.MIB} differ=4 runs=1',
            'usb-diff-bytes-run: 440-443 MBR disk signature; image=00000000 disk=a1b2c3d4'])

    def test_every_mbr_field_has_its_name(self):
        image = self.image()
        disk = bytearray(image)
        disk[430:512] = bytes(255 - byte for byte in disk[430:512])
        names = [re.match(r'usb-diff-bytes-run: (\d+-\d+) (.+?); ', line).groups() for line in self.byte_diff(image, disk)[1:]]
        self.assertEqual(names, [
            ('430-439', 'MBR boot code'), ('440-443', 'MBR disk signature'), ('444-445', 'MBR reserved'),
            ('446-461', 'MBR partition entry 1'), ('462-477', 'MBR partition entry 2'), ('478-493', 'MBR partition entry 3'),
            ('494-509', 'MBR partition entry 4'), ('510-511', 'MBR boot signature')])

    def test_changed_gpt_fields_are_named_and_split(self):
        image = self.image()
        disk = bytearray(image)
        for start, end in ((528, 532), (536, 604), (1024 + 128 + 40, 1024 + 128 + 41)):
            disk[start:end] = bytes(255 - byte for byte in disk[start:end])
        head, *lines = self.byte_diff(image, disk)
        self.assertEqual(head, f'usb-diff-bytes: compared={self.MIB} differ=73 runs=11')
        names = [re.match(r'usb-diff-bytes-run: (\d+-\d+) (.+?); ', line).groups() for line in lines]
        self.assertEqual(names, [
            ('528-531', 'GPT header CRC'), ('536-543', 'GPT current LBA'), ('544-551', 'GPT backup LBA'),
            ('552-559', 'GPT first usable LBA'), ('560-567', 'GPT last usable LBA'), ('568-583', 'GPT disk GUID'),
            ('584-591', 'GPT entries LBA'), ('592-595', 'GPT entry count'), ('596-599', 'GPT entry size'),
            ('600-603', 'GPT entries CRC'), ('1192-1192', 'GPT partition entry 2')])

    def test_gpt_names_need_a_gpt_in_the_image(self):
        import struct
        gpt = self.image()
        image = bytearray(gpt)
        image[:512] = bytes(446) + struct.pack('<B3sB3sII', 0x80, b'', 0x83, b'', 1024, 4096) + bytes(48) + b'\x55\xaa'
        image[512:1024] = bytes(512)
        disk = bytearray(image)
        disk[512:1024] = gpt[512:1024]
        disk[600000] ^= 1
        lines = self.byte_diff(image, disk)
        self.assertNotIn('GPT', '\n'.join(lines))
        self.assertIn('512-', lines[1])
        self.assertIn(' outside any partition; ', lines[1])
        # A partition in the first MiB, and the old and the new byte.
        self.assertEqual(lines[-1], 'usb-diff-bytes-run: 600000-600000 partition 1 (0x83); image=5a disk=5b')

    def test_a_run_stops_where_a_partition_starts(self):
        import struct
        image = bytearray(b'\x5a' * (2 * self.MIB))
        image[:512] = bytes(446) + struct.pack('<B3sB3sII', 0x80, b'', 0x83, b'', 1024, 1024) + bytes(48) + b'\x55\xaa'
        disk = bytearray(image)
        disk[524288 - 40:524288 + 2] = bytes(42)
        self.assertEqual(self.byte_diff(image, disk), [
            f'usb-diff-bytes: compared={self.MIB} differ=42 runs=2',
            f'usb-diff-bytes-run: 524248-524287 outside any partition; image={"5a" * 32}... disk={"00" * 32}...',
            'usb-diff-bytes-run: 524288-524289 partition 1 (0x83); image=5a5a disk=0000'])

    def test_byte_runs_are_bounded(self):
        image = self.image()
        disk = bytearray(image)
        for at in range(600000, 600040, 2):
            disk[at] ^= 1
        lines = self.byte_diff(image, disk)
        self.assertEqual(lines[0], f'usb-diff-bytes: compared={self.MIB} differ=20 runs=20')
        self.assertEqual(sum(line.startswith('usb-diff-bytes-run: ') for line in lines), 16)
        self.assertEqual(lines[-1], 'usb-diff-bytes-omitted: 4')

    def test_a_bad_head_leaves_only_the_chunk_comparison(self):
        image = self.image()
        disk = bytearray(image)
        disk[440] ^= 1
        for head in ('', 'aGVhZA==', 'not base64', '\xe9'):
            with self.subTest(head=head):
                line, = self.byte_diff(image, disk, head=head)
                self.assertRegex(line, r'^usb-diff-bytes: unavailable \(.+\)$')
        self.assertIn('does not match the first chunk digest', self.byte_diff(image, disk, head='aGVhZA==')[0])
        *chunks, line = self.diff(image, disk, head=self.tmp / 'absent')
        self.assertEqual(chunks, self.diff(image, disk))
        self.assertRegex(line, r'^usb-diff-bytes: unavailable \(.+\)$')

    def test_a_good_first_chunk_has_no_byte_lines(self):
        image = self.image()
        disk = bytearray(image)
        disk[2 * self.MIB] ^= 1
        self.assertEqual(self.byte_diff(image, disk), [])

    def test_an_image_shorter_than_the_head(self):
        image = self.image()[:100 * 512]
        disk = bytearray(image)
        disk[-1] ^= 1
        self.assertEqual(self.byte_diff(image, disk)[0], 'usb-diff-bytes: compared=51200 differ=1 runs=1')

    def test_identical(self):
        image = self.image()
        self.assertEqual(self.diff(image, image), ['usb-diff: chunks=21 differ=0 first=none last=none'])

    def test_a_changed_chunk_names_its_partition(self):
        image = self.image()
        disk = bytearray(image)
        disk[2 * self.MIB + 77] ^= 1
        head, line = self.diff(image, disk)
        self.assertEqual(head, f'usb-diff: chunks=21 differ=1 first={2 * self.MIB} last={3 * self.MIB - 1}')
        self.assertTrue(line.startswith(f'usb-diff-range: {2 * self.MIB}-{3 * self.MIB - 1} overlaps partition 1 ('), line)
        self.assertIn('content=data', line)
        self.assertNotIn('partition 2', line)

    def test_every_region_of_a_range_is_named(self):
        image = self.image()
        disk = bytearray(image)
        for chunk in (0, 3, 4):
            disk[chunk * self.MIB + 600000] ^= 1
        _, first, second = self.diff(image, disk)
        self.assertIn('partition table area', first)
        self.assertIn('outside any partition', first)
        self.assertIn('partition 1 (', second)
        self.assertIn('partition 2 (', second)
        self.assertNotIn('outside', second)

    def test_an_unwritten_tail_is_all_zero(self):
        image = self.image()
        disk = image[:15 * self.MIB] + bytes(len(image) - 15 * self.MIB)
        head, line = self.diff(image, disk)
        self.assertIn('differ=6 ', head)
        self.assertIn(f'{15 * self.MIB}-{len(image) - 1} ', line)
        self.assertIn('content=all-zero', line)

    def test_ranges_are_bounded(self):
        image = self.image()
        disk = bytearray(image)
        for chunk in range(0, 20, 2):
            disk[chunk * self.MIB + 600000] ^= 1
        lines = self.diff(image, disk)
        self.assertEqual(sum(line.startswith('usb-diff-range: ') for line in lines), 8)
        self.assertEqual(lines[-1], 'usb-diff-ranges-omitted: 2')

    def test_a_bad_partition_table_is_unknown(self):
        import struct
        image = self.image()
        for at, junk in ((512, b'\xff' * 512), (0, b'\xff' * 34 * 512), (0, bytes(34 * 512)),
                         (512 + 72, struct.pack('<Q', 2 ** 64 - 1)), (512 + 80, b'\xff' * 8), (1024 + 32, b'\xff' * 16)):
            with self.subTest(at=at, junk=junk[:4]):
                disk = bytearray(image)
                disk[at:at + len(junk)] = junk
                head, line = self.diff(image, disk)
                self.assertIn('differ=1 ', head)
                self.assertIn('unknown', line)

    def test_an_mbr_names_its_partition(self):
        import struct
        image = bytearray(b'\x5a' * (4 * self.MIB))
        image[:512] = bytes(446) + struct.pack('<B3sB3sII', 0x80, b'', 0x83, b'', 2048, 2048) + bytes(48) + b'\x55\xaa'
        disk = bytearray(image)
        disk[self.MIB] ^= 1
        disk[3 * self.MIB] ^= 1
        _, first, second = self.diff(image, disk)
        self.assertIn('partition 1 (0x83)', first)
        self.assertIn('outside any partition', second)

    def test_bad_input_is_unavailable(self):
        image = self.image()
        for change in ({'digests': lambda lines: lines[:-1]}, {'digests': lambda lines: ['no digest'] + lines[1:]},
                       {'digests': lambda lines: []}, {'size': 0}, {'size': '-5'}, {'size': 'x'}, {'size': 10 ** 12}):
            with self.subTest(change=change):
                out = self.diff(image, image, **change)
                self.assertEqual(len(out), 1)
                self.assertRegex(out[0], r'^usb-diff: unavailable \(.+\)$')


class QmpUsbDiskTests(unittest.TestCase):
    """The hotplug of the blank USB disk, against a recorded QMP."""

    def setUp(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location('qmp_usb', ROOT / 'tests/e2e/qmp-usb-disk.py')
        self.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.module)
        self.calls = []

    def qmp(self, fail=()):
        test = self

        class Fake:
            def command(self, name, arguments=None):
                test.calls.append((name, arguments))
                if name in fail:
                    raise test.module.Refusal(name)
                return {}
        return Fake()

    def test_attach_adds_a_removable_usb_disk_on_the_blank_file(self):
        self.module.attach(self.qmp(), '/storage/msix-usb.img')
        (_, block), (_, device) = self.calls
        self.assertEqual([c[0] for c in self.calls], ['blockdev-add', 'device_add'])
        self.assertEqual((block['driver'], block['file']['filename']), ('raw', '/storage/msix-usb.img'))
        self.assertEqual((device['driver'], device['removable'], device['drive']), ('usb-storage', True, block['node-name']))

    def test_a_refused_device_leaves_no_block_node(self):
        with self.assertRaises(self.module.Refusal):
            self.module.attach(self.qmp(fail=('device_add',)), '/storage/msix-usb.img')
        self.assertEqual(self.calls[-1][0], 'blockdev-del')

    def test_only_the_runs_own_file_is_accepted(self):
        for path in ('/storage/data.qcow2', '/dev/sda', '/storage/../msix-usb.img'):
            with self.assertRaises(self.module.Refusal):
                self.module.attach(self.qmp(), path)
        self.assertEqual(self.calls, [])

    def test_detach_removes_the_device_then_its_node(self):
        self.module.detach(self.qmp(), pause=0)
        self.assertEqual([c[0] for c in self.calls], ['device_del', 'blockdev-del'])
        with self.assertRaises(self.module.Refusal):
            self.module.detach(self.qmp(fail=('blockdev-del',)), pause=0)


if __name__ == '__main__':
    unittest.main()
