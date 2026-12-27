#!/usr/bin/env python3
"""The engine-install E2E lane (run-e2e.sh --engine-install, #212), without a VM.

The lane runs the shipped command `wootc-engine.exe install --image REF
[--signed-by OWNER/REPO]` in the guest. Each check here is a counterexample
that the harness must refuse: a flag that changes what the lane proves, a
refusal that is not about the signature, a PC that changed after a refusal, an
image staged without its signer, or a run that skipped a step.
"""
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
E2E = ROOT / 'tests/e2e'
RUNNER = E2E / 'run-e2e.sh'
LIB = E2E / 'lib/engine-install.sh'
CHECK = E2E / 'engine-install-check.py'
DIRECTIVE = E2E / 'gui-drive-directive.py'
WORKFLOWS = ROOT.parent / '.github/workflows'

IMAGE = 'ghcr.io/hanthor/bst-template-test:latest'
UNSIGNED = 'ghcr.io/hanthor/bst-template-test/live-iso:latest'
OWNER = 'hanthor/bst-template-test'
OTHER = 'tuna-os/bst-image-template'
PASSWORD = 'wootc-e2e-pass'
RESULTS = [
    'engine-install-package',
    'engine-install-other-signer-refused-picture',
    'engine-install-other-signer', 'engine-install-other-signer-unchanged',
    'engine-install-unsigned-refused-picture',
    'engine-install-unsigned', 'engine-install-unsigned-unchanged',
    'engine-install-armed', 'engine-install-installed-picture', 'engine-install-bundle',
    'engine-install-require-bundle', 'engine-install-one-shot',
]
# The fourth picture is taken by run-e2e.sh, at the first Linux start.
PICTURES = [r for r in RESULTS if r.endswith('-picture')] + ['engine-install-first-linux-start-picture']
REQUIRED = RESULTS + ['engine-install-first-linux-start-picture']


def clean_env(**extra):
    env = {k: v for k, v in os.environ.items() if not k.startswith('WOOTC_')}
    env.update(extra)
    return env


# The gate after the flag checks is native-package.py. This python3 records that
# the runner got there and refuses the package, so that no run starts a VM.
PYTHON_STUB = f"""#!/bin/sh
case "$1" in */native-package.py) : > "$PACKAGE_GATE"; exit 1 ;; esac
exec '{sys.executable}' "$@"
"""


def runner(*args, **env):
    """run-e2e.sh up to the package gate: its exit code, and whether it got there."""
    with tempfile.TemporaryDirectory() as tmp:
        stub, gate = Path(tmp) / 'python3', Path(tmp) / 'gate'
        stub.write_text(PYTHON_STUB)
        stub.chmod(0o755)
        result = subprocess.run(
            ['bash', str(RUNNER), *args], text=True, capture_output=True, timeout=60,
            env=clean_env(**env, PATH=f"{tmp}:{os.environ['PATH']}", PACKAGE_GATE=str(gate)))
        return result, gate.exists()


def runner_function(name, end='\n}\n'):
    """The source of one function of run-e2e.sh, to run it against stubs."""
    source = RUNNER.read_text()
    start = source.index(f'\n{name}() {{\n')
    return source[start:source.index(end, start) + len(end)]


STUBS = r'''
set -Eeuo pipefail
SCRIPT_DIR="$E2E"; RUN_ID=run-1; IMAGE_REF="$IMAGE"
NATIVE_BRAND=wootc; NATIVE_INSTALLER=inno; NATIVE_UNELEVATED=1; GUI_FRONTEND=native; GUI_INSTALL=true
step() { echo "STEP $*"; }; info() { echo "INFO $*"; }; pass() { echo "PASS $*"; }; warn() { echo "WARN $*"; }
fail() { echo "FAIL $*"; }; infra_fail() { echo "INFRA_FAIL $*"; }; product_fail() { echo "PRODUCT_FAIL $*"; }
product_pass() { echo "PRODUCT_PASS $1"; }
# What vm_screendump leaves: a PNG, a PPM (no ffmpeg), or nothing (it never fails).
vm_screendump() {
    case "${PICTURE:-png}" in
        png) printf '\211PNG\r\n\032\nx' > "$ARTIFACT_DIR/$1.png" ;;
        ppm) printf 'P6\n1 1\n255\nabc' > "$ARTIFACT_DIR/$1.ppm" ;;
        torn) : > "$ARTIFACT_DIR/$1.png" ;;
        text) echo not a picture > "$ARTIFACT_DIR/$1.png" ;;
    esac
    return 0
}
deadline_in() { echo $(( $(date +%s) + $1 )); }; past_deadline() { [ "$(date +%s)" -ge "$1" ]; }
sleep() { :; }
wootc_redact_fixture_password() { printf '%s' "$1"; }
source "$E2E/lib/migration.sh"
source "$E2E/lib/gui-native.sh"
source "$E2E/lib/engine-install.sh"
'''


class LibTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)

    def bash(self, body, **env):
        return subprocess.run(['bash', '-c', STUBS + body], text=True, capture_output=True, timeout=60,
                              env=clean_env(E2E=str(E2E), IMAGE=IMAGE, ARTIFACT_DIR=str(self.dir), **env))


class FlagTests(unittest.TestCase):
    REFUSED = [
        (['--offline'], {}), (['--phase3'], {}), (['--standard-user'], {}), (['--msix-package'], {}),
        (['--replace-windows'], {}), (['--replace-windows', '--remove-windows'], {}),
        (['--mok-miss-first'], {}), (['--fault-inject=bcd-arming'], {}), (['--recovery-check'], {}),
        ([], {'WOOTC_E2E_BITLOCKER': 'on'}), ([], {'WOOTC_E2E_GUI_DOCUMENTS': '1'}),
        ([], {'WOOTC_E2E_NATIVE_PROOF': '1'}), ([], {'WOOTC_E2E_GUI_FRONTEND': 'wails'}),
        ([], {'WOOTC_E2E_NATIVE_INSTALLER': 'msix'}), ([], {'WOOTC_E2E_FIRMWARE_DB': 'none'}),
        ([], {'WOOTC_E2E_SNAPSHOT_OUT': '/nonexistent'}), ([], {'WOOTC_E2E_WINDOWS_STYLE': 'off'}),
    ]

    def assertRefused(self, run):
        result, reached_package = run
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertFalse(reached_package)

    def test_every_refused_combination_stops_at_the_flag_check(self):
        for flags, env in self.REFUSED:
            with self.subTest(flags=flags, env=env):
                self.assertRefused(runner(IMAGE, '--gui-install', '--engine-install', *flags, **env))

    def test_it_needs_the_gui_staging(self):
        self.assertRefused(runner(IMAGE, '--engine-install'))

    def test_only_the_image_with_the_known_signers_is_accepted(self):
        for image in ('ghcr.io/tuna-os/yellowfin:gnome', 'ghcr.io/hanthor/bst-template-test:other', UNSIGNED):
            with self.subTest(image=image):
                self.assertRefused(runner(image, '--gui-install', '--engine-install'))
        self.assertRefused(runner('--gui-install', '--engine-install'))

    def test_the_supported_combination_passes_the_flag_check(self):
        for flags in ([], ['--uninstall-check']):
            with self.subTest(flags=flags):
                result, reached_package = runner(IMAGE, '--gui-install', '--engine-install', *flags)
                self.assertTrue(reached_package, result.stdout + result.stderr)


