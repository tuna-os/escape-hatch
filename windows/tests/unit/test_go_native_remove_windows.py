#!/usr/bin/env python3
"""Stage 4 of "Replace Windows" (#35) in the Linux app (wootc-go-native-gui).

The dialog follows #35 decision 2 and #949: one AdwAlertDialog that itemises
what is lost and what is copied, with the destructive button off until the
person ticks both acknowledgements (loss, and backup or no backup). These tests run the app's engine wrapper against a fake
`wootc-graduate` and check the dialog wiring without a display.

Run: python3 tests/unit/test_go_native_remove_windows.py
"""
import importlib.machinery
import importlib.util
import json
from pathlib import Path
import re
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
GUI = ROOT / 'payload/migration/wootc-go-native-gui'
loader = importlib.machinery.SourceFileLoader('gonative', str(GUI))
spec = importlib.util.spec_from_loader('gonative', loader)
gui = importlib.util.module_from_spec(spec)
loader.exec_module(gui)


class FakeEngine:
    def __init__(self, test):
        self.dir = Path(tempfile.mkdtemp())
        test.addCleanup(lambda: __import__('shutil').rmtree(self.dir, ignore_errors=True))
        self.bin = self.dir / 'wootc-graduate'
        self.log = self.dir / 'calls'

    def script(self, status_json='{}', run_exit=0, stderr=''):
        self.bin.write_text('#!/bin/sh\nprintf "%s\\n" "$*" >> "' + str(self.log) + '"\n'
                            'case "$2" in\n'
                            '  status) printf \'%s\\n\' \'' + status_json + '\' ;;\n'
                            '  run) echo "' + stderr + '" >&2; exit ' + str(run_exit) + ' ;;\n'
                            'esac\n')
        self.bin.chmod(0o755)
        return str(self.bin)


