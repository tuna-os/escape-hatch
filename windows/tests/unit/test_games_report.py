#!/usr/bin/env python3
"""Game report (issue #79, stage 2): inventory record -> groups with reasons.

Run with: python3 tests/unit/test_games_report.py
The record is a fixture file in the shape that wootc-games-bridge writes.
The wrapper runs as a subprocess against a read-only record.
"""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
MIGRATION = ROOT / 'payload/migration'
spec = importlib.util.spec_from_file_location('wootc_games_report', MIGRATION / 'lib/wootc_games_report.py')
report = importlib.util.module_from_spec(spec)
spec.loader.exec_module(report)
overlay_spec = importlib.util.spec_from_file_location(
    'wootc_games_overlay', MIGRATION / 'lib/wootc_games_overlay.py')
overlay = importlib.util.module_from_spec(overlay_spec)
overlay_spec.loader.exec_module(overlay)


def entry(launcher, title, state='found', sign_in=True, size=None, anti=(), evidence='manifest'):
    return {'launcher': launcher, 'title': title, 'state': state, 'needsSignIn': sign_in,
            'sizeBytes': size, 'antiCheat': [{'name': n, 'linux': l} for n, l in anti],
            'evidence': evidence, 'windowsPath': 'C:\\Games\\' + title}


RECORD = {
    'stage': 'inventory', 'status': 'success', 'launchers': {}, 'saveFolders': [{'path': 'a'}], 'unreadable': [],
    'games': [
        entry('epic', 'Hades', size=10 * 10**9),
        entry('ea', 'Unravel', size=5 * 10**9),
        entry('itch', 'Celeste', sign_in=False, size=2 * 10**9),
        entry('standalone', 'Mystery', sign_in=False, evidence='shortcut+games-folder'),
        entry('epic', 'Some Shooter', anti=[('EasyAntiCheat', 'check')]),
        entry('riot', 'VALORANT', state='blocked', anti=[('Riot Vanguard', 'blocked')]),
        entry('xbox', 'Forza', state='not-movable'),
        entry('gog', 'Elsewhere', state='other-drive'),
    ],
}