class CommandTests(LibTestCase):
    def script(self, name, exe, *args):
        quoted = ' '.join(f"'{a}'" for a in args)
        result = self.bash(f'engine_install_run_ps {name} {exe} {quoted}')
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def args(self, *case):
        result = self.bash('engine_install_args ' + ' '.join(f"'{a}'" for a in case))
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.split()

    ACCOUNT = ['--username', 'wootc', '--password', PASSWORD, '--hostname', 'wootc-test', '--disk-size', '30']

    def test_the_exact_engine_command_for_each_case(self):
        self.assertEqual(self.args(IMAGE, OTHER), ['install', '--image', IMAGE, *self.ACCOUNT, '--signed-by', OTHER])
        self.assertEqual(self.args(UNSIGNED, OWNER), ['install', '--image', UNSIGNED, *self.ACCOUNT, '--signed-by', OWNER])
        # The default signer rule is what runs: no signer flag at all.
        self.assertEqual(self.args(IMAGE), ['install', '--image', IMAGE, *self.ACCOUNT])

    def test_the_account_is_the_one_the_harness_checks_later(self):
        value = json.loads(subprocess.run(
            ['bash', '-c', f"python3 '{DIRECTIVE}' native r {'a' * 32} '{IMAGE}' | base64 -d"],
            text=True, capture_output=True, check=True, env=clean_env()).stdout)
        self.assertEqual(self.ACCOUNT, ['--username', value['username'], '--password', value['password'],
                                        '--hostname', value['hostname'], '--disk-size', str(value['diskSizeGb'])])

    def test_the_batch_file_runs_the_installed_engine_detached(self):
        text = self.script('case', 'wootc-engine.exe', *self.args(IMAGE, OTHER))
        self.assertIn(f'"$bundle\\wootc-engine.exe" install --image {IMAGE} ', text)
        self.assertIn(f'--signed-by {OTHER}\n', text)
        for part in ('>"$dir\\case.out"', '2>"$dir\\case.err"', '>"$dir\\case.rc" echo rc=%ERRORLEVEL%',
                     'set WOOTC_E2E_DRIVE=1', 'wootc Native Preview\\wootc\\bundle'):
            self.assertIn(part, text)
        # Elevated, for the signed-in account: the engine refuses any other.
        self.assertRegex(text, r'schtasks /Create /TN wootc-e2e-engine .*/RU \$who /IT /RL HIGHEST')
        self.assertIn('schtasks /Run /TN wootc-e2e-engine', text)

    def test_an_argument_that_cmd_or_powershell_would_read_is_refused(self):
        for bad in ('a b', 'a&b', '$x', '`x', '%PATH%', 'a"b', "a|b", ''):
            result = self.bash('engine_install_run_ps case wootc-engine.exe install "$BAD"', BAD=bad)
            self.assertNotEqual(result.returncode, 0, bad)
            self.assertNotIn('schtasks', result.stdout)
        self.assertNotEqual(self.bash('engine_install_run_ps case Wootc.Shell.exe install').returncode, 0)
        # No subcommand starts the app, not an install.
        self.assertNotEqual(self.bash('engine_install_run_ps case wootc-engine.exe').returncode, 0)

    def test_the_password_is_removed_from_what_the_run_keeps_and_prints(self):
        result = self.bash('''
qga_powershell() { case "$1" in *schtasks\\ /Create*) echo engine-run-started: case ;; *.rc*) echo rc=1 ;; *) echo "tail wootc-e2e-pass" ;; esac; }
qga_read() { echo "out wootc-e2e-pass"; }
engine_install_run case 60 wootc-engine.exe install --password wootc-e2e-pass
echo "RC=$ENGINE_INSTALL_RC"
''')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('RC=1', result.stdout)
        self.assertNotIn(PASSWORD, result.stdout + result.stderr)
        kept = list((self.dir / 'engine-install').iterdir())
        self.assertTrue(kept)
        for path in kept:
            self.assertNotIn(PASSWORD, path.read_text(), path)

    def test_a_run_without_an_exit_code_is_no_answer(self):
        result = self.bash('''
qga_powershell() { case "$1" in *schtasks\\ /Create*) echo engine-run-started: case ;; *) echo pending ;; esac; }
qga_read() { return 1; }
engine_install_run case 1 wootc-engine.exe install || true
echo "RC=<$ENGINE_INSTALL_RC>"
''')
        self.assertIn('RC=<>', result.stdout)