class RemoveWindowsTests(unittest.TestCase):
    def test_status_is_read_from_the_engine(self):
        fake = FakeEngine(self)
        eng = gui.GoNativeEngine(pkexec=False)
        status = {'offered': True, 'stage': '', 'reasons': [], 'bridged': ['/var/home/alice/Documents']}
        self.assertEqual(eng.remove_windows_status(fake.script(json.dumps(status))), status)
        self.assertIsNone(eng.remove_windows_status(str(fake.dir / 'absent')))
        self.assertIsNone(eng.remove_windows_status(fake.script('not json')))

    def test_without_root_the_published_offer_is_the_status(self):
        # The engine needs root to read the disk; the boot service publishes
        # the offer for the session (#231).
        fake = FakeEngine(self)
        eng = gui.GoNativeEngine(pkexec=False)
        failing = fake.dir / 'graduate-no-root'
        failing.write_text('#!/bin/sh\necho "permission denied" >&2\nexit 1\n')
        failing.chmod(0o755)
        offer = fake.dir / 'offer.json'
        offer.write_text(json.dumps({'offered': True, 'stage': '', 'bridged': ['/var/home/alice/Music']}))
        status = eng.remove_windows_status(str(failing), offer=str(offer))
        self.assertTrue(status['offered'])
        self.assertEqual(status['bridged'], ['/var/home/alice/Music'])
        self.assertTrue(gui.wants_remove_windows_dialog(status))
        offer.write_text(json.dumps({'offered': False, 'stage': 'done'}))
        status = eng.remove_windows_status(str(failing), offer=str(offer))
        self.assertFalse(status['offered'])
        self.assertFalse(gui.wants_remove_windows_dialog(status))
        self.assertIsNone(eng.remove_windows_status(str(failing), offer=str(fake.dir / 'absent.json')))

    def test_the_login_notice_opens_the_dialog(self):
        self.assertFalse(gui.wants_remove_windows_dialog(None))
        self.assertFalse(gui.wants_remove_windows_dialog({'offered': True, 'stage': 'confirmed'}))
        src = GUI.read_text()
        body = src[src.index('def do_activate'):]
        self.assertIn('win.confirm_remove_windows(rw)', body)
        self.assertIn('"--remove-windows" in sys.argv', src)

    def test_run_confirms_and_asks_for_restarts(self):
        fake = FakeEngine(self)
        eng = gui.GoNativeEngine(pkexec=False)
        self.assertTrue(eng.remove_windows(fake.script(run_exit=10)))
        self.assertIn('remove-windows run --confirm --reboot', fake.log.read_text())
        self.assertFalse(eng.remove_windows(fake.script(run_exit=0)))
        with self.assertRaises(RuntimeError) as refused:
            eng.remove_windows(fake.script(run_exit=3, stderr='remove-windows: refused: C: is in use'))
        self.assertIn('C: is in use', str(refused.exception))
        # A busy folder reaches the person as the plain sentence alone.
        busy = 'the refusal for the person'
        with self.assertRaises(RuntimeError) as held:
            eng.remove_windows(fake.script(run_exit=3, stderr='remove-windows: refused: ' + busy))
        self.assertEqual(str(held.exception), busy)
        with self.assertRaises(RuntimeError) as failed:
            eng.remove_windows(fake.script(run_exit=1, stderr='remove-windows: copy Music of alice: boom'))
        self.assertIn('copy Music of alice', str(failed.exception))

    def test_the_dialog_itemises_the_loss_and_names_the_copied_folders(self):
        text = gui.remove_windows_text({'bridged': ['/var/home/alice/Documents', '/home/bob/Pictures']})
        self.assertEqual(text['copied'], ['Documents (alice)', 'Pictures (bob)'])
        # Windows, programs, settings and accounts, the way back, other files.
        self.assertEqual(len(text['lost']), 5)
        self.assertEqual(len(set(text['lost'])), 5)
        for item in text['lost'] + text['copied']:
            self.assertIn(item, text['body'])
        for key in ('heading', 'remove'):
            self.assertTrue(text[key])

    def test_the_dialog_claims_no_copy_the_engine_does_not_make(self):
        # The engine copies only the six user folders of a Linux home.
        others = ['/var/mnt/windows', '/var/home/alice/Games', '/srv/Documents',
                  '/var/home/alice/old/Music']
        for status in ({}, {'bridged': None}, {'bridged': []}, {'bridged': others}):
            text = gui.remove_windows_text(status)
            self.assertEqual(text['copied'], [], status)
            self.assertEqual(len(text['lost']), 5)
            for name in ('Games', 'Music', '/var/mnt/windows'):
                self.assertNotIn(name, text['body'])

    def test_both_acknowledgements_are_needed(self):
        text = gui.remove_windows_text({})
        self.assertEqual(len(set(text['acknowledgements'])), 2)
        self.assertTrue(gui.remove_windows_ready([True, True]))
        for ticked in ([], [True], [True, False], [False, True], [False, False]):
            self.assertFalse(gui.remove_windows_ready(ticked), ticked)

    def test_progress_line_only_for_a_started_removal(self):
        self.assertIsNone(gui.remove_windows_progress(None))
        self.assertIsNone(gui.remove_windows_progress({'stage': ''}))
        self.assertTrue(gui.remove_windows_progress({'stage': 'var-armed'}))
        self.assertNotEqual(gui.remove_windows_progress({'stage': 'done'}),
                            gui.remove_windows_progress({'stage': 'var-armed'}))

    def test_the_destructive_button_waits_for_both_acknowledgements(self):
        src = GUI.read_text()
        body = src[src.index('def confirm_remove_windows'):src.index('def run_remove_windows')]
        self.assertIn('Adw.AlertDialog(', body)
        self.assertIn('set_response_appearance("remove", Adw.ResponseAppearance.DESTRUCTIVE)', body)
        self.assertIn('set_response_enabled("remove", False)', body)
        self.assertIn('text["acknowledgements"]', body)
        self.assertRegex(body, r'set_response_enabled\("remove", ready\(\)\)')
        self.assertRegex(body, r'r == "remove" and ready\(\)')
        self.assertIn('remove_windows_ready(', body)
        self.assertIn('set_close_response("cancel")', body)
        self.assertIsNone(re.search(r'Entry\(|hold', body), 'no typed word and no hold-to-confirm')

    def test_polkit_runs_only_the_installed_engine(self):
        policy = (ROOT / 'payload/migration/org.tunaos.wootc.policy').read_text()
        action = policy[policy.index('org.tunaos.wootc.remove-windows'):]
        action = action[:action.index('</action>')]
        self.assertIn('/var/usrlocal/bin/wootc-graduate', action)
        self.assertIn('<allow_active>auth_admin</allow_active>', action)


if __name__ == '__main__':
    unittest.main()