class ReportTest(unittest.TestCase):
    def groups(self, record=RECORD):
        built = report.build_report(record, 50 * 10**9)
        return {name: [g['title'] for g in items] for name, items in built['groups'].items()}

    def test_each_game_lands_in_one_group(self):
        self.assertEqual(self.groups(), {
            'ready': ['Celeste'], 'sign-in': ['Hades'], 'guided': ['Unravel'],
            'check': ['Some Shooter'], 'confirm': ['Mystery'], 'blocked': ['VALORANT'],
            'not-movable': ['Forza'], 'other': ['Elsewhere']})

    def test_gog_stays_in_sign_in_with_its_own_reason(self):
        built = report.build_report({'games': [entry('gog', 'Witcher'), entry('epic', 'Hades')]}, None)
        reasons = {g['title']: g['reason'] for g in built['groups']['sign-in']}
        self.assertEqual(set(reasons), {'Witcher', 'Hades'})
        self.assertTrue(reasons['Witcher'])
        # Not the "sign in first" text of the other stores.
        self.assertNotEqual(reasons['Witcher'].replace('GOG', ''),
                            reasons['Hades'].replace('Epic Games Store', ''))

    def test_blocked_by_anti_cheat_even_when_state_says_found(self):
        record = {'games': [entry('ea', 'Battlefield', anti=[('EA Javelin', 'blocked')])]}
        self.assertEqual(self.groups(record), {'blocked': ['Battlefield']})

    def test_every_listed_game_has_a_reason_and_none_is_lost(self):
        built = report.build_report(RECORD, None)
        listed = [g for items in built['groups'].values() for g in items]
        self.assertEqual(len(listed), built['total'])
        self.assertEqual(built['total'], len(RECORD['games']))
        self.assertTrue(all(g['reason'] for g in listed))

    def test_copy_size_counts_movable_games_only_and_flags_unknown_sizes(self):
        built = report.build_report(RECORD, None)
        self.assertEqual(built['copySizeBytes'], 17 * 10**9)  # blocked, Xbox and other drive excluded
        self.assertFalse(built['copySizeKnown'])  # two movable games have no size

    def test_empty_inventory(self):
        built = report.build_report({'games': []}, 1)
        self.assertEqual(report.render(built), 'No games were found outside Steam.\n')

    def test_text_names_free_space_and_separate_saves(self):
        text = report.render(report.build_report(RECORD, 50 * 10**9))
        self.assertIn('50.0 GB', text)
        self.assertIn('Hades', text)
        self.assertIn('separate saves', text)

    def test_json_carries_the_wording_that_a_screen_needs(self):
        built = report.build_report({**RECORD, 'unreadable': [{'path': 'a'}]}, 50 * 10**9)
        self.assertEqual(list(built['groups']), [n for n in report.GROUPS if n in built['groups']])
        self.assertEqual(built['groupTitles'], {n: report.GROUP_TITLES[n] for n in built['groups']})
        sizes = {g['title']: g['sizeText'] for items in built['groups'].values() for g in items}
        self.assertEqual(sizes['Hades'], '10.0 GB')
        self.assertEqual(sizes['Mystery'], report.human_size(None))
        self.assertEqual(built['freeText'], '50.0 GB')
        self.assertTrue(built['copySizeText'].startswith('17.0 GB'))
        self.assertNotEqual(built['copySizeText'], '17.0 GB')  # some sizes are unknown
        # The text output and the JSON use the same notes.
        text = report.render(built)
        for note in ('savesNote', 'unreadableNote', 'copySizeText'):
            self.assertIn(built[note], text)
        self.assertIsNone(report.build_report(RECORD, None)['unreadableNote'])

    def test_space_wording_at_the_edges(self):
        blocked = {'games': [entry('riot', 'VALORANT', state='blocked')]}
        unknown = {'games': [entry('itch', 'Celeste', sign_in=False)]}
        self.assertEqual(report.build_report(blocked, 0)['freeText'], '0 B')  # full, not unknown
        self.assertIsNone(report.build_report(blocked, None)['freeText'])
        self.assertIsNone(report.build_report(blocked, 0)['copySizeText'])  # nothing can move
        self.assertEqual(report.build_report(unknown, 0)['copySizeText'], report.human_size(None))

    def test_each_game_has_the_id_that_the_adoption_uses(self):
        game = {**entry('itch', 'Café: Déjà Vu!', sign_in=False), 'launcherId': '7', 'path': '/run/wootc/host/x'}
        built = report.build_report({'games': [game, *RECORD['games']]}, None)
        ids = {g['id'] for items in built['groups'].values() for g in items}
        self.assertEqual(ids, {overlay.game_id(g) for g in [game, *RECORD['games']]})

    def test_can_add_follows_the_target_and_the_state(self):
        def can_add(target, **extra):
            game = {**entry('gog', 'Game', **extra), 'linuxTarget': target, 'path': '/run/wootc/host/Game'}
            built = report.build_report({'games': [game]}, None)
            return next(g['canAdd'] for items in built['groups'].values() for g in items)
        for target, expected in (('heroic-sideload', True), ('heroic-gog', True), ('heroic-epic', False),
                                 ('heroic-amazon', False), ('lutris', False), (None, False)):
            with self.subTest(target=target):
                self.assertIs(can_add(target), expected)
        self.assertIs(can_add('heroic-sideload', anti=[('EasyAntiCheat', 'check')]), True)
        self.assertIs(can_add('heroic-sideload', anti=[('Vanguard', 'blocked')]), False)
        for state in ('missing', 'other-drive', 'blocked', 'not-movable'):
            self.assertIs(can_add('heroic-gog', state=state), False)

    def steps(self, *games):
        built = report.build_report({'games': list(games)}, None)
        return {g['title']: g['steps'] for items in built['groups'].values() for g in items}

    def test_each_guided_launcher_has_ordered_steps(self):
        launchers = ('ea', 'ubisoft', 'battlenet', 'rockstar')
        anti = [('EasyAntiCheat', 'check')]
        steps = self.steps(*[entry(name, name) for name in launchers],
                           *[entry(name, name + ' checked', anti=anti) for name in launchers])
        for title, listed in steps.items():
            with self.subTest(title=title):
                self.assertGreaterEqual(len(listed), 3)
                self.assertTrue(all(isinstance(step, str) and step for step in listed))
                self.assertIn('Lutris', listed[0])
                self.assertIn('/run/wootc/host', ' '.join(listed))
        self.assertEqual(len({tuple(steps[name]) for name in launchers}), len(launchers))

    def test_other_games_have_no_steps(self):
        steps = self.steps(
            *RECORD['games'][:1], entry('gog', 'Witcher'), entry('amazon', 'Amazon'),
            entry('itch', 'Celeste', sign_in=False), entry('itch', 'Signed'),
            entry('standalone', 'Mystery', sign_in=False),
            entry('ea', 'Guess', evidence='guess'), entry('ea', 'Free', sign_in=False),
            entry('ea', 'Battlefield', anti=[('EA Javelin', 'blocked')]),
            entry('ubisoft', 'Gone', state='missing'), entry('battlenet', 'Far', state='other-drive'),
            entry('rockstar', 'Blocked', state='blocked'), entry('rockstar', 'Stuck', state='not-movable'))
        self.assertEqual(len(steps), 13)
        self.assertEqual(steps, {title: [] for title in steps})

    def test_text_output_carries_the_steps_below_their_game(self):
        built = report.build_report({'games': [entry('ubisoft', 'Anno')]}, None)
        text = report.render(built)
        position = text.index('Anno')
        for step in built['groups']['guided'][0]['steps']:
            position = text.index(step, position)

    def test_malformed_records_do_not_crash(self):
        built = report.build_report({'games': [None, 3, {'antiCheat': None}]}, None)
        self.assertEqual(built['total'], 1)


class CommandTest(unittest.TestCase):
    def run_cli(self, record, *extra):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'bridge-games.json'
            path.write_text(json.dumps(record))
            path.chmod(0o444)
            before = sorted(os.listdir(tmp))
            done = subprocess.run([str(MIGRATION / 'wootc-games-report'), '--record', str(path), *extra],
                                  capture_output=True, text=True)
            self.assertEqual(sorted(os.listdir(tmp)), before)  # nothing written
            return done

    def test_json_output(self):
        done = self.run_cli(RECORD, '--json', '--free-bytes', '7')
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(json.loads(done.stdout)['freeBytes'], 7)

    def test_unfinished_inventory_is_an_error_not_an_empty_list(self):
        done = self.run_cli({'stage': 'inventory', 'status': 'failed', 'games': []})
        self.assertEqual(done.returncode, 1)
        self.assertEqual(done.stdout, '')

    def test_inventory_placeholder_is_an_error_not_an_empty_list(self):
        # What wootc-games-bridge writes before the scan finishes.
        done = self.run_cli({'stage': 'inventory', 'status': 'partial',
                             'note': 'Inventory started; no completed result yet.'})
        self.assertEqual(done.returncode, 1)
        self.assertEqual(done.stdout, '')

    def test_missing_record(self):
        done = subprocess.run([str(MIGRATION / 'wootc-games-report'), '--record', '/nonexistent/x.json'],
                              capture_output=True, text=True)
        self.assertEqual(done.returncode, 1)


if __name__ == '__main__':
    unittest.main()