class TimeoutTests(LibTestCase):
    """An engine command that gives no exit code must say where it stopped."""
    GUEST = r'''
# The two output reads: stream $1 fails when it is named in $UNREAD.
guest_stream() {
    case " ${UNREAD:-} " in *" $1 "*) return 1 ;; esac
    if [ "$1" = out ]; then printf '%s' "$OUT"; else printf '%s' "$ERR"; fi
}
qga_read() { guest_stream out; }
qga_powershell() {
    case "$1" in
        *schtasks\ /Create*) echo engine-run-started: install ;;
        *engine-timeout*) printf '%s' "$1" > "$ARTIFACT_DIR/reading-script"; [ -z "${READING_FAILS:-}" ] || return 1
            printf 'engine-timeout reading=1 engine-processes=1 blob-files=3 blob-bytes=100\r\n'
            [ -z "${READING_BREAKS:-}" ] || return 1
            printf 'engine-timeout reading=2 engine-processes=1 blob-files=3 blob-bytes=200\r\n' ;;
        *install.out*) guest_stream out ;;
        *install.err*) guest_stream err ;;
        *) echo pending ;;
    esac
}
status=0
engine_install_run install 1 "${EXE:-wootc-engine.exe}" install || status=$?
echo; echo "STATUS=$status"
'''

    def run_timeout(self, out='', err='', **env):
        result = self.bash(self.GUEST, OUT=out, ERR=err, **env)
        self.assertIn('STATUS=1', result.stdout, result.stdout + result.stderr)
        failures = [l for l in result.stdout.splitlines() if 'FAIL' in l]
        self.assertEqual(len(failures), 1, result.stdout)
        self.assertRegex(failures[0], r'^INFRA_FAIL Engine install: install gave no exit code within 1 s\b')
        self.assertNotIn(PASSWORD, result.stdout + result.stderr)
        for path in (self.dir / 'engine-install').iterdir():
            self.assertNotIn(PASSWORD, path.read_text(), path)
        return failures[0], result.stdout

    def test_the_failure_names_the_last_line_of_the_engine(self):
        line, _ = self.run_timeout('first\r\nDownloading\t42%\x1b\r\n\r\n  \r\n', err='from stderr\n')
        self.assertIn('Downloading 42%', line)
        self.assertNotRegex(line, r'[\x00-\x1f]')
        self.assertNotIn('first', line)
        self.assertNotIn('from stderr', line)

    def test_without_output_the_last_error_line_is_named(self):
        line, _ = self.run_timeout(' \r\n', err='one\nlast error\n')
        self.assertIn('last error', line)

    def test_output_that_could_not_be_read_is_not_an_engine_that_printed_nothing(self):
        for exe in ('wootc-engine.exe', 'tunaos-media-helper.exe'):
            with self.subTest(exe=exe):
                silent, _ = self.run_timeout(EXE=exe)
                lines = [self.run_timeout(EXE=exe, UNREAD=unread)[0] for unread in ('out', 'err', 'out err')]
                self.assertEqual(len({silent, *lines}), 4, [silent, *lines])

    def test_an_error_line_is_not_the_last_line_when_the_output_could_not_be_read(self):
        for exe in ('wootc-engine.exe', 'tunaos-media-helper.exe'):
            with self.subTest(exe=exe):
                read, _ = self.run_timeout(err='last error\n', EXE=exe)
                unread, _ = self.run_timeout(err='last error\n', EXE=exe, UNREAD='out')
                self.assertIn('last error', unread)
                self.assertNotEqual(read, unread)

    def test_an_unread_stream_is_kept_in_the_evidence(self):
        kept = self.dir / 'engine-install/install.timeout.txt'
        self.run_timeout()
        read = kept.read_text()
        self.run_timeout(UNREAD='out err')
        self.assertNotEqual(kept.read_text(), read)

    def test_a_reading_that_breaks_off_says_so(self):
        kept = self.dir / 'engine-install/install.timeout.txt'
        self.run_timeout('x', READING_BREAKS='1')
        lines = kept.read_text().splitlines()
        self.assertIn('blob-bytes=100', lines[0])
        self.assertEqual(len(lines), 2, lines)

    def test_the_line_holds_no_password_and_is_short(self):
        for lead in (0, 290, 295, 5000):
            line, _ = self.run_timeout('x' * lead + PASSWORD + 'y' * 900)
            self.assertNotIn('wootc-e2e-', line)
            self.assertLess(len(line), 450)

    def test_the_download_is_read_twice_and_kept(self):
        _, out = self.run_timeout('x')
        kept = (self.dir / 'engine-install/install.timeout.txt').read_text()
        for text in (kept, out):
            self.assertIn('blob-bytes=100', text)
            self.assertIn('blob-bytes=200', text)
        # On its own line in the job log, after the engine's unfinished one.
        self.assertRegex(out, r'(?m)^ +engine-timeout reading=1 ')
        script = (self.dir / 'reading-script').read_text()
        for part in ('C:\\wootc\\bundle\\oci\\blobs\\sha256', 'wootc-engine', 'Start-Sleep -Seconds 20'):
            self.assertIn(part, script)

    def test_a_failed_reading_leaves_the_original_failure(self):
        line, _ = self.run_timeout('last words', READING_FAILS='1')
        self.assertIn('last words', line)
        kept = (self.dir / 'engine-install/install.timeout.txt').read_text()
        self.assertTrue(kept.strip())
        self.assertNotIn('blob-bytes', kept)

    def test_a_command_with_an_exit_code_is_not_read(self):
        result = self.bash(self.GUEST.replace('*) echo pending', '*) echo rc=0'), OUT='x', ERR='')
        self.assertIn('STATUS=0', result.stdout, result.stdout + result.stderr)
        self.assertFalse((self.dir / 'engine-install/install.timeout.txt').exists())


def helper_error(kind='signature', reason='other-signer', message='nobody signed "this" & that'):
    event = {'event': 'error', 'kind': kind, 'message': message}
    if reason:
        event['reason'] = reason
    return json.dumps(event) + '\n'


class RefusalTests(LibTestCase):
    def verdict(self, reason='other-signer', engine_rc='1', helper_rc='1', helper=None, state=None):
        helper = helper_error() if helper is None else helper
        if state is None:
            state = json.dumps({'state': 'failed', 'error': 'checking X: nobody signed "this" & that'})
        (self.dir / 'helper').write_text(helper)
        (self.dir / 'state').write_text(state)
        result = subprocess.run(['python3', str(CHECK), 'refusal', reason, engine_rc, helper_rc,
                                 str(self.dir / 'helper'), str(self.dir / 'state')], text=True, capture_output=True)
        return result.returncode, result.stdout.split(':')[0].strip()

    def test_a_signature_refusal_with_the_wanted_reason(self):
        self.assertEqual(self.verdict(), (0, 'refused'))
        self.assertEqual(self.verdict('unsigned', helper=helper_error(reason='unsigned')), (0, 'refused'))

    def test_an_install_that_was_not_refused(self):
        self.assertEqual(self.verdict(engine_rc='0'), (3, 'accepted'))
        self.assertEqual(self.verdict(helper='{"event":"signature"}\n', helper_rc='0'), (3, 'accepted'))

    def test_the_wrong_reason(self):
        self.assertEqual(self.verdict('unsigned'), (3, 'other-reason'))

    def test_a_network_error_is_not_a_refusal(self):
        self.assertEqual(self.verdict(helper=helper_error('network', None)), (4, 'network'))

    def test_a_usage_error_is_not_a_refusal(self):
        # The channel gate and a bad flag also exit non-zero, before the check.
        self.assertEqual(self.verdict(engine_rc='2'), (3, 'usage'))
        self.assertEqual(self.verdict(engine_rc='10'), (3, 'usage'))
        self.assertEqual(self.verdict(helper=helper_error('usage', None)), (3, 'usage'))

    def test_no_answer(self):
        self.assertEqual(self.verdict(engine_rc=''), (4, 'no-answer'))
        self.assertEqual(self.verdict(helper=''), (4, 'no-answer'))
        self.assertEqual(self.verdict(helper='not json\n'), (4, 'no-answer'))
        self.assertEqual(self.verdict(helper_rc=''), (4, 'no-answer'))
        self.assertEqual(self.verdict(helper_rc='0'), (4, 'no-answer'))

    def test_an_engine_that_stopped_for_another_reason(self):
        for state in ('', '{}', json.dumps({'state': 'failed', 'error': 'no space'}),
                      json.dumps({'state': 'armed', 'error': 'nobody signed "this" & that'})):
            self.assertEqual(self.verdict(state=state), (4, 'engine-unattributed'), state)


SNAPSHOT = '\r\n'.join([
    'snapshot-begin',
    'esp EFI\\Microsoft\\Boot\\bootmgfw.efi -',
    'esp EFI\\Boot\\bootx64.efi ' + 'a' * 64,
    'firmware identifier              {fwbootmgr}',
    'firmware displayorder            {bootmgr}',
    'firmware timeout                 0',
    'bootmgr identifier               {bootmgr}',
    'snapshot-complete', ''])


