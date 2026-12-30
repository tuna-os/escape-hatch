#!/usr/bin/env python3
"""The "Your Games" window (issue #79): what its engine shows for each inventory.

Run with: python3 tests/unit/test_games_gui.py
The engine runs the real wootc-games-report against a fixture home. No GTK.
"""
import ast
import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import pwd
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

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


class Fixture(unittest.TestCase):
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

    def movable(self, title='Celeste', **extra):
        return {**entry('itch', title, **extra), 'linuxTarget': 'heroic-sideload', 'path': '/run/wootc/host/' + title}

    def manifest(self, value):
        path = self.home / '.config/wootc/heroic-sideload.json'
        path.write_bytes(value if isinstance(value, bytes) else json.dumps(value).encode())

    def prepared(self, game, **changes):
        return {'id': library.adopt.overlay.game_id(game), 'title': game['title'], 'gameFolder': '/g/merged',
                'winePrefix': '/g/prefix', 'executable': '/g/merged/Game.exe', 'arguments': '-x "a b"',
                'needsExecutable': False, **changes}


class EngineTest(Fixture):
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

    def rows(self):
        page = self.page()
        self.assertEqual(page['state'], 'games', page)
        return {g['title']: g for group in page['groups'] for g in group['games']}

    def test_only_games_that_can_be_added_get_a_button(self):
        games = [self.movable(), self.movable('Shooter', anti=[('EasyAntiCheat', 'check')]),
                 entry('epic', 'Hades', sign_in=True), entry('riot', 'VALORANT', state='blocked')]
        self.record(inventory(*games))
        rows = self.rows()
        self.assertEqual({t for t, g in rows.items() if g['canPrepare']}, {'Celeste', 'Shooter'})
        self.assertEqual({t for t, g in rows.items() if g['antiCheat']}, {'Shooter'})
        self.assertEqual(rows['Celeste']['id'], library.adopt.overlay.game_id(games[0]))
        self.assertIsNone(rows['Celeste']['prepared'])

    def test_the_page_carries_the_steps_of_a_guided_game(self):
        games = [entry('ea', 'Unravel', sign_in=True), entry('itch', 'Celeste')]
        self.record(inventory(*games))
        rows = self.rows()
        built = library.build_report(inventory(*games), None)
        self.assertEqual(rows['Unravel']['steps'], built['groups']['guided'][0]['steps'])
        self.assertTrue(rows['Unravel']['steps'])
        self.assertEqual(rows['Celeste']['steps'], [])
        self.assertFalse(rows['Unravel']['canPrepare'])

    def test_a_prepared_game_shows_its_values_and_no_button(self):
        game, other = self.movable(), self.movable('Other')
        self.record(inventory(game, other))
        self.manifest({'version': 1, 'entries': [self.prepared(game)], 'skipped': []})
        rows = self.rows()
        self.assertFalse(rows['Celeste']['canPrepare'])
        self.assertTrue(rows['Other']['canPrepare'])
        shown = rows['Celeste']['prepared']
        self.assertTrue(shown['instruction'])
        self.assertEqual([value for _label, value in shown['values']],
                         ['/g/merged/Game.exe', '/g/prefix', '-x "a b"'])

    def test_a_prepared_game_without_a_program_shows_its_folder(self):
        game = self.movable()
        self.record(inventory(game))
        self.manifest({'entries': [self.prepared(game)]})
        with_program = self.rows()['Celeste']['prepared']
        self.manifest({'entries': [self.prepared(game, executable=None, arguments=None, needsExecutable=True)]})
        shown = self.rows()['Celeste']['prepared']
        self.assertEqual([value for _label, value in shown['values']], ['/g/merged', '/g/prefix'])
        self.assertNotEqual(shown['instruction'], with_program['instruction'])
        self.assertIn('.exe', shown['instruction'])

    def test_a_bad_manifest_does_not_break_the_page(self):
        game = self.movable()
        self.record(inventory(game))
        good = self.prepared(game)
        for bad in (b'', b'not json', b'\xff\xfe', b'[' * 100000, [], {}, {'entries': None}, {'entries': 7},
                    {'entries': [None, 'x', {}]}, {'entries': [{**good, 'id': ['x']}]},
                    {'entries': [{**good, 'winePrefix': None}]}, {'entries': [{**good, 'gameFolder': 3}]}):
            with self.subTest(bad=bad[:20] if isinstance(bad, bytes) else bad):
                self.manifest(bad)
                row = self.rows()['Celeste']
                self.assertTrue(row['canPrepare'])
                self.assertIsNone(row['prepared'])

    def test_the_confirmation_names_the_game_and_warns_about_anti_cheat(self):
        self.record(inventory(self.movable(), self.movable('Shooter', anti=[('EasyAntiCheat', 'check')])))
        rows, engine = self.rows(), gui.GamesEngine(str(REPORT))
        heading, plain = engine.confirmation(rows['Celeste'])
        self.assertIn('Celeste', heading)
        self.assertNotIn('anti-cheat', plain)
        self.assertIn('anti-cheat', engine.confirmation(rows['Shooter'])[1])
        for word in ('Windows', 'saves', 'copied'):
            self.assertIn(word, plain)

    def test_prepare_runs_the_exact_command_as_an_argument_list(self):
        engine = gui.GamesEngine(str(REPORT), adopt='/opt/wootc-games-adopt')
        done = subprocess.CompletedProcess([], 0, '{}', '')
        with mock.patch.object(gui.subprocess, 'run', return_value=done) as run, \
                mock.patch.dict(os.environ, {'USER': 'someone', 'LOGNAME': 'someone', 'SUDO_USER': 'someone'}):
            self.assertEqual(engine.prepare('celeste-0123456789')['state'], 'done')
        self.assertEqual(run.call_args.args[0], ['pkexec', '/opt/wootc-games-adopt',
                                                 pwd.getpwuid(os.getuid()).pw_name, 'celeste-0123456789'])
        self.assertFalse(run.call_args.kwargs.get('shell'))

    def test_prepare_tells_cancel_from_failure(self):
        error = json.dumps({'status': 'failed', 'failed': [{'error': 'no space'}]})
        for code, out, err, state, detail in (
                (126, '', 'dismissed', 'cancelled', ''), (127, '', 'not authorized', 'cancelled', ''),
                (1, error, 'noise', 'failed', 'no space'), (1, '', 'Traceback', 'failed', 'Traceback'),
                (1, '[]', 'why', 'failed', 'why'), (1, '{"failed": [3]}', 'why', 'failed', 'why'),
                (2, '', '', 'failed', '2')):
            with self.subTest(code=code, out=out), mock.patch.object(
                    gui.subprocess, 'run', return_value=subprocess.CompletedProcess([], code, out, err)):
                result = gui.GamesEngine(adopt='/opt/adopt').prepare('x')
                self.assertEqual(result['state'], state)
                self.assertIn(detail, result['detail'])
        with mock.patch.object(gui.subprocess, 'run', side_effect=FileNotFoundError('pkexec')):
            self.assertEqual(gui.GamesEngine(adopt='/opt/adopt').prepare('x')['state'], 'failed')

    def test_prepare_never_asks_for_a_command_that_is_not_installed(self):
        with mock.patch.object(gui.subprocess, 'run') as run:
            result = gui.GamesEngine(adopt='wootc-games-adopt').prepare('x')
        self.assertEqual(result['state'], 'failed')
        self.assertTrue(result['detail'])
        run.assert_not_called()

    def test_self_test_needs_no_gtk(self):
        (self.base / 'gi.py').write_text('raise SystemExit("gi was imported")\n')
        done = subprocess.run([sys.executable, str(GUI), '--self-test'], capture_output=True, text=True,
                              env={**os.environ, 'PYTHONPATH': str(self.base),
                                   'WOOTC_GAMES_REPORT_BIN': str(REPORT)})
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn('self-test OK', done.stdout)


