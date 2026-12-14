#!/usr/bin/env python3
"""The login notice for "Remove Windows" (#231).

wootc-remove-windows-notice reads the offer that wootc-remove-windows.service
publishes at boot, and shows one notification per login while the offer
stands. It stops after two "Not now" answers and when the offer goes. These
tests run the decision, the "Not now" count and the --check mode the E2E
uses, with no session bus.

Run: python3 tests/unit/test_remove_windows_notice.py
"""
import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
NOTICE = ROOT / 'payload/migration/wootc-remove-windows-notice'
loader = importlib.machinery.SourceFileLoader('rwnotice', str(NOTICE))
spec = importlib.util.spec_from_loader('rwnotice', loader)
notice = importlib.util.module_from_spec(spec)
loader.exec_module(notice)

OFFERED = {'offered': True, 'stage': ''}


class DecisionTests(unittest.TestCase):
    def test_due_only_while_offered(self):
        self.assertTrue(notice.decide(OFFERED, {})[0])
        self.assertFalse(notice.decide({}, {})[0])
        self.assertFalse(notice.decide({'offered': False, 'stage': ''}, {})[0])
        self.assertFalse(notice.decide({'offered': 'yes'}, {})[0])

    def test_never_after_the_removal_started_or_finished(self):
        self.assertFalse(notice.decide({'offered': True, 'stage': 'confirmed'}, {})[0])
        self.assertFalse(notice.decide({'offered': False, 'stage': 'done'}, {})[0])

    def test_stops_after_two_not_now(self):
        self.assertTrue(notice.decide(OFFERED, {'notNow': 1})[0])
        self.assertFalse(notice.decide(OFFERED, {'notNow': 2})[0])
        self.assertFalse(notice.decide(OFFERED, {'notNow': 'x'})[0])

    def test_only_an_administrator_is_told(self):
        self.assertFalse(notice.decide(OFFERED, {}, admin=False)[0])
        self.assertTrue(notice.is_admin({'wheel'}))
        self.assertTrue(notice.is_admin({'sudo', 'users'}))
        self.assertFalse(notice.is_admin({'users'}))


class WaitTests(unittest.TestCase):
    """#231: AC power or the day of waiting can arrive after login. The
    offer timer publishes the offer again, and the notice started at login
    waits for it instead of exiting, so it can show in the same session."""

    def run_wait(self, offers, state=None, admin=True):
        offers = list(offers)
        sleeps = []

        def read_offer():
            return offers.pop(0) if len(offers) > 1 else offers[0]

        due = notice.wait_until_due(read_offer, lambda: dict(state or {}), admin,
                                    sleep=sleeps.append, interval=60)
        return due, sleeps

    def test_shows_once_the_offer_comes_later_in_the_session(self):
        pending = {'offered': False, 'stage': ''}
        due, sleeps = self.run_wait([pending, pending, OFFERED])
        self.assertTrue(due)
        self.assertEqual(sleeps, [60, 60])

    def test_due_at_login_needs_no_wait(self):
        self.assertEqual(self.run_wait([OFFERED]), (True, []))

    def test_stops_waiting_when_it_can_no_longer_come(self):
        started = {'offered': False, 'stage': 'confirmed'}
        self.assertEqual(self.run_wait([{'offered': False, 'stage': ''}, started]), (False, [60]))
        self.assertEqual(self.run_wait([{}], admin=False), (False, []))
        self.assertEqual(self.run_wait([{}], state={'notNow': 2}), (False, []))
        self.assertEqual(self.run_wait([{'offered': False, 'stage': 'done'}]), (False, []))


class StateTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.state = os.path.join(self.dir.name, 'wootc', 'remove-windows-notice.json')

    def test_not_now_is_counted_and_kept(self):
        self.assertEqual(notice.record_not_now(self.state), 1)
        self.assertEqual(notice.record_not_now(self.state), 2)
        state = notice.read_json(self.state)
        self.assertEqual(state['notNow'], 2)
        self.assertFalse(notice.decide(OFFERED, state)[0])

    def test_a_damaged_state_file_counts_from_zero(self):
        os.makedirs(os.path.dirname(self.state))
        Path(self.state).write_text('not json')
        self.assertEqual(notice.read_json(self.state), {})
        self.assertEqual(notice.record_not_now(self.state), 1)

    def test_state_lives_in_xdg_state_home(self):
        old = os.environ.get('XDG_STATE_HOME')
        os.environ['XDG_STATE_HOME'] = self.dir.name
        try:
            self.assertEqual(notice.state_path(), self.state)
        finally:
            if old is None:
                del os.environ['XDG_STATE_HOME']
            else:
                os.environ['XDG_STATE_HOME'] = old


class CheckModeTests(unittest.TestCase):
    """--check is what the replace_windows E2E cell runs as the user."""

    def run_check(self, offer, state=None):
        with tempfile.TemporaryDirectory() as tmp:
            offer_file = os.path.join(tmp, 'offer.json')
            Path(offer_file).write_text(json.dumps(offer))
            if state is not None:
                os.makedirs(os.path.join(tmp, 'wootc'))
                Path(tmp, 'wootc', 'remove-windows-notice.json').write_text(json.dumps(state))
            env = dict(os.environ, WOOTC_RW_OFFER=offer_file, XDG_STATE_HOME=tmp)
            return subprocess.run([sys.executable, str(NOTICE), '--check'], env=env,
                                  capture_output=True, text=True)

    def test_check_reports_the_decision(self):
        admin = notice.is_admin()
        due = self.run_check(OFFERED)
        self.assertEqual(due.returncode, 0 if admin else 1, due.stdout + due.stderr)
        quiet = self.run_check({'offered': False, 'stage': 'done'})
        self.assertEqual(quiet.returncode, 1)
        self.assertTrue(quiet.stdout.startswith('quiet: '))
        self.assertEqual(self.run_check(OFFERED, {'notNow': 2}).returncode, 1)

    def test_autostart_entry_runs_the_installed_notice(self):
        entry = (ROOT / 'payload/migration/wootc-remove-windows-notice.desktop').read_text()
        self.assertIn('Exec=/var/usrlocal/bin/wootc-remove-windows-notice\n', entry)
        self.assertIn('NoDisplay=true', entry)


if __name__ == '__main__':
    unittest.main()
