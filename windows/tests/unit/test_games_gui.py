#!/usr/bin/env python3
"""The "Your Games" window (issue #79): what its engine shows for each inventory.

Run with: python3 tests/unit/test_games_gui.py
The engine runs the real wootc-games-report against a fixture home. No GTK.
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

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[2]
MIGRATION = ROOT / 'payload/migration'
REPORT = MIGRATION / 'wootc-games-report'
GUI = MIGRATION / 'wootc-games-gui'


def load(name, path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, loader))
    loader.exec_module(module)
    return module


gui = load('wootc_games_gui', GUI)
library = load('wootc_games_report', MIGRATION / 'lib/wootc_games_report.py')


def entry(launcher, title, state='found', sign_in=False, size=None, anti=()):
    return {'launcher': launcher, 'title': title, 'state': state, 'needsSignIn': sign_in,
            'sizeBytes': size, 'antiCheat': [{'name': n, 'linux': l} for n, l in anti],
            'evidence': 'manifest', 'windowsPath': 'C:\\Games\\' + title}


def inventory(*games, unreadable=()):
    return {'stage': 'inventory', 'status': 'partial' if unreadable else 'success', 'launchers': {},
            'saveFolders': [], 'unreadable': list(unreadable), 'games': list(games)}


class EngineTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.home = self.base / 'home'
        self.home.mkdir()

    def record(self, data):
        path = self.home / '.config/wootc/bridge-games.json'
        path.parent.mkdir(parents=True)
        path.write_text(data if isinstance(data, str) else json.dumps(data))

    def snapshot(self):
        return {str(p.relative_to(self.home)): (p.lstat().st_mtime_ns, p.lstat().st_mode,
                                                p.read_bytes() if p.is_file() else None)
                for p in [self.home, *self.home.rglob('*')]}

    def page(self, report=REPORT):
        """The page for the fixture home. Every run also proves that the home is unchanged."""
        before = self.snapshot()
        page = gui.GamesEngine(str(report), env={**os.environ, 'HOME': str(self.home)}).page()
        self.assertEqual(self.snapshot(), before)
        return page

    def fake_report(self, body):
        path = self.base / 'fake-report'
        path.write_text('#!/bin/sh\n' + body)
        path.chmod(0o755)
        return path

    def assert_error(self, page, state):
        self.assertEqual(page['state'], state)
        self.assertEqual(page['groups'], [])
        self.assertTrue(page['message'])
        self.assertNotEqual(page['message'], library.EMPTY_NOTE)

    def test_groups_come_in_report_order_with_headings_and_full_rows(self):
        self.record(inventory(
            entry('xbox', 'Forza', state='not-movable'),
            entry('riot', 'VALORANT', state='blocked', anti=[('Riot Vanguard', 'blocked')]),
            entry('epic', 'Hades', sign_in=True, size=10 * 10**9),
            entry('itch', 'Celeste', size=2 * 10**9)))
        page = self.page()
        self.assertEqual(page['state'], 'games')
        self.assertEqual([g['title'] for g in page['groups']],
                         [library.GROUP_TITLES[n] for n in ('ready', 'sign-in', 'blocked', 'not-movable')])
        self.assertEqual([[g['title'] for g in group['games']] for group in page['groups']],
                         [['Celeste'], ['Hades'], ['VALORANT'], ['Forza']])
        hades = page['groups'][1]['games'][0]
        for part in ('Epic Games Store', '10.0 GB',
                     library.classify(entry('epic', 'Hades', sign_in=True))[1]):
            self.assertIn(part, hades['detail'])
        space = [value for _label, value in page['space']]
        self.assertEqual(len(space), 2)
        self.assertEqual(space[1], '12.0 GB')
        self.assertEqual(page['saves'], library.SAVES_NOTE)
        self.assertIsNone(page['incomplete'])

    def test_no_games_is_its_own_state(self):
        self.record(inventory())
        page = self.page()
        self.assertEqual(page['state'], 'empty')
        self.assertEqual(page['message'], library.EMPTY_NOTE)
        self.assertIsNone(page['incomplete'])

    def test_unreadable_places_are_named_with_and_without_games(self):
        for games in ((), (entry('itch', 'Celeste'),)):
            with self.subTest(games=len(games)), tempfile.TemporaryDirectory() as home:
                self.home = Path(home)
                self.record(inventory(*games, unreadable=[{'path': 'a'}, {'path': 'b'}]))
                self.assertEqual(self.page()['incomplete'], library.unreadable_note(2))

    def test_missing_record(self):
        self.assert_error(self.page(), 'unavailable')

    def test_unfinished_record(self):
        self.record({'stage': 'inventory', 'status': 'partial', 'note': 'started'})
        self.assert_error(self.page(), 'unavailable')

    def test_output_that_is_not_a_report(self):
        report = library.build_report(inventory(entry('itch', 'Celeste')), 1)
        bad = ['', 'not json', '[]', '{}', '{"total": 0}', '{"total": 0, "groups": []}',
               json.dumps({**report, 'total': 0}),              # total and list disagree
               json.dumps({**report, 'groups': {}}),
               json.dumps({**report, 'groups': {'ready': ['x']}}),
               json.dumps({k: v for k, v in report.items() if k != 'groupTitles'})]
        for text in bad:
            with self.subTest(text=text[:40]):
                fake = self.fake_report("cat <<'END'\n" + text + '\nEND\n')
                self.assert_error(self.page(fake), 'unreadable')

    def test_report_that_cannot_run_or_fails_in_another_way(self):
        self.assert_error(self.page(self.base / 'absent'), 'unreadable')
        self.assert_error(self.page(self.fake_report('echo usage >&2\nexit 2\n')), 'unreadable')

    def test_self_test_needs_no_gtk(self):
        (self.base / 'gi.py').write_text('raise SystemExit("gi was imported")\n')
        done = subprocess.run([sys.executable, str(GUI), '--self-test'], capture_output=True, text=True,
                              env={**os.environ, 'PYTHONPATH': str(self.base),
                                   'WOOTC_GAMES_REPORT_BIN': str(REPORT)})
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn('self-test OK', done.stdout)


if __name__ == '__main__':
    unittest.main()