HEROIC = 'com.heroicgameslauncher.hgl'
GAMES = '~/.local/share/wootc/games'
GRANT = ['override', '--user', '--filesystem=' + GAMES, HEROIC]


class CopyTest(Fixture):
    """The "Copy to Linux" button."""

    def setUp(self):
        super().setUp()
        self.game = self.movable(size=1000)
        self.identifier = library.adopt.overlay.game_id(self.game)
        self.record(inventory(self.game))
        self.root = self.home / '.local/share/wootc/games' / self.identifier

    def state(self, **values):
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / 'state.json').write_text(json.dumps({'status': 'ready', **values}))

    def copy_row(self, free=10**9, record=None):
        report = library.build_report(record or inventory(self.game), free)
        (self.base / 'report.json').write_text(json.dumps(report))
        return self.page(self.fake_report(f'cat "{self.base}/report.json"\n'))['copy']

    def test_hidden_without_a_prepared_game_that_needs_a_copy(self):
        self.assertIsNone(self.copy_row())
        self.state(status='fresh')
        self.assertIsNone(self.copy_row())
        self.state(nativeAt=5)
        (self.root / 'native').mkdir()
        self.assertIsNone(self.copy_row())

    def test_shown_for_a_prepared_game_and_again_when_its_copy_was_deleted(self):
        self.state()
        self.assertTrue(self.copy_row()['canCopy'])
        self.state(nativeAt=5)
        self.assertTrue(self.copy_row()['canCopy'])

    def test_offered_only_with_the_margin_of_the_copy(self):
        self.assertEqual(gui.NATIVE_MARGIN, library.adopt.overlay.NATIVE_MARGIN)
        self.state()
        self.assertTrue(self.copy_row(free=1101)['canCopy'])
        row = self.copy_row(free=1099)
        self.assertFalse(row['canCopy'])
        for part in ('1.1 KB',):
            self.assertIn(part, row['detail'])

    def two_games(self, big_state='ready', big_size=10**9):
        """self.game (1000 bytes) and a second prepared game, "Other"."""
        other = self.movable('Other', size=big_size)
        both = inventory(self.game, other)
        (self.home / '.config/wootc/bridge-games.json').write_text(json.dumps(both))
        self.state()
        big = self.root.parent / library.adopt.overlay.game_id(other)
        big.mkdir()
        (big / 'state.json').write_text(json.dumps({'status': big_state}))
        return both, big

    def test_a_game_that_does_not_fit_leaves_the_button_for_the_others(self):
        # "stale" is never copied; its size must not hide the button either.
        for status in ('ready', 'stale'):
            with self.subTest(status=status):
                shutil.rmtree(self.root.parent, ignore_errors=True)
                both, _big = self.two_games(status)
                row = self.copy_row(free=2000, record=both)
                self.assertTrue(row['canCopy'])
                for part in ('1.1 GB', '2.0 KB'):
                    self.assertIn(part, row['detail'])

    def test_games_that_fit_alone_but_not_together_keep_the_button_and_a_warning(self):
        both, _big = self.two_games(big_size=1000)
        row = self.copy_row(free=1500, record=both)
        self.assertTrue(row['canCopy'])
        self.assertIn('1.5 KB', row['detail'])
        self.assertNotIn('1.5 KB', self.copy_row(free=5000, record=both)['detail'])

    def test_an_unknown_size_keeps_the_button_next_to_a_game_that_does_not_fit(self):
        both, _big = self.two_games()
        both['games'][0]['sizeBytes'] = None
        row = self.copy_row(free=2000, record=both)
        self.assertTrue(row['canCopy'])
        self.assertIn('2.0 KB', row['detail'])

    def test_no_button_when_no_pending_game_fits(self):
        both, _big = self.two_games()
        row = self.copy_row(free=1000, record=both)
        self.assertFalse(row['canCopy'])
        self.assertIn('1.0 KB', row['detail'])

    def test_an_unfinished_copy_leaves_the_free_space_to_the_copy(self):
        """copy deletes native.partial before it measures: its space is not lost."""
        self.state()
        (self.root / 'native.partial').mkdir()
        self.assertTrue(self.copy_row(free=1)['canCopy'])
        # Also the one of a game that is not prepared now.
        both, big = self.two_games('fresh')
        (self.root / 'native.partial').rmdir()
        (big / 'native.partial').mkdir()
        self.assertTrue(self.copy_row(free=1, record=both)['canCopy'])

    def test_an_unknown_size_leaves_the_decision_to_the_copy(self):
        self.state()
        unknown = inventory({**self.game, 'sizeBytes': None})
        self.assertTrue(self.copy_row(free=1, record=unknown)['canCopy'])
        self.assertTrue(self.copy_row(free=None)['canCopy'])

    def test_shown_again_while_an_entry_of_a_copied_game_leads_to_the_old_folder(self):
        self.state(nativeAt=5)
        (self.root / 'native').mkdir()
        for key in ('entries', 'epic', 'amazon'):
            with self.subTest(key=key):
                self.manifest({key: [self.prepared(self.game, gameFolder=str(self.root / 'merged'))]})
                self.assertTrue(self.copy_row(free=1)['canCopy'])
                self.manifest({key: [self.prepared(self.game, gameFolder=str(self.root / 'native'))]})
                self.assertIsNone(self.copy_row())

    def test_an_old_entry_keeps_the_button_when_another_game_does_not_fit(self):
        other = self.movable('Other', size=10**9)
        both = inventory(self.game, other)
        (self.home / '.config/wootc/bridge-games.json').write_text(json.dumps(both))
        self.state(nativeAt=5)
        (self.root / 'native').mkdir()
        big = self.root.parent / library.adopt.overlay.game_id(other)
        big.mkdir()
        (big / 'state.json').write_text(json.dumps({'status': 'ready'}))
        self.assertFalse(self.copy_row(free=2000, record=both)['canCopy'])
        self.manifest({'entries': [self.prepared(self.game, gameFolder=str(self.root / 'merged'))]})
        self.assertTrue(self.copy_row(free=2000, record=both)['canCopy'])

    def test_the_result_shows_the_folder_of_a_game_that_was_already_copied(self):
        result = {'state': 'done', 'copied': [], 'no-space': [], 'failed': [], 'manifest-failed': [],
                  'skipped': [{'title': 'Celeste', 'reason': 'already native', 'nativePath': '/h/celeste/native'}]}
        _heading, body = gui.GamesEngine.copy_message(result)
        for part in ('Celeste', '/h/celeste/native', 'Heroic'):
            self.assertIn(part, body)

    def test_the_confirmation_says_what_to_close_and_what_stays(self):
        heading, body = gui.GamesEngine.copy_confirmation()
        self.assertTrue(heading)
        for word in ('Close', 'launchers', 'Windows'):
            self.assertIn(word, body)

    def run_copy(self, code, out, err=''):
        done = subprocess.CompletedProcess([], code, out if isinstance(out, str) else json.dumps(out), err)
        with mock.patch.object(gui.subprocess, 'run', return_value=done) as run:
            result = gui.GamesEngine(overlay='/opt/wootc-games-overlay').copy()
        self.assertEqual(run.call_args.args[0], ['pkexec', '/opt/wootc-games-overlay', 'copy',
                                                 pwd.getpwuid(os.getuid()).pw_name])
        return result

    def test_copy_tells_success_partial_cancel_and_failure_apart(self):
        empty = {'copied': [], 'skipped': [], 'no-space': [], 'failed': [], 'manifest-failed': []}
        copied = {**empty, 'copied': [{'title': 'Celeste', 'nativePath': '/h/native'}]}
        self.assertEqual(self.run_copy(0, copied)['state'], 'done')
        for key in ('failed', 'no-space'):
            self.assertEqual(self.run_copy(1, {**empty, key: [{'title': 'X'}]})['state'], 'partial')
        for code in (126, 127):
            self.assertEqual(self.run_copy(code, '')['state'], 'cancelled')
        broken = self.run_copy(1, {'status': 'failed', 'failed': [{'error': 'another copy'}]})
        self.assertEqual((broken['state'], broken['detail']), ('failed', 'another copy'))
        self.assertEqual(self.run_copy(1, '', 'Traceback')['state'], 'failed')

    def test_copy_never_asks_for_a_command_that_is_not_installed(self):
        with mock.patch.object(gui.subprocess, 'run') as run:
            self.assertEqual(gui.GamesEngine(overlay='wootc-games-overlay').copy()['state'], 'failed')
        run.assert_not_called()

    def test_the_result_lists_what_was_and_was_not_copied(self):
        result = {'state': 'partial', 'detail': '',
                  'copied': [{'title': 'Celeste', 'nativePath': '/h/celeste/native'}],
                  'skipped': [{'id': 'a', 'title': 'Old', 'reason': 'already native'}],
                  'no-space': [{'title': 'Big', 'bytesNeeded': 2000, 'bytesFree': 1000}],
                  'failed': [{'title': 'Busy', 'error': 'unmount the game first'}],
                  'manifest-failed': [{'title': 'Stuck', 'error': 'manifest reason'}]}
        _heading, body = gui.GamesEngine.copy_message(result)
        for part in ('Celeste', '/h/celeste/native', 'Old', 'already native', 'Big', '2.0 KB', '1.0 KB',
                     'Busy', 'unmount the game first', 'Stuck', 'manifest reason', 'Heroic'):
            self.assertIn(part, body)
        self.assertNotEqual(gui.GamesEngine.copy_message({**result, 'state': 'done'})[0], _heading)