class UnchangedTests(LibTestCase):
    def compare(self, before, after):
        (self.dir / 'before').write_text(before)
        (self.dir / 'after').write_text(after)
        return subprocess.run(['python3', str(CHECK), 'unchanged', str(self.dir / 'before'), str(self.dir / 'after')],
                              text=True, capture_output=True)

    def add(self, line):
        return SNAPSHOT.replace('snapshot-complete', line + '\r\nsnapshot-complete')

    def test_the_same_pc_is_unchanged(self):
        self.assertEqual(self.compare(SNAPSHOT, SNAPSHOT).returncode, 0)

    def test_one_new_item_of_each_kind_is_a_change(self):
        for line in ('root-disk C:\\wootc\\disks\\root.disk', 'bundle C:\\wootc\\bundle\\bundle.json',
                     'bundle C:\\wootc\\bundle', 'esp EFI\\wootc\\grub.cfg ' + 'b' * 64,
                     'firmware bootsequence            {1}', 'bootmgr bootsequence             {1}',
                     # A second entry repeats lines that are there already.
                     'firmware timeout                 0'):
            with self.subTest(line=line):
                result = self.compare(SNAPSHOT, self.add(line))
                self.assertEqual(result.returncode, 3)
                self.assertIn('+ ' + line, result.stdout)

    def test_a_removed_or_rewritten_item_is_a_change(self):
        self.assertEqual(self.compare(self.add('esp EFI\\x -'), SNAPSHOT).returncode, 3)
        self.assertEqual(self.compare(SNAPSHOT, SNAPSHOT.replace('a' * 64, 'c' * 64)).returncode, 3)

    def test_an_incomplete_snapshot_proves_nothing(self):
        for broken in ('', SNAPSHOT.replace('snapshot-complete', ''), SNAPSHOT.replace('snapshot-begin', ''),
                       '\n'.join(l for l in SNAPSHOT.splitlines() if not l.startswith('esp ')),
                       '\n'.join(l for l in SNAPSHOT.splitlines() if not l.startswith('firmware ')),
                       '\n'.join(l for l in SNAPSHOT.splitlines() if not l.startswith('bootmgr '))):
            self.assertEqual(self.compare(broken, broken).returncode, 4, broken)
            self.assertEqual(self.compare(SNAPSHOT, broken).returncode, 4, broken)

    def test_the_guest_script_reads_each_place(self):
        text = self.bash('engine_install_snapshot_ps').stdout
        for part in ('root.disk', '\\wootc\\bundle', 'bcdedit /enum firmware', 'bcdedit /enum "{bootmgr}"',
                     'mountvol', 'snapshot-complete'):
            self.assertIn(part, text)


class StagedTests(LibTestCase):
    DIGEST = 'sha256:' + 'd' * 64

    def check(self, kind, text, *args):
        path = self.dir / 'file'
        path.write_text(text)
        return subprocess.run(['python3', str(CHECK), kind, str(path), *args], text=True, capture_output=True).returncode

    def test_the_bundle_names_the_image_the_digest_and_the_signer(self):
        good = dict(image=IMAGE, digest=self.DIGEST, signedBy=OWNER)
        self.assertEqual(self.check('bundle', json.dumps(good), IMAGE, OWNER), 0)
        for change in (dict(image=UNSIGNED), dict(digest='latest'), dict(digest=''), dict(signedBy=''), dict(signedBy=OTHER)):
            self.assertEqual(self.check('bundle', json.dumps({**good, **change}), IMAGE, OWNER), 3, change)
        self.assertEqual(self.check('bundle', '', IMAGE, OWNER), 3)

    def test_every_deployer_entry_requires_the_bundle(self):
        entry = f'    linux /EFI/wootc/deployer-vmlinuz wootc.image={IMAGE} console=ttyS0%s quiet\n'
        good = entry % ' wootc.require_bundle=1'
        self.assertEqual(self.check('cmdline', good + good, IMAGE), 0)
        self.assertEqual(self.check('cmdline', good + entry % '', IMAGE), 3)
        self.assertEqual(self.check('cmdline', entry % ' wootc.require_bundle=10', IMAGE), 3)
        self.assertEqual(self.check('cmdline', '# wootc.require_bundle=1\n', IMAGE), 3)
        self.assertEqual(self.check('cmdline', good.replace(IMAGE, UNSIGNED), IMAGE), 3)
        self.assertEqual(self.check('cmdline', '', IMAGE), 3)

    def test_the_one_shot_names_the_recorded_entry(self):
        guid = '{01234567-89ab-cdef-0123-456789abcdef}'
        good = f'entry={guid}\r\nbootsequence            {guid.upper()}\r\ntimeout                 0\r\n'
        self.assertEqual(self.check('one-shot', good), 0)
        self.assertEqual(self.check('one-shot', good.replace('bootsequence', 'displayorder')), 3)
        self.assertEqual(self.check('one-shot', good.replace(guid.upper(), '{bootmgr}')), 3)
        self.assertEqual(self.check('one-shot', good.replace(f'entry={guid}', 'entry=')), 3)


class PictureTests(LibTestCase):
    """engine_install_picture: the run says whether the capture exists."""

    def picture(self, kind):
        result = self.bash('engine_install_picture engine-install-installed', PICTURE=kind)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result.stdout

    def test_a_png_or_the_ppm_fallback_is_a_result(self):
        for kind in ('png', 'ppm'):
            with self.subTest(kind=kind):
                out = self.picture(kind)
                self.assertEqual(out.count('PRODUCT_PASS engine-install-installed-picture'), 1, out)
                self.assertNotIn('FAIL', out.replace('PRODUCT_PASS', ''))

    def test_no_picture_an_empty_file_or_another_format_is_a_failure(self):
        for kind in ('none', 'torn', 'text'):
            with self.subTest(kind=kind):
                out = self.picture(kind)
                self.assertRegex(out, r'(?m)^INFRA_FAIL .*engine-install-installed')
                self.assertNotIn('PRODUCT_PASS', out)

    def test_every_picture_is_a_required_and_known_result(self):
        result = self.bash('echo "$ENGINE_INSTALL_RESULTS"')
        required = result.stdout.strip().split(',')
        for name in PICTURES:
            self.assertIn(name, required)
        sys.path.insert(0, str(E2E / 'lib'))
        try:
            import results
        finally:
            sys.path.remove(str(E2E / 'lib'))
        self.assertTrue(set(required) <= results.OPTIONAL, set(required) - results.OPTIONAL)

    def test_the_runner_takes_the_picture_of_the_first_linux_start(self):
        source = RUNNER.read_text()
        self.assertIn('engine_install_picture engine-install-first-linux-start', source)
        self.assertNotIn('vm_screendump engine-install-', source)


class EvidenceTests(LibTestCase):
    """What the lane keeps for the small artifact, and the display it keeps awake."""

    def test_the_command_line_is_kept_once_and_without_the_password(self):
        result = self.bash('''
qga_powershell() { case "$1" in *schtasks\\ /Create*) echo engine-run-started: case ;; *.rc*) echo rc=0 ;; esac; }
qga_read() { :; }
engine_install_run case 60 wootc-engine.exe install --image "$IMAGE" --password wootc-e2e-pass
''')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual((self.dir / 'engine-install/case.args.txt').read_text().strip(),
                         f'wootc-engine.exe install --image {IMAGE} --password (removed)')

    def test_the_state_is_written_without_the_password(self):
        result = self.bash('''
qga_read() { echo '{"error":"bad wootc-e2e-pass"}'; }
engine_install_read_state "$ARTIFACT_DIR/x.state.json"
''')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        text = (self.dir / 'x.state.json').read_text()
        self.assertNotIn(PASSWORD, text)
        self.assertIn('(removed)', text)

    def test_a_sleeping_display_is_woken_before_the_picture(self):
        result = self.bash('''
demo_sendkeys() { echo "KEYS $*"; }
vm_screendump() { echo SHOT; printf '\\211PNG\\r\\n\\032\\nx' > "$ARTIFACT_DIR/$1.png"; }
engine_install_picture engine-install-installed
''')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertRegex(result.stdout, r'KEYS shift\nSHOT\n')
        self.assertIn('PRODUCT_PASS engine-install-installed-picture', result.stdout)

    def test_the_guest_is_told_to_keep_the_display_and_the_pc_awake(self):
        result = self.bash('''
gui_phase1_files_ps() { :; }
qga_powershell() { printf '%s\\n' "$1" > "$ARTIFACT_DIR/script"; echo engine-install-staged; }
engine_install_stage
''')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        script = (self.dir / 'script').read_text()
        self.assertIn('powercfg.exe /change monitor-timeout-ac 0', script)
        self.assertIn('powercfg.exe /change standby-timeout-ac 0', script)

    def test_a_successful_install_keeps_its_state(self):
        result = self.bash('''
engine_install_read_state() { echo "STATE $(basename "$1")"; }
qga_powershell() { echo state-removed; }
engine_install_run() { ENGINE_INSTALL_RC=0; }
engine_install_picture() { :; }
engine_install_staged_evidence() { :; }
engine_install_check() { :; }
engine_install_right_signer
''')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('STATE install.state.json', result.stdout)