class HeroicAccessTest(Fixture):
    """The access of the Heroic Flatpak to the prepared games, against a stub `flatpak`."""

    def setUp(self):
        super().setUp()
        self.log = self.base / 'flatpak.log'
        self.override = self.base / 'override'
        self.override.write_text('')

    def engine(self, info='exit 0', show='cat "$OVERRIDE"',
               grant='printf "[Context]\\nfilesystems=%s;\\n" "${3#--filesystem=}" > "$OVERRIDE"', **changes):
        """An engine whose stub logs each argument list and runs these shell lines."""
        stub = self.base / 'flatpak'
        stub.write_text(f"""#!/bin/sh
printf '%s\\037' "$@" >> "$FLATPAK_LOG"; echo >> "$FLATPAK_LOG"
case "$1 $3" in
"info ") {info} ;;
"override --show") {show} ;;
*) {grant} ;;
esac
""")
        stub.chmod(0o755)
        env = {**os.environ, 'HOME': str(self.home), 'FLATPAK_LOG': str(self.log), 'OVERRIDE': str(self.override)}
        return gui.GamesEngine(**{'report': str(REPORT), 'env': env, 'flatpak': str(stub), **changes})

    def calls(self):
        if not self.log.exists():
            return []
        return [line.split('\x1f')[:-1] for line in self.log.read_text().splitlines()]

    def access(self, filesystems):
        self.override.write_text(f'[Context]\nshared=network;\nfilesystems={filesystems}\n')
        return self.engine().heroic_access()

    def one_game(self, prepared=True):
        game = self.movable()
        self.record(inventory(game))
        if prepared:
            self.manifest({'entries': [self.prepared(game)]})
        return game

    def test_missing_without_flatpak_or_without_heroic(self):
        self.assertEqual(self.engine(flatpak=str(self.base / 'absent')).heroic_access(), 'missing')
        self.assertEqual(self.engine(info='exit 1').heroic_access(), 'missing')
        self.assertEqual(self.calls(), [['info', HEROIC]])

    def test_allowed_needs_the_games_folder_with_write_access(self):
        for value in (GAMES + ';', GAMES, f'xdg-music:ro;{GAMES}:rw;!host;', GAMES + ':create;', GAMES + '/;',
                      f'{self.home}/.local/share/wootc/games;'):
            with self.subTest(value=value):
                self.assertEqual(self.access(value), 'allowed')

    def test_needed_when_the_entry_is_absent_read_only_or_denied(self):
        for value in ('', '~/Games;', GAMES + ':ro;', f'!{GAMES};', f'{GAMES}-old;', f'{GAMES}/one;', f'/mnt{GAMES[1:]};',
                      f'{GAMES};!{self.home}/.local/share/wootc/games;'):
            with self.subTest(value=value):
                self.assertEqual(self.access(value), 'needed')
        for text in ('', '[Context]\nshared=network;\n', f'[Environment]\nfilesystems={GAMES};\n',
                     f'[Context]\npersistent={GAMES};\n', f'[Context]\n#filesystems={GAMES};\n'):
            with self.subTest(text=text):
                self.override.write_text(text)
                self.assertEqual(self.engine().heroic_access(), 'needed')

    def test_unknown_when_a_command_or_its_output_is_broken(self):
        for show in ('exit 1', f'echo "filesystems={GAMES};"', 'echo "[Context]"; echo nonsense'):
            with self.subTest(show=show):
                self.assertEqual(self.engine(show=show).heroic_access(), 'unknown')
        plain = self.base / 'not-executable'
        plain.write_text('')
        self.assertEqual(self.engine(flatpak=str(plain)).heroic_access(), 'unknown')
        with mock.patch.object(gui.subprocess, 'run', side_effect=subprocess.TimeoutExpired('flatpak', 1)):
            self.assertEqual(self.engine().heroic_access(), 'unknown')

    def test_the_grant_is_one_exact_command_and_is_checked(self):
        engine = self.engine()
        self.assertEqual(engine.heroic_access(), 'needed')
        self.assertEqual(engine.allow_heroic(), {'state': 'done', 'detail': ''})
        self.assertEqual([call for call in self.calls() if '--show' not in call and call[0] != 'info'], [GRANT])
        self.assertEqual(engine.heroic_access(), 'allowed')

    def test_a_grant_that_changed_nothing_is_a_failure(self):
        result = self.engine(grant='exit 0').allow_heroic()
        self.assertEqual(result['state'], 'failed')
        self.assertTrue(result['detail'])

    def test_a_grant_that_fails_shows_its_reason(self):
        self.assertEqual(self.engine(grant='echo "no space" >&2; exit 1').allow_heroic(),
                         {'state': 'failed', 'detail': 'no space'})
        absent = self.engine(flatpak=str(self.base / 'absent')).allow_heroic()
        self.assertEqual(absent['state'], 'failed')
        self.assertIn('absent', absent['detail'])

    def test_the_row_offers_the_button_only_when_access_is_needed(self):
        self.one_game()
        details = set()
        for state, changes in (('needed', {}), ('missing', {'info': 'exit 1'}), ('unknown', {'show': 'exit 1'}),
                               ('allowed', {'show': f'printf "[Context]\\nfilesystems={GAMES};\\n"'})):
            with self.subTest(state=state):
                engine = self.engine(**changes)
                row = engine.heroic_row(engine.page())
                self.assertEqual((row['state'], row['canAllow']), (state, state == 'needed'))
                details.add(row['detail'])
        self.assertEqual(len(details), 4)

    def test_no_row_and_no_command_when_no_game_is_prepared(self):
        self.one_game(prepared=False)
        engine = self.engine()
        self.assertIsNone(engine.heroic_row(engine.page()))
        self.assertEqual(self.calls(), [])

    def test_loading_the_page_and_preparing_a_game_grant_nothing(self):
        self.one_game()
        bin_dir = self.base / 'bin'
        bin_dir.mkdir()
        (bin_dir / 'pkexec').write_text('#!/bin/sh\nexit 0\n')
        (bin_dir / 'pkexec').chmod(0o755)
        engine = self.engine(adopt='/opt/adopt')
        with mock.patch.dict(os.environ, {'PATH': f'{bin_dir}:{os.environ["PATH"]}'}):
            self.assertEqual(engine.prepare('x')['state'], 'done')
        engine.heroic_row(engine.page())
        self.assertEqual(self.calls(), [['info', HEROIC], ['override', '--user', '--show', HEROIC]])

    def test_a_broken_flatpak_leaves_the_list_of_games(self):
        self.one_game()
        engine = self.engine(info='kill -9 $$', show='exit 3')
        page = engine.page()
        self.assertIsNotNone(engine.heroic_row(page))
        self.assertEqual([g['title'] for group in page['groups'] for g in group['games']], ['Celeste'])

    def test_the_confirmation_names_the_folder_and_what_changes(self):
        _heading, body = gui.GamesEngine.heroic_confirmation()
        for word in (GAMES, 'saves', 'Windows', 'close'):
            self.assertIn(word, body)


class GogTest(Fixture):
    """The optional GOG sign-in and Heroic's Import Game, against a stub `flatpak`."""

    engine = HeroicAccessTest.engine
    calls = HeroicAccessTest.calls

    def setUp(self):
        super().setUp()
        self.log = self.base / 'flatpak.log'
        self.override = self.base / 'override'
        self.override.write_text('')

    def gog(self, title='Witcher', **extra):
        return {**entry('gog', title, sign_in=True, **extra), 'linuxTarget': 'heroic-gog',
                'path': '/run/wootc/host/' + title}

    def shown(self, **changes):
        """The prepared values of the only game, with a manifest entry that has these changes."""
        game = self.gog()
        (self.home / '.config/wootc').mkdir(parents=True, exist_ok=True)
        (self.home / '.config/wootc/bridge-games.json').write_text(json.dumps(inventory(game)))
        self.manifest({'entries': [self.prepared(game, **changes)]})
        return self.page()['groups'][0]['games'][0]['prepared']

    def row(self, **changes):
        engine = self.engine(**changes)
        return engine.store_rows(engine.page()).get('gog')

    def test_a_game_that_can_be_added_has_a_row_with_open_heroic_and_no_import(self):
        for anti in ((), (('EasyAntiCheat', 'check'),)):
            with self.subTest(anti=anti):
                (self.home / '.config/wootc').mkdir(parents=True, exist_ok=True)
                (self.home / '.config/wootc/bridge-games.json').write_text(
                    json.dumps(inventory(self.gog(anti=anti))))
                row = self.row()
                self.assertEqual((row['title'], row['canSignIn'], row['imports']), ('GOG', True, []))
                for word in ('optional', 'updates', 'cloud saves', 'Import Game'):
                    self.assertIn(word, row['detail'])

    def test_a_prepared_game_has_the_row_and_no_import(self):
        self.shown()
        row = self.row()
        self.assertEqual((row['canSignIn'], row['imports']), (True, []))

    def test_without_heroic_the_row_says_so_and_has_no_button(self):
        self.record(inventory(self.gog()))
        installed, missing = self.row(), self.row(info='exit 1')
        self.assertEqual((missing['canSignIn'], missing['imports']), (False, []))
        self.assertIn('not installed', missing['detail'])
        self.assertNotEqual(missing['detail'], installed['detail'])

    def test_no_row_and_no_command_without_a_gog_game_that_can_be_added(self):
        self.record(inventory(self.movable(), self.gog(anti=(('Vanguard', 'blocked'),))))
        self.assertIsNone(self.row())
        self.assertEqual(self.calls(), [])

    def test_the_optional_steps_use_the_prepared_folders(self):
        root = f'{self.home}/.local/share/wootc/games/witcher'
        for folder in (root + '/merged', root + '/native'):
            with self.subTest(folder=folder):
                shown = self.shown(gameFolder=folder, winePrefix=root + '/prefix')
                # The add-by-hand values stay as they were.
                self.assertEqual([value for _label, value in shown['values']],
                                 ['/g/merged/Game.exe', root + '/prefix', '-x "a b"'])
                steps = shown['import']
                self.assertEqual([value for _label, value in steps['values']], [folder, root + '/prefix'])
                for word in ('Optional', 'not both'):
                    self.assertIn(word, steps['instruction'])
                self.assertEqual(len(steps['steps']), 5)
                for step, word in zip(steps['steps'], ('GOG', 'library', 'Import Game', 'game folder',
                                                       'Wine prefix')):
                    self.assertIn(word, step)

    def test_the_optional_steps_never_name_the_windows_drive(self):
        for folder in ('/run/wootc/host', '/run/wootc/host/Witcher', '/run/wootc/bitlk-tmp/Witcher',
                       '/g/../run/wootc/host/Witcher'):
            with self.subTest(folder=folder):
                self.assertIsNone(self.shown(gameFolder=folder)['import'])

    def test_other_games_have_no_import_steps(self):
        game = self.movable()
        self.record(inventory(game))
        self.manifest({'entries': [self.prepared(game)]})
        self.assertIsNone(self.page()['groups'][0]['games'][0]['prepared'].get('import'))

    def test_the_epic_and_amazon_rows_are_unchanged(self):
        stores = [{**entry(name, name, sign_in=True), 'linuxTarget': 'heroic-' + name,
                   'path': '/run/wootc/host/' + name} for name in ('epic', 'amazon')]
        self.record(inventory(*stores, self.gog()))
        engine = self.engine()
        page = engine.page()
        rows = engine.store_rows(page)
        self.assertEqual(list(rows), ['epic', 'amazon', 'gog'])
        for name in ('epic', 'amazon'):
            self.assertEqual(rows[name], engine.store_row(page, name))
            self.assertEqual((rows[name]['canSignIn'], rows[name]['imports']), (True, []))
        self.assertEqual(page['signIn'], ['epic', 'amazon'])