class LaneTests(LibTestCase):
    """engine_install_arm against a stub guest: the order and the verdicts."""
    GUEST = r'''
engine_install_package_check() { product_pass engine-install-package x; }
engine_install_stage() { echo STAGED; }
engine_install_snapshot() { printf '%s\n' "$SNAPSHOT" > "$1"; if [ "${CHANGED:-}" = "$(basename "$1")" ]; then sed -i 's/^snapshot-complete/root-disk C:\\new\n&/' "$1"; fi; }
engine_install_run() {
    local name="$1" dir="$ARTIFACT_DIR/engine-install"; shift 2; mkdir -p "$dir"
    echo "RUN $name $*"
    ENGINE_INSTALL_RC=1
    case "$name" in
        other-signer-check|unsigned-check) printf '{"event":"error","kind":"%s","reason":"%s","message":"m-%s"}\n' "${KIND:-signature}" "${name%-check}" "${name%-check}" > "$dir/$name.out" ;;
        install) ENGINE_INSTALL_RC="${INSTALL_RC:-0}" ;;
    esac
}
engine_install_read_state() { printf '{"state":"failed","error":"x m-%s"}' "$(basename "$1" .state.json)" > "$1"; }
engine_install_staged_evidence() { local d="$1"
    printf '{"image":"%s","digest":"sha256:%064d","signedBy":"%s"}' "$IMAGE_REF" 0 "${SIGNED_BY-hanthor/bst-template-test}" > "$d/bundle.json"
    printf 'linux /k wootc.image=%s wootc.require_bundle=1\n' "$IMAGE_REF" > "$d/grub.cfg"
    printf 'entry={1}\nbootsequence {1}\n' > "$d/one-shot.txt"; }
migration_seed_wifi() { echo "WIFI $1"; }; migration_record_windows_handoff() { echo "HANDOFF $1"; }
engine_install_restart() { echo RESTART; }
gui_wait_handover() { echo "HANDOVER $1"; WOOTC_GUI_HANDOVER_OBSERVATION=linux; }
MIGRATION_EXPECTED="$ARTIFACT_DIR/expected"; echo '#runId=run-1' > "$MIGRATION_EXPECTED"
if engine_install_arm; then echo ARMED; else echo STOPPED; fi
'''

    def lane(self, **env):
        result = self.bash(self.GUEST, SNAPSHOT=SNAPSHOT.replace('\r', '').strip(), **env)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result.stdout

    def passes(self, out):
        return re.findall(r'^PRODUCT_PASS (\S+)$', out, re.M)

    def test_a_whole_run_records_every_result_and_joins_the_restart(self):
        out = self.lane()
        self.assertEqual(self.passes(out), RESULTS, out)
        self.assertNotIn('FAIL', out.replace('PRODUCT_PASS', ''))
        order = ['STAGED', 'RUN other-signer wootc-engine.exe', 'RUN other-signer-check tunaos-media-helper.exe check-image',
                 'RUN unsigned wootc-engine.exe', 'RUN unsigned-check tunaos-media-helper.exe check-image',
                 'RUN install wootc-engine.exe', 'WIFI C:', 'HANDOFF C:', 'RESTART', 'HANDOVER 600', 'ARMED']
        at = [out.index(item) for item in order]
        self.assertEqual(at, sorted(at), out)
        # The helper is asked with the same image and signer as the engine.
        self.assertIn(f'check-image --image {IMAGE} --signed-by {OTHER}\n', out)
        self.assertIn(f'check-image --image {UNSIGNED} --signed-by {OWNER}\n', out)
        self.assertNotIn('--signed-by', next(l for l in out.splitlines() if l.startswith('RUN install ')))
        self.assertIn('#windowsLook=0', (self.dir / 'expected').read_text())

    def test_a_change_after_a_refusal_stops_the_run(self):
        for name in ('other-signer', 'unsigned'):
            out = self.lane(CHANGED=f'{name}.after')
            self.assertIn('PRODUCT_FAIL', out)
            self.assertIn('STOPPED', out)
            self.assertNotIn(f'engine-install-{name}-unchanged', self.passes(out))
            self.assertNotIn('RUN install ', out)
            self.assertNotIn('RESTART', out)

    def test_a_network_error_is_an_infrastructure_failure(self):
        out = self.lane(KIND='network')
        self.assertIn('INFRA_FAIL', out)
        self.assertNotIn('PRODUCT_FAIL', out)
        self.assertNotIn('RUN install ', out)

    # The helper gives a network answer to its first $NETWORK checks of the
    # unsigned image, then $LATER. Snapshots and state removals are counted.
    FLAKY = r'''
engine_install_snapshot() { echo "SNAPSHOT $(basename "$1")"; printf '%s\n' "$SNAPSHOT" > "$1"; }
qga_powershell() { case "$1" in *Remove-Item*state.json*) echo x >> "$ARTIFACT_DIR/removed" ;; esac; }
engine_install_run() {
    local name="$1" dir="$ARTIFACT_DIR/engine-install" kind=signature reason=unsigned n; shift 2; mkdir -p "$dir"
    echo "RUN $name"
    ENGINE_INSTALL_RC=1
    case "$name" in
        other-signer-check) reason=other-signer ;;
        unsigned-check)
            echo x >> "$ARTIFACT_DIR/checks"; n=$(wc -l < "$ARTIFACT_DIR/checks")
            if [ "$n" -le "$NETWORK" ]; then kind=network; else reason="${LATER:-unsigned}"; fi ;;
        install) ENGINE_INSTALL_RC=0; return 0 ;;
        *) return 0 ;;
    esac
    printf '{"event":"error","kind":"%s","reason":"%s","message":"m-%s"}\n' "$kind" "$reason" "${name%-check}" > "$dir/$name.out"
}
'''

    def flaky(self, network, **env):
        body = self.GUEST.replace('if engine_install_arm', self.FLAKY + 'if engine_install_arm')
        result = self.bash(body, SNAPSHOT=SNAPSHOT.replace('\r', '').strip(), NETWORK=str(network), **env)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        out = result.stdout
        runs = [l for l in out.splitlines() if l in ('RUN unsigned', 'RUN unsigned-check')]
        attempts = len(runs) // 2
        self.assertEqual(runs, ['RUN unsigned', 'RUN unsigned-check'] * attempts, out)
        # One snapshot before the first attempt and one after the last one.
        self.assertEqual([l for l in out.splitlines() if l.startswith('SNAPSHOT unsigned.')],
                         ['SNAPSHOT unsigned.before', 'SNAPSHOT unsigned.after'], out)
        self.assertLess(out.index('SNAPSHOT unsigned.before'), out.index('RUN unsigned\n'))
        self.assertGreater(out.index('SNAPSHOT unsigned.after'), out.rindex('RUN unsigned-check'))
        # state.json is removed for each attempt, and before the right signer.
        removed = (self.dir / 'removed').read_text().split()
        self.assertGreaterEqual(len(removed), 1 + attempts)
        return out, attempts

    def test_an_unknown_answer_is_tried_again(self):
        out, attempts = self.flaky(1)
        self.assertEqual(attempts, 2, out)
        self.assertEqual(self.passes(out), RESULTS, out)
        self.assertNotIn('FAIL', out.replace('PRODUCT_PASS', ''))
        self.assertRegex(out, r'(?m)^WARN .*attempt 1 of 3.*network: ')
        self.assertIn('ARMED', out)

    def test_three_unknown_answers_fail(self):
        out, attempts = self.flaky(99)
        self.assertEqual(attempts, 3, out)
        failures = [l for l in out.splitlines() if 'FAIL' in l]
        self.assertEqual(len(failures), 1, out)
        self.assertRegex(failures[0], r'^INFRA_FAIL engine-install-unsigned: .*network: ')
        self.assertNotIn('engine-install-unsigned', self.passes(out))
        self.assertEqual(out.count('\nWARN '), 2, out)
        self.assertIn('STOPPED', out)
        self.assertNotIn('RUN install', out)

    def test_a_wrong_answer_is_not_tried_again(self):
        for network, expected in ((0, 1), (1, 2)):
            with self.subTest(network=network):
                (self.dir / 'checks').unlink(missing_ok=True)
                out, attempts = self.flaky(network, LATER='other-signer')
                self.assertEqual(attempts, expected, out)
                self.assertRegex(out, r'(?m)^PRODUCT_FAIL engine-install-unsigned: ')
                self.assertNotIn('INFRA_FAIL', out)
                self.assertIn('STOPPED', out)

    def test_a_failed_install_or_a_bundle_without_its_signer_is_not_restarted(self):
        for env in (dict(INSTALL_RC='1'), dict(SIGNED_BY='')):
            out = self.lane(**env)
            self.assertIn('PRODUCT_FAIL', out)
            self.assertIn('STOPPED', out)
            self.assertNotIn('RESTART', out)

    # A guest whose install fails: the harness's own reads of state.json and
    # install.err. C:\\wootc\\state.json is the file "$ARTIFACT_DIR/guest-state".
    FAILED_INSTALL = r'''
engine_install_read_state() { qga_read 'C:\wootc\state.json' > "$1" 2>/dev/null || : > "$1"; }
qga_read() { cat "$ARTIFACT_DIR/guest-state"; }
qga_powershell() {
    case "$1" in *Remove-Item*state.json*) [ -z "${REMOVE_FAILS:-}" ] || return 1; rm -f "$ARTIFACT_DIR/guest-state"; echo state-removed ;; esac
}
engine_install_run() {
    mkdir -p "$ARTIFACT_DIR/engine-install"
    printf '%s' "$ERR" > "$ARTIFACT_DIR/engine-install/install.err"
    [ -z "${STATE:-}" ] || printf '%s' "$STATE" > "$ARTIFACT_DIR/guest-state"
    ENGINE_INSTALL_RC=1
}
printf '{"state":"failed","phase":"old","error":"stale refusal"}' > "$ARTIFACT_DIR/guest-state"
if engine_install_right_signer; then echo ARMED; else echo STOPPED; fi
'''

    def failed_install(self, state='', err='', **env):
        state = state if isinstance(state, str) else json.dumps(state)
        result = self.bash(self.FAILED_INSTALL, STATE=state, ERR=err, **env)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('STOPPED', result.stdout)
        failures = [l for l in result.stdout.splitlines() if 'FAIL' in l]
        self.assertEqual(len(failures), 1, result.stdout)
        self.assertRegex(failures[0], r'^PRODUCT_FAIL engine-install-armed: .*\bexited 1\b')
        self.assertNotIn('stale refusal', result.stdout)
        for path in (self.dir / 'engine-install').glob('*.state.json'):
            self.assertNotIn(PASSWORD, path.read_text())
        self.assertNotIn(PASSWORD, result.stdout + result.stderr)
        return failures[0]

    def test_a_failed_install_names_the_step_and_the_error_of_the_engine(self):
        line = self.failed_install({'state': 'failed', 'phase': 'Downloading X', 'error': 'read tcp:\r\nreset 100%'},
                                   err='other text\n')
        self.assertIn('Downloading X: read tcp: reset 100%', line)
        self.assertNotIn('other text', line)
        self.assertTrue((self.dir / 'engine-install/install.state.json').read_text())

    def test_a_failed_install_without_a_usable_state_shows_the_last_error_line(self):
        for state in ('', 'not json', '[]', {'state': 'armed', 'error': 'not this'}, {'state': 'failed'}):
            with self.subTest(state=state):
                line = self.failed_install(state, err='first\nthe last line\n\n  \n')
                self.assertIn('the last line', line)
                self.assertNotIn('first', line)
                self.assertNotIn('not this', line)

    def test_a_failed_install_without_any_reason_says_more_than_the_exit_code(self):
        self.assertRegex(self.failed_install(), r'exited 1\b.*\w')

    def test_a_state_that_could_not_be_removed_is_not_the_reason(self):
        self.assertIn('the last line', self.failed_install(err='the last line', REMOVE_FAILS='1'))

    def test_the_reason_holds_no_password_and_is_short(self):
        # The password is across the cut: it must be removed before the cut.
        for lead in (0, 590, 595, 5000):
            line = self.failed_install({'state': 'failed', 'phase': '', 'error': 'x' * lead + PASSWORD + 'y' * 900})
            self.assertNotIn('wootc-e2e-', line.replace(IMAGE, ''))
            self.assertLess(len(line), 800)
        self.failed_install(err=f'bad --password {PASSWORD}')

    # One level lower: the lane's own guest scripts, answered by a stub agent.
    AGENT = r'''
qga_powershell() {
    printf '%s\n' "$1" >> "$ARTIFACT_DIR/guest-scripts"
    case "$1" in
        *engine-package:*) echo 'engine-package: C:\bundle' ;;
        *engine-install-staged*) echo engine-install-staged ;;
        *snapshot-begin*) printf '%s\n' "$SNAPSHOT" ;;
        *engine-run-started:*) printf '%s\n' "$1" | sed -n 's/^Write-Output "\(engine-run-started: .*\)"$/\1/p' ;;
        *install.rc*) echo rc=0 ;;
        *.rc*) echo rc=1 ;;
        *grub.cfg*) printf 'linux /k wootc.image=%s wootc.require_bundle=1\n' "$IMAGE_REF" ;;
        *bcd-guid.txt*) printf 'entry={1}\nbootsequence {1}\n' ;;
        *windows-restart-requested*) echo windows-restart-requested ;;
    esac
}
qga_read() {
    case "$1" in
        *state.json) echo '{"state":"failed","error":"x m"}' ;;
        *bundle.json) printf '{"image":"%s","digest":"sha256:%064d","signedBy":"%s"}' "$IMAGE_REF" 0 "$ENGINE_INSTALL_OWNER" ;;
        *other-signer-check.out) echo '{"event":"error","kind":"signature","reason":"other-signer","message":"m"}' ;;
        *unsigned-check.out) echo '{"event":"error","kind":"signature","reason":"unsigned","message":"m"}' ;;
    esac
}
migration_seed_wifi() { :; }; migration_record_windows_handoff() { :; }
gui_wait_handover() { WOOTC_GUI_HANDOVER_OBSERVATION=linux; }
MIGRATION_EXPECTED="$ARTIFACT_DIR/expected"
engine_install_arm
'''

    def test_the_guest_gets_the_boot_files_and_the_beta_channel_but_no_shell(self):
        result = self.bash(runner_function('gui_phase1_files_ps') + self.AGENT,
                           SNAPSHOT=SNAPSHOT.replace('\r', '').strip())
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.passes(result.stdout), RESULTS, result.stdout)
        scripts = (self.dir / 'guest-scripts').read_text()
        self.assertEqual(re.findall(r'<NUL "\$bundle\\(\S+)" (\S+)', scripts), [
            ('wootc-engine.exe', 'install'), ('tunaos-media-helper.exe', 'check-image'),
            ('wootc-engine.exe', 'install'), ('tunaos-media-helper.exe', 'check-image'),
            ('wootc-engine.exe', 'install')])
        self.assertIn('"deployer-vmlinuz"', scripts)
        self.assertRegex(scripts, r'Set-Content -LiteralPath C:\\wootc\\channel\.txt -Value "?beta')
        self.assertNotIn('Wootc.Shell.exe', scripts)
        self.assertNotIn('e2e-drive.json', scripts)