class EpicTest(Fixture):
    """Sign-in and import of an Epic game, against a stub `flatpak`.
    AmazonTest runs the same cases with an Amazon game."""

    STORE, APP = 'epic', 'Min'
    CONFIG = 'config/heroic/legendaryConfig/legendary'
    VARIABLE, TOOL = 'LEGENDARY_CONFIG_PATH', 'legendary'
    RECORD_DIR = ''  # below CONFIG: where installed.json is
    FOLDER = 'for folder; do :; done'  # shell: the folder that `import` got
    UNUSABLE = ('not json', '[]', '{}', '{"Min": null}', '{"Min": {"install_path": 7}}')

    def listing(self, folder):
        """The content of installed.json for the game at this folder."""
        return json.dumps({self.APP: {'install_path': str(folder)}})

    def writes(self, folder):
        """Shell that writes that content. `folder` may be "$folder" (see FOLDER)."""
        text = self.listing('%s').replace('"', '\\"')
        return f'printf "{text}" "{folder}" > "{self.installed}"'

    def setUp(self):
        super().setUp()
        self.log = self.base / 'flatpak.log'
        self.game = {**entry(self.STORE, 'Hades', sign_in=True), 'linuxTarget': 'heroic-' + self.STORE,
                     'path': '/run/wootc/host/Hades', 'launcherId': self.APP}
        self.identifier = library.adopt.overlay.game_id(self.game)
        self.root = self.home / '.local/share/wootc/games' / self.identifier
        self.merged = self.root / 'merged'
        self.installed = self.home / '.var/app' / HEROIC / self.CONFIG / self.RECORD_DIR / 'installed.json'
        self.record(inventory(self.game))

    def prepared_epic(self, app=...):
        app = self.APP if app is ... else app
        self.merged.mkdir(parents=True, exist_ok=True)
        path = self.home / '.config/wootc/heroic-sideload.json'
        path.write_text(json.dumps({'version': 1, 'entries': [], self.STORE: [
            {'id': self.identifier, 'title': 'Hades', 'appName': app, 'gameFolder': '/run/wootc/host/Hades',
             'winePrefix': str(self.root / 'prefix')}]}))

    def engine(self, info='exit 0', grant=True, imports='record', mounted=True):
        if imports == 'record':  # what the tool leaves behind after an import
            self.installed.parent.mkdir(parents=True, exist_ok=True)
            imports = f'{self.FOLDER}; ' + self.writes('$folder')
        stub = self.base / 'flatpak'
        filesystems = GAMES if grant else ''
        stub.write_text(f"""#!/bin/sh
printf '%s\\037' "$@" >> "{self.log}"; echo >> "{self.log}"
case "$1" in
info) {info} ;;
override) printf '[Context]\\nfilesystems={filesystems};\\n' ;;
run) case "$*" in *" import "*) {imports} ;; esac ;;
esac
""")
        stub.chmod(0o755)
        return gui.GamesEngine(str(REPORT), env={**os.environ, 'HOME': str(self.home)}, flatpak=str(stub),
                               mounted=lambda parent, child: mounted)

    def calls(self):
        if not self.log.exists():
            return []
        return [line.split('\x1f')[:-1] for line in self.log.read_text().splitlines()]

    def runs(self):
        return [call for call in self.calls() if call[0] == 'run']

    def command(self, folder):
        config = f'{self.home}/.var/app/{HEROIC}/{self.CONFIG}'
        head = ['run', f'--env={self.VARIABLE}={config}',
                f'--command=/app/bin/heroic/resources/app.asar.unpacked/build/bin/x64/linux/{self.TOOL}',
                HEROIC, 'import']
        return head + ([self.APP, str(folder)] if self.STORE == 'epic' else ['--path', str(folder), self.APP])

    def row(self, **changes):
        engine = self.engine(**changes)
        return engine.store_row(engine.page(), self.STORE)

    def test_the_sign_in_button_needs_heroic(self):
        row = self.row()
        self.assertEqual((row['canSignIn'], row['imports']), (True, []))
        missing = self.row(info='exit 1')
        self.assertEqual((missing['canSignIn'], missing['imports']), (False, []))
        self.assertNotEqual(missing['detail'], row['detail'])

    def test_no_row_and_no_command_without_an_epic_game(self):
        (self.home / '.config/wootc/bridge-games.json').write_text(json.dumps(inventory(self.movable())))
        engine = self.engine()
        self.assertIsNone(engine.store_row(engine.page(), self.STORE))
        self.assertEqual(self.calls(), [])

    def test_sign_in_only_starts_heroic(self):
        with mock.patch.object(gui.subprocess, 'Popen') as start:
            self.assertEqual(self.engine().start_heroic()['state'], 'done')
        self.assertEqual(start.call_args.args[0][1:], ['run', HEROIC])
        self.assertFalse(start.call_args.kwargs.get('shell'))

    def test_a_prepared_epic_game_is_offered_for_import_not_for_sideload(self):
        self.prepared_epic()
        engine = self.engine()
        page = engine.page()
        game = page['groups'][0]['games'][0]
        self.assertFalse(game['canPrepare'])
        self.assertEqual(engine.store_row(page, self.STORE)['imports'], [
            {'id': self.identifier, 'title': 'Hades', 'winePrefix': str(self.root / 'prefix')}])
        self.assertIsNotNone(engine.heroic_row(page))
        self.assertEqual(self.row(info='exit 1')['imports'], [])

    def test_a_prepared_epic_game_shows_its_prefix_folder(self):
        self.prepared_epic()
        for info in ('exit 0', 'exit 1'):
            with self.subTest(info=info):
                shown = self.engine(info=info).page()['groups'][0]['games'][0]['prepared']
                self.assertEqual([value for _label, value in shown['values']], [str(self.root / 'prefix')])
                sideload = gui.GamesEngine._heroic_values(
                    'Hades', {'executable': '/g/a.exe', 'winePrefix': '/p', 'gameFolder': '/g'})
                self.assertNotEqual(shown['title'], sideload['title'])
                self.assertNotEqual(shown['instruction'], sideload['instruction'])

    def test_the_import_message_names_the_prefix_folder(self):
        self.prepared_epic()
        engine = self.engine()
        game = engine.store_row(engine.page(), self.STORE)['imports'][0]
        for detail in ('', 'the DLC note'):
            with self.subTest(detail=detail):
                heading, body = engine.imported_message(game, {'state': 'done', 'detail': detail})
                self.assertIn('Hades', heading)
                self.assertIn(str(self.root / 'prefix'), body)
                self.assertIn(detail, body)

    def test_import_runs_the_exact_command_on_the_merged_view(self):
        self.prepared_epic()
        self.assertEqual(self.engine().import_game(self.identifier), {'state': 'done', 'detail': ''})
        self.assertEqual(self.runs(), [self.command(self.merged)])

    def test_import_uses_the_native_copy(self):
        self.prepared_epic()
        (self.root / 'native').mkdir()
        (self.root / 'state.json').write_text(json.dumps({'nativeAt': 1}))
        self.assertEqual(self.engine(mounted=False).import_game(self.identifier)['state'], 'done')
        self.assertEqual(self.runs(), [self.command(self.root / 'native')])

    def assert_refused(self, **changes):
        result = self.engine(**changes).import_game(self.identifier)
        self.assertEqual(result['state'], 'failed')
        self.assertTrue(result['detail'])
        self.assertEqual(self.runs(), [])

    def test_a_bad_app_name_is_refused(self):
        for app in ('', None, 7, '-y', '--help', 'a b', 'a/b', 'a;b', 'a\n', 'é'):
            with self.subTest(app=app):
                self.prepared_epic(app)
                self.assert_refused()

    def test_import_needs_the_folder_grant(self):
        self.prepared_epic()
        self.assert_refused(grant=False)
        self.assert_refused(info='exit 1')

    def test_import_needs_the_game_mounted(self):
        self.prepared_epic()
        self.assert_refused(mounted=False)

    def test_a_linked_game_folder_is_refused(self):
        self.prepared_epic()
        self.merged.rmdir()
        self.merged.symlink_to(self.base)
        self.assert_refused()

    def test_a_failed_import_is_not_reported_as_done(self):
        self.prepared_epic()
        other = self.writes('/other')
        self.installed.parent.mkdir(parents=True)
        # legendary exits 0 for a missing sign-in or a wrong AppName: nothing is recorded.
        for imports in ('exit 1', 'exit 127', 'exit 0', other):
            with self.subTest(imports=imports):
                result = self.engine(imports=imports).import_game(self.identifier)
                self.assertEqual(result['state'], 'failed')
                self.assertTrue(result['detail'])

    def test_the_sign_in_button_does_not_depend_on_the_group(self):
        self.game['antiCheat'] = [{'name': 'EasyAntiCheat', 'linux': 'check'}]
        (self.home / '.config/wootc/bridge-games.json').write_text(json.dumps(inventory(self.game)))
        self.assertTrue(self.row()['canSignIn'])
        self.prepared_epic()
        row = self.row()
        self.assertEqual((row['canSignIn'], len(row['imports'])), (True, 1))

    def test_no_sign_in_button_for_an_epic_game_that_cannot_be_added(self):
        self.game['antiCheat'] = [{'name': 'Vanguard', 'linux': 'blocked'}]
        (self.home / '.config/wootc/bridge-games.json').write_text(json.dumps(inventory(self.game)))
        engine = self.engine()
        self.assertIsNone(engine.store_row(engine.page(), self.STORE))

    def records(self, folder):
        """Shell that writes what the tool records for a game at this folder."""
        self.installed.parent.mkdir(parents=True, exist_ok=True)
        return self.writes(folder)

    def test_a_recorded_game_is_imported_whatever_the_exit_code(self):
        # legendary records the base game, then asks about DLC and has no input.
        self.prepared_epic()
        result = self.engine(imports=self.records(self.merged) + '; exit 1').import_game(self.identifier)
        self.assertEqual(result['state'], 'done')
        self.assertTrue(result['detail'])

    def test_a_recorded_game_is_imported_when_the_command_times_out(self):
        self.prepared_epic()
        engine, run = self.engine(), subprocess.run

        def slow(command, **options):
            done = run(command, **options)
            if 'import' in command:
                raise subprocess.TimeoutExpired(command, 1)
            return done
        with mock.patch.object(gui.subprocess, 'run', slow):
            result = engine.import_game(self.identifier)
        self.assertEqual(result['state'], 'done')
        self.assertTrue(result['detail'])

    def test_a_game_that_heroic_has_at_another_folder_is_named(self):
        self.prepared_epic()
        other = self.base / 'Downloads/Hades'
        engine = self.engine(imports='exit 0')
        subprocess.run(['sh', '-c', self.records(other)], check=True)
        saved = self.installed.read_bytes()
        result = engine.import_game(self.identifier)
        self.assertEqual(result['state'], 'failed')
        self.assertIn(str(other), result['detail'])
        self.assertIn(str(self.merged), result['detail'])
        self.assertEqual(self.runs(), [])
        self.assertEqual(self.installed.read_bytes(), saved)

    def test_a_record_that_cannot_be_used_does_not_stop_the_import(self):
        self.prepared_epic()
        self.installed.parent.mkdir(parents=True)
        for text in self.UNUSABLE:
            with self.subTest(text=text):
                self.installed.write_text(text)
                self.assertEqual(self.engine().import_game(self.identifier)['state'], 'done')