class RunnerTests(LibTestCase):
    """The two places where run-e2e.sh leaves the path of the app window."""
    ARM = r'''
SCRIPT_DIR="$ARTIFACT_DIR"; mkdir -p "$SCRIPT_DIR/wootc-files"; : > "$SCRIPT_DIR/wootc-files/wootc.exe"
STANDARD_USER=false; GUI_ACCOUNT_RESTART=false
seed_user_data() { :; }; mark_phase() { :; }; gui_settle_pending_servicing() { :; }; gui_prepare_account() { :; }
gui_wait_interactive_session() { echo SESSION; }; gui_bitlocker_prepare_storage() { :; }
gui_native_stage_package() { echo "PACKAGE"; return "${PACKAGE_RC:-0}"; }
engine_install_arm() { echo LANE; return "${LANE_RC:-0}"; }
capture_vm_diagnostics() { echo DIAGNOSTICS; }
native_proof_enabled() { return 1; }; native_proof_prepare() { :; }
gui_storage_stage_ps() { :; }; gui_launcher_ps() { :; }
# The app's path ends at its first guest script, which is kept.
qga_powershell() { printf '%s\n' "$1" > "$ARTIFACT_DIR/shell-script"; return 1; }
'''

    def arm(self, engine, **env):
        body = (runner_function('gui_phase1_files_ps')
                + runner_function('gui_install_arm', '\nif [ "$GUI_INSTALL" = true ]; then').rsplit('\nif ', 1)[0])
        result = self.bash(self.ARM + body + '\ngui_install_arm\necho JOINED', ENGINE_INSTALL=engine, **env)
        seen = [l for l in result.stdout.splitlines() if l.isupper() and ' ' not in l]
        return result.returncode, seen, result.stdout + result.stderr

    def test_the_lane_leaves_before_any_shell_launch(self):
        code, seen, output = self.arm('true')
        self.assertEqual((code, seen), (0, ['SESSION', 'PACKAGE', 'LANE', 'JOINED']), output)
        self.assertFalse((self.dir / 'shell-script').exists())

    def test_a_failed_step_ends_the_run(self):
        code, seen, output = self.arm('true', PACKAGE_RC='1')
        self.assertEqual((code, seen), (1, ['SESSION', 'PACKAGE', 'DIAGNOSTICS']), output)
        code, seen, output = self.arm('true', LANE_RC='1')
        self.assertEqual((code, seen), (1, ['SESSION', 'PACKAGE', 'LANE', 'DIAGNOSTICS']), output)

    def test_the_gui_lane_still_stages_the_files_and_launches_the_shell(self):
        code, seen, output = self.arm('false')
        self.assertEqual((code, seen), (1, ['SESSION', 'PACKAGE']), output)
        script = (self.dir / 'shell-script').read_text()
        self.assertIn('"deployer-vmlinuz"', script)
        self.assertIn('Wootc.Shell.exe', script)
        # Only the engine-install lane changes the channel.
        self.assertNotIn('channel.txt', script)

    def summary(self, engine, frontend='native', proof='1'):
        result = self.bash('''
capture_vm_diagnostics() { echo DIAGNOSTICS; }
native_proof_enabled() { return "$PROOF_RC"; }
native_proof_capture_return() { echo PROOF; }
native_summary_capture() { echo NATIVE; }
verify_oem_native_summary() { echo OEM; }
GUI_FRONTEND="$FRONTEND"
''' + runner_function('first_boot_summary_check') + 'first_boot_summary_check',
                           ENGINE_INSTALL=engine, FRONTEND=frontend, PROOF_RC=proof)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return [l for l in result.stdout.splitlines() if l.isupper() and ' ' not in l]

    def handoff(self, gui, engine, readable='true'):
        """The Phase 2 step's check of the deployer: which handoff it asks for."""
        source = RUNNER.read_text()
        start = source.index('_deployer_started="$ARTIFACT_DIR/')
        block = source[start:source.index('\n_disk_path=', start)]
        result = self.bash('''
_phase2_root=C:
qga_read() { case "$1" in *e2e-setup-complete.txt) echo "$RUN_ID" ;; *) "$READABLE" ;; esac; }
capture_vm_diagnostics() { :; }
wootc_layer_oem() { echo "OEM <$1>"; }
wootc_layer_deployer() { echo "ROUTE $1 <$2>"; }
wootc_layer_failure() { echo "LAYER_FAILURE $*"; }
''' + f'GUI_INSTALL={gui}\n' + block, ENGINE_INSTALL=engine, READABLE=readable)
        return result.returncode, result.stdout.splitlines()

    def test_the_lane_asks_for_its_own_handoff_and_the_others_keep_theirs(self):
        self.assertEqual(self.handoff('true', 'true'), (0, ['ROUTE engine <>']))
        self.assertEqual(self.handoff('true', 'false'), (0, ['ROUTE gui <>']))
        self.assertEqual(self.handoff('false', 'false'), (0, ['OEM <run-1>', 'ROUTE oem <run-1>']))

    def test_unreadable_deployer_records_are_named_once(self):
        code, lines = self.handoff('true', 'true', readable='false')
        self.assertEqual(code, 1)
        self.assertEqual([line.split()[0] for line in lines], ['LAYER_FAILURE'])

    def test_no_shell_is_opened_after_the_return_either(self):
        self.assertEqual(self.summary('true'), [])

    def test_the_other_lanes_observe_the_summary_as_before(self):
        self.assertEqual(self.summary('false'), ['NATIVE'])
        self.assertEqual(self.summary('false', proof='0'), ['PROOF'])
        self.assertEqual(self.summary('false', frontend='none'), ['OEM'])