class AmazonTest(EpicTest):
    STORE, APP = 'amazon', 'amzn1.adg.product.1'
    CONFIG = 'config/heroic/nile_config'
    VARIABLE, TOOL = 'NILE_CONFIG_PATH', 'nile'
    RECORD_DIR = 'nile'
    FOLDER = 'folder=$7'
    UNUSABLE = ('not json', '{}', '[null, 7, "x"]', '{"amzn1.adg.product.1": {"path": "/x"}}',
                '[{"id": "amzn1.adg.product.1"}]', '[{"id": "amzn1.adg.product.1", "path": 7}]',
                '[{"id": "another", "path": "/x"}]')

    def listing(self, folder):
        return json.dumps([{'id': 'another', 'path': '/x'}, {'id': self.APP, 'path': str(folder)}])

    def test_a_record_of_another_shape_is_not_success(self):
        self.prepared_epic()
        self.installed.parent.mkdir(parents=True)
        for text in (*self.UNUSABLE, json.dumps({self.APP: {'install_path': str(self.merged)}})):
            with self.subTest(text=text):
                result = self.engine(imports=f"printf '%s' '{text}' > \"{self.installed}\"").import_game(
                    self.identifier)
                self.assertEqual(result['state'], 'failed')
                self.assertIn('Amazon', result['detail'])

    def test_each_store_has_its_own_row(self):
        self.prepared_epic()
        engine = self.engine()
        page = engine.page()
        self.assertIsNone(engine.store_row(page, 'epic'))
        self.assertEqual(engine.store_row(page, 'amazon')['title'], 'Amazon Games')


class ButtonNameTest(unittest.TestCase):
    """GTK names a labelled button after its label, unless that relation is reset.
    CI has no GTK for Python, so this reads the source."""

    def setUp(self):
        self.tree = ast.parse(GUI.read_text(encoding='utf-8'))

    def blocks(self):
        for node in ast.walk(self.tree):
            for field in ('body', 'orelse', 'finalbody'):
                block = getattr(node, field, None)
                if isinstance(block, list):
                    yield block

    @staticmethod
    def named(statement):
        """The button that the statement names through the helper, or None."""
        call = getattr(statement, 'value', None)
        if isinstance(call, ast.Call) and ast.unparse(call.func) == 'self._name':
            return ast.unparse(call.args[0])

    def test_the_helper_drops_the_label_relation_before_it_names(self):
        helper, = (n for n in ast.walk(self.tree) if isinstance(n, ast.FunctionDef) and n.name == '_name')
        self.assertEqual([ast.unparse(statement) for statement in helper.body], [
            'button.reset_relation(Gtk.AccessibleRelation.LABELLED_BY)',
            'button.update_property([Gtk.AccessibleProperty.LABEL], [name])'])

    def test_every_new_label_is_followed_by_the_name(self):
        relabelled = 0
        for block in self.blocks():
            for statement, after in zip(block, [*block[1:], None]):
                call = getattr(statement, 'value', None)
                if isinstance(call, ast.Call) and getattr(call.func, 'attr', None) == 'set_label':
                    relabelled += 1
                    self.assertEqual(self.named(after), ast.unparse(call.func.value), ast.unparse(statement))
        self.assertTrue(relabelled)

    def test_every_new_button_is_named(self):
        created = 0
        for block in self.blocks():
            for index, statement in enumerate(block):
                if isinstance(statement, ast.Assign) and ast.unparse(statement.value).startswith('Gtk.Button('):
                    created += 1
                    self.assertIn(ast.unparse(statement.targets[0]),
                                  [self.named(later) for later in block[index + 1:]], ast.unparse(statement))
        self.assertTrue(created)

    def test_nothing_else_names_a_button(self):
        others = [ast.unparse(node.func.value) for node in ast.walk(self.tree)
                  if isinstance(node, ast.Call) and getattr(node.func, 'attr', None) == 'update_property']
        self.assertEqual(sorted(others), ['button', 'row'])  # the helper and _row


if __name__ == '__main__':
    unittest.main()