class RequiredResultTests(unittest.TestCase):
    def required(self):
        source = RUNNER.read_text()
        start = source.index('RESULT_REQUIRED=""')
        block = source[start:source.index('wootc_result_init "$WOOTC_RESULT_LEDGER"', start)]
        env = dict(GUI_INSTALL='true', RECOVERY_CHECK='false', RESULT_SCENARIO='full-cycle', GUI_FRONTEND='native',
                   NATIVE_UNELEVATED='1', MSIX_PACKAGE='false', STANDARD_USER='false', REPLACE_WINDOWS='false',
                   REMOVE_WINDOWS='false', WINDOWS_STYLE='on', LUKS_INSTALL='false')

        def run(engine):
            script = f"source '{LIB}'\n{block}\necho \"$RESULT_REQUIRED\""
            result = subprocess.run(['bash', '-euc', script], text=True, capture_output=True,
                                    env=clean_env(ENGINE_INSTALL=engine, **env))
            self.assertEqual(result.returncode, 0, result.stderr)
            return result.stdout.strip().split(',')
        return run

    def test_the_lane_requires_each_result_and_no_shell_result(self):
        self.assertEqual(sorted(self.required()('true')),
                         sorted(REQUIRED))

    def test_the_gui_lane_requires_what_it_did_before(self):
        self.assertEqual(self.required()('false'),
                         ['gui-install', 'native-shell', 'native-shell-unelevated', 'native-engine-elevated'])

    def test_a_run_that_skips_one_is_red(self):
        backend = E2E / 'lib/results.py'
        core = ['deployed', 'linux-root', 'linux-proof', 'user-data', 'windows-return', 'healthy']
        for skipped in [None, *REQUIRED]:
            with tempfile.TemporaryDirectory() as tmp:
                ledger, legacy = Path(tmp) / 'l', Path(tmp) / 'legacy'
                legacy.write_text('')

                def call(*args):
                    return subprocess.run(['python3', str(backend), *args], text=True, capture_output=True)
                self.assertEqual(call('init', str(ledger), 'r', '--required', ','.join(REQUIRED)).returncode, 0)
                for name in core + REQUIRED:
                    if name != skipped:
                        call('record', str(ledger), 'r', '--kind', 'assertion', '--domain', 'product', '--assertion', name)
                done = call('finish', str(ledger), 'r', '--legacy', str(legacy))
                self.assertEqual(done.returncode == 0, skipped is None, (skipped, done.stdout, done.stderr))


class MigrationExpectationTests(unittest.TestCase):
    def manifest(self, frontend):
        return subprocess.run(['python3', str(DIRECTIVE), '--manifest', frontend], text=True,
                              capture_output=True, check=True, env=clean_env()).stdout.splitlines()

    def test_the_command_line_brings_no_look_and_no_apps(self):
        native = dict(l.split('=', 1) for l in self.manifest('native'))
        engine = dict(l.split('=', 1) for l in self.manifest('engine'))
        self.assertEqual(engine['#windowsLook'], '0')
        self.assertEqual(engine['#flatpaksSelected'], '')
        # Every app the seed registers must then be absent.
        self.assertEqual(set(engine['#flatpaksDeselected'].split(',')),
                         set((native['#flatpaksSelected'] + ',' + native['#flatpaksDeselected']).split(',')))


class WorkflowTests(unittest.TestCase):
    HOSTED = (WORKFLOWS / 'windows-e2e-hosted.yml').read_text()
    NIGHTLY = (WORKFLOWS / 'windows-e2e-nightly.yml').read_text()

    def flags(self, value):
        """The flags that the hosted workflow gives run-e2e.sh for this input."""
        lines = [l.strip() for l in self.HOSTED.splitlines() if 'FLAGS' in l and 'run-e2e.sh' not in l]
        script = re.sub(r'\$\{\{\s*inputs\.(\w+)\s*\}\}',
                        lambda m: value if m[1] == 'engine_install' else 'false', '\n'.join(lines))
        result = subprocess.run(['bash', '-c', script + '\nprintf "%s\\n" "${FLAGS[@]}"'], text=True,
                                capture_output=True, env=clean_env())
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.split()

    def test_the_input_reaches_the_flag(self):
        self.assertEqual(self.flags('true'), ['--engine-install'])
        self.assertEqual(self.flags('false'), [])
        # Of the schedules, only the Saturday one takes this lane.
        self.assertIn("engine_install: ${{ github.event.inputs.engine_install == 'true' "
                      "|| github.event.schedule == '13 10 * * 6' }}", self.NIGHTLY)

    def test_the_lane_has_a_small_artifact_of_redacted_text(self):
        steps = re.split(r'\n      - ', self.HOSTED)
        names = [s.splitlines()[0] for s in steps]
        at = names.index('name: Upload engine-install evidence')
        self.assertGreater(at, names.index('name: Sanitize diagnostic text before publication'))
        step = steps[at]
        self.assertIn("if: always() && inputs.engine_install && steps.safe_logs.outcome == 'success'", step)
        self.assertIn('name: engine-install-', step)
        paths = re.findall(r'^ +(/tmp/evidence/\S+)$', step, re.M)
        self.assertEqual(sorted(paths), sorted(
            ['/tmp/evidence/run-e2e.current'] + [f'/tmp/evidence/*/engine-install/{n}'
             for n in ('*.out', '*.err', '*.timeout.txt')]
            + [f'/tmp/evidence/*/engine-install-*.{n}' for n in ('png', 'ppm')]
            + ['/tmp/evidence/*/results.jsonl', '/tmp/evidence/deployer.log', '/tmp/evidence/*/deployer.log',
               '/tmp/evidence/*/installed-linux-boot-check.json', '/tmp/evidence/*/installed-linux-boot.json']
            + [f'/tmp/evidence/*/engine-install/{n}' for n in ('*.args.txt', '*.state.json', 'bundle.json', 'grub.cfg', 'one-shot.txt')]))
        # A lane that kept nothing must not look like a green upload.
        self.assertIn('if-no-files-found: error', step)

    def test_the_input_is_off_by_default(self):
        for name, text in (('hosted', self.HOSTED), ('nightly', self.NIGHTLY)):
            with self.subTest(workflow=name):
                declared = re.findall(r'^ +engine_install: \{(.*)\}$', text, re.M)
                self.assertEqual(len(declared), 1)
                self.assertRegex(declared[0], r'\btype: boolean\b')
                self.assertRegex(declared[0], r'\bdefault: false\b')

    def test_the_lint_job_checks_the_new_file(self):
        self.assertIn('tests/e2e/lib/engine-install.sh', (WORKFLOWS / 'windows-ci.yml').read_text())


if __name__ == '__main__':
    unittest.main()
