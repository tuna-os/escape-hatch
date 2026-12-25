#!/usr/bin/env python3
"""Heroic sideload entries (issue #79, stage 4, first slice).

Run with: python3 tests/unit/test_games_adopt.py
A fake host tree stands in for /run/wootc/host and is made read-only. The mount
command is a recorder: no overlay is really mounted.
"""
import contextlib
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import pwd
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location(
    'wootc_games_adopt', ROOT / 'payload/migration/lib/wootc_games_adopt.py')
adopt = importlib.util.module_from_spec(spec)
spec.loader.exec_module(adopt)


def tree_digest(root):
    digest = hashlib.sha256()
    for path in sorted(Path(root).rglob('*')):
        digest.update(str(path.relative_to(root)).encode())
        if path.is_file():
            digest.update(path.read_bytes())
    return digest.hexdigest()


def entry(launcher, title, path, target='heroic-sideload', state='found', anti=(), executable=None, **extra):
    return {'launcher': launcher, 'title': title, 'launcherId': None, 'path': str(path),
            'windowsPath': None, 'executable': executable, 'linuxTarget': target,
            'state': state, 'antiCheat': list(anti), **extra}


class Adopt(unittest.TestCase):
    STORE = 'epic'  # AmazonAdopt runs every test with an Amazon game in its place

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.host, self.home = base / 'host', base / 'home'
        self.home.mkdir()
        # The tests run without root; test_games_overlay.py covers the check.
        privileged = mock.patch.object(adopt.overlay, 'can_read_trusted', lambda fd: True, create=True)
        privileged.start()
        self.addCleanup(privileged.stop)
        games = {}
        for name, exe in (('Hades', 'Hades.exe'), ('Itch', 'bin/Game.exe'), ('Epic', 'E.exe'),
                          ('Riot', 'R.exe'), ('Xbox', 'X.exe'), ('Eac', 'Eac.exe'),
                          ('Bad', 'a.exe'), ('Blk', 'B.exe'),
                          ('Gog', 'DOSBOX/dosbox.exe'), ('GogBad', 'G.exe'), ('GogOld', 'O.exe')):
            folder = self.host / 'Games' / name
            (folder / exe).parent.mkdir(parents=True)
            (folder / exe).write_bytes(b'MZ')
            games[name] = folder
        (self.host / 'outside.exe').write_bytes(b'MZ')
        eac = {'name': 'EasyAntiCheat', 'linux': 'check'}
        self.record = {'games': [
            entry('standalone', 'Hades', games['Hades'], executable='hades.EXE'),
            entry('itch', 'Itch', games['Itch'], executable='bin\\Game.exe'),
            entry(self.STORE, 'Epic', games['Epic'], target='heroic-' + self.STORE, executable='E.exe'),
            entry('riot', 'VALORANT', games['Riot'], target=None, state='blocked'),
            entry('xbox', 'Xbox', games['Xbox'], target=None, state='not-movable'),
            entry('standalone', 'Eac', games['Eac'], anti=[eac], executable='Eac.exe'),
            entry('standalone', 'Escape', games['Bad'], executable='..\\..\\outside.exe'),
            entry('standalone', 'Blk', games['Blk'], state='blocked',
                  anti=[{'name': 'Vanguard', 'linux': 'blocked'}], executable='B.exe'),
            entry('gog', 'Gog', games['Gog'], target='heroic-gog', executable='dosbox\\DOSBox.exe',
                  needsSignIn=True, arguments='-conf "..\\game.conf" -c exit', workingDir='dosbox'),
            entry('gog', 'GogBad', games['GogBad'], target='heroic-gog', executable='G.exe',
                  arguments=['not', 'text'], workingDir='..\\Gog'),
            # Written by an inventory from before `arguments` and `workingDir`.
            entry('gog', 'GogOld', games['GogOld'], target='heroic-gog', executable='O.exe'),
        ], 'saveFolders': []}
        config = self.home / '.config/wootc'
        config.mkdir(parents=True)
        (config / 'bridge-games.json').write_text(json.dumps(self.record))
        self.mounts = []
        self.before = tree_digest(self.host)
        for path in [self.host, *self.host.rglob('*')]:
            path.chmod(path.stat().st_mode & ~0o222)
        self.addCleanup(self.writable)

    def writable(self):
        for path in [self.host, *self.host.rglob('*')]:
            path.chmod(path.stat().st_mode | 0o700)

    def run_adopt(self, mounter=None, only=None):
        def record(options, target):
            self.mounts.append((options, target))
            self.up.add(os.path.realpath(target))

        def mounted(parent, child):
            return os.path.realpath(f'/proc/self/fd/{child}') in self.up
        self.up = set()
        return adopt.adopt(self.home, self.host, 'ann', mounter=mounter or record, mounted=mounted,
                           only=only)

    def id_of(self, title):
        return next(adopt.overlay.game_id(g) for g in self.record['games'] if g['title'] == title)

    def adopted(self):
        folder = self.home / adopt.overlay.GAMES
        return {p.name for p in folder.iterdir()} if folder.exists() else set()

    def home_files(self):
        return {str(p): (p.lstat().st_mtime_ns, p.read_bytes() if p.is_file() else None)
                for p in [self.home, *self.home.rglob('*')]}

    def epic_id(self):
        game = next(g for g in self.record['games'] if g['title'] == 'Epic')
        game['launcherId'] = 'Fn-App_1.0'
        (self.home / '.config/wootc/bridge-games.json').write_text(json.dumps(self.record))
        return adopt.overlay.game_id(game)

    def test_an_epic_game_is_prepared_by_its_id_outside_the_sideload_entries(self):
        identifier = self.epic_id()
        result = self.run_adopt(only=identifier)
        self.assertEqual(result['entries'], [])
        self.assertEqual([(e['id'], e['appName']) for e in result[self.STORE]], [(identifier, 'Fn-App_1.0')])
        self.assertEqual(Path(result[self.STORE][0]['gameFolder']).name, 'merged')
        self.assertEqual(self.adopted(), {identifier})
        self.assertEqual(len(self.mounts), 1)
        self.assertEqual(tree_digest(self.host), self.before)

    def test_a_run_without_an_id_leaves_epic_alone(self):
        self.epic_id()
        result = self.run_adopt()
        self.assertEqual(result[self.STORE], [])
        self.assertNotIn('Epic', [e['title'] for e in result['entries'] + result['skipped']])

    def test_a_prepared_epic_game_stays_listed_after_other_runs(self):
        identifier = self.epic_id()
        self.run_adopt(only=identifier)
        for only in (self.id_of('Itch'), None):
            with self.subTest(only=only):
                result = self.run_adopt(only=only)
                self.assertEqual([e['id'] for e in result[self.STORE]], [identifier])
                self.assertNotIn('Epic', [e['title'] for e in result['entries']])

    def test_a_prepared_epic_game_comes_back_after_a_run_that_skipped_it(self):
        identifier = self.epic_id()
        self.run_adopt(only=identifier)
        self.writable()
        folder, away = self.host / 'Games/Epic', self.host / 'Games/Epic.away'

        def refuse(options, target):
            raise OSError(1, 'Operation not permitted')
        for why in ('no folder', 'changed', 'no mount'):
            with self.subTest(why=why):
                if why == 'no folder':
                    folder.rename(away)
                elif why == 'changed':
                    (folder / 'patch.pak').write_bytes(b'new')
                result = self.run_adopt(refuse if why == 'no mount' else None, only=None if why == 'no mount'
                                        else self.id_of('Itch'))
                self.assertEqual(result[self.STORE], [])
                self.assertIn('Epic', [s['title'] for s in result['skipped']])
                if why == 'no folder':
                    away.rename(folder)
                elif why == 'changed':
                    (folder / 'patch.pak').unlink()
                result = self.run_adopt(only=self.id_of('Itch'))
                self.assertEqual([e['id'] for e in result[self.STORE]], [identifier])

    def test_an_epic_game_that_was_set_aside_comes_back_when_it_is_prepared_again(self):
        identifier = self.epic_id()
        self.run_adopt(only=identifier)
        adopt.overlay.fresh(self.home, self.host, identifier)
        self.assertEqual(self.run_adopt(only=self.id_of('Itch'))[self.STORE], [])
        self.run_adopt()  # prepares every game again
        self.assertEqual([e['id'] for e in self.run_adopt()[self.STORE]], [identifier])

    def test_an_epic_request_that_could_not_be_mounted_is_remembered(self):
        identifier = self.epic_id()

        def refuse(options, target):
            raise OSError(1, 'Operation not permitted')
        with self.assertRaises(ValueError):
            self.run_adopt(refuse, only=identifier)
        self.assertEqual([e['id'] for e in self.run_adopt()[self.STORE]], [identifier])

    def test_an_epic_request_that_prepared_nothing_is_not_remembered(self):
        identifier = self.epic_id()
        self.writable()
        (self.host / 'Games/Epic').rename(self.host / 'Games/Epic.away')
        with self.assertRaises(ValueError):
            self.run_adopt(only=identifier)
        (self.host / 'Games/Epic.away').rename(self.host / 'Games/Epic')
        self.assertEqual(self.run_adopt()[self.STORE], [])

    def test_a_manifest_without_the_store_keys_still_works(self):
        identifier = self.epic_id()
        (self.home / adopt.MANIFEST).write_text(json.dumps({'version': 1, 'entries': [], 'skipped': []}))
        self.assertEqual(self.run_adopt()[self.STORE], [])
        self.assertEqual([e['id'] for e in self.run_adopt(only=identifier)[self.STORE]], [identifier])

    def test_one_id_adopts_only_that_game(self):
        result = self.run_adopt(only=self.id_of('Itch'))
        self.assertEqual([e['title'] for e in result['entries']], ['Itch'])
        self.assertEqual(result['skipped'], [])
        self.assertEqual(self.adopted(), {self.id_of('Itch')})
        self.assertEqual(len(self.mounts), 1)
        self.assertEqual(json.loads((self.home / adopt.MANIFEST).read_text()), result)
        self.assertEqual(tree_digest(self.host), self.before)

    def test_a_second_id_keeps_the_first_entry(self):
        first = self.run_adopt(only=self.id_of('Itch'))['entries']
        state = self.home / adopt.overlay.GAMES / self.id_of('Itch') / 'state.json'
        saved = state.read_bytes()
        result = self.run_adopt(only=self.id_of('Gog'))
        self.assertEqual({e['title'] for e in result['entries']}, {'Itch', 'Gog'})
        self.assertIn(first[0], result['entries'])
        self.assertEqual(state.read_bytes(), saved)  # the first game is not prepared again
        self.assertEqual(self.adopted(), {self.id_of('Itch'), self.id_of('Gog')})

    def test_a_second_id_keeps_a_native_copy(self):
        self.run_adopt(only=self.id_of('Hades'))
        adopt.overlay.native(self.home, self.host)
        result = self.run_adopt(only=self.id_of('Gog'))
        folders = {e['title']: Path(e['gameFolder']).name for e in result['entries']}
        self.assertEqual(folders, {'Hades': 'native', 'Gog': 'merged'})

    def test_an_id_that_cannot_be_adopted_is_refused_and_changes_nothing(self):
        before = self.home_files()
        for only in ('unknown-0123456789', '', '../escape', '-x', 'Hades',
                     self.id_of('Blk'), self.id_of('VALORANT'), self.id_of('Xbox')):
            with self.subTest(only=only):
                with self.assertRaises(ValueError) as caught:
                    self.run_adopt(only=only)
                self.assertTrue(str(caught.exception))
                self.assertEqual(self.home_files(), before)

    def test_an_id_without_an_entry_fails_with_the_reason(self):
        self.run_adopt(only=self.id_of('Itch'))

        def refuse(options, target):
            raise OSError(1, 'Operation not permitted')
        with self.assertRaisesRegex(ValueError, 'mounted'):
            self.run_adopt(refuse, only=self.id_of('Hades'))
        self.writable()
        shutil.rmtree(self.host / 'Games/Eac')
        with self.assertRaisesRegex(ValueError, 'not a folder'):
            self.run_adopt(only=self.id_of('Eac'))
        self.assertNotIn(self.id_of('Eac'), self.adopted())
        listed = json.loads((self.home / adopt.MANIFEST).read_text())
        self.assertNotIn('Eac', json.dumps(listed))  # never adopted, so not listed
        # Hades kept its layer when the mount failed; this time it is mounted.
        self.assertEqual({e['title'] for e in listed['entries']}, {'Itch', 'Hades'})

    def test_a_failed_preparation_gives_its_own_reason(self):
        state = self.home / adopt.overlay.GAMES / self.id_of('Hades') / 'state.json'
        state.parent.mkdir(parents=True)
        state.write_text('broken')
        with self.assertRaisesRegex(ValueError, 'state.json'):
            self.run_adopt(only=self.id_of('Hades'))

    def test_another_game_that_windows_changed_is_skipped_with_that_reason(self):
        self.run_adopt(only=self.id_of('Hades'))
        self.writable()
        (self.host / 'Games/Hades/patch.pak').write_bytes(b'new')
        result = self.run_adopt(only=self.id_of('Itch'))
        self.assertEqual([e['title'] for e in result['entries']], ['Itch'])
        self.assertEqual([s['title'] for s in result['skipped']], ['Hades'])
        reason = result['skipped'][0]['reason']
        self.assertIn('changed on Windows', reason)
        for command in ('fresh', 'prepare'):
            self.assertIn(f"wootc-games-overlay {command} ann {self.id_of('Hades')}", reason)

    def test_another_game_that_was_set_aside_is_not_prepared_again(self):
        self.run_adopt(only=self.id_of('Hades'))
        adopt.overlay.fresh(self.home, self.host, self.id_of('Hades'))
        result = self.run_adopt(only=self.id_of('Itch'))
        self.assertEqual([s['title'] for s in result['skipped']], ['Hades'])
        self.assertNotIn('changed on Windows', result['skipped'][0]['reason'])
        state = json.loads((self.home / adopt.overlay.GAMES / self.id_of('Hades') / 'state.json').read_text())
        self.assertEqual(state['status'], 'fresh')

    def test_command_line_passes_the_id_and_reports_a_refusal(self):
        account = types.SimpleNamespace(pw_dir=str(self.home), pw_name='ann',
                                        pw_uid=os.getuid(), pw_gid=os.getgid())
        script = ROOT / 'payload/migration/lib/wootc_games_adopt.py'
        with mock.patch.object(adopt.pwd, 'getpwnam', return_value=account), \
                mock.patch.object(adopt, 'adopt', return_value={}) as called, \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(adopt.main(['ann']), 0)
            self.assertIsNone(called.call_args.kwargs['only'])
            self.assertEqual(adopt.main(['ann', 'game-1']), 0)
            self.assertEqual(called.call_args.kwargs['only'], 'game-1')
            for argv in ([], ['ann', 'a', 'b']):
                self.assertEqual(adopt.main(argv), 2)
        user = pwd.getpwuid(os.getuid()).pw_name
        done = subprocess.run([sys.executable, str(script), user, '../x'], capture_output=True, text=True)
        self.assertEqual(done.returncode, 1)
        self.assertTrue(json.loads(done.stdout)['failed'][0]['error'])

    def test_game_whose_overlay_did_not_mount_is_skipped(self):
        def refuse(options, target):
            raise OSError(1, 'Operation not permitted')
        result = self.run_adopt(refuse)
        self.assertEqual(result['entries'], [])
        self.assertEqual({s['title'] for s in result['skipped']}, 
                         {'Hades', 'Itch', 'Eac', 'Escape', 'Blk', 'Gog', 'GogBad', 'GogOld'})

    def test_game_with_a_native_copy_points_at_native_without_mounting(self):
        self.run_adopt()
        adopt.overlay.native(self.home, self.host)
        result = self.run_adopt(mounter=lambda o, t: self.fail('mounted'))
        hades = [e for e in result['entries'] if e['title'] == 'Hades'][0]
        self.assertTrue(hades['gameFolder'].endswith('/native'))
        self.assertIn('/native/', hades['executable'])

    def test_executable_missing_from_the_native_copy_is_not_reported(self):
        # A game that deleted its .exe on Linux still has it in the Windows folder.
        first = {e['title']: e for e in self.run_adopt()['entries']}
        adopt.overlay.native(self.home, self.host)
        native = Path(first['Hades']['winePrefix']).parent / 'native'
        (native / 'Hades.exe').unlink()
        hades = {e['title']: e for e in self.run_adopt()['entries']}['Hades']
        self.assertEqual(hades['gameFolder'], str(native))
        self.assertIsNone(hades['executable'])
        self.assertTrue(hades['needsExecutable'])

    def test_deleted_native_copy_falls_back_to_the_overlay(self):
        first = {e['title']: e for e in self.run_adopt()['entries']}
        adopt.overlay.native(self.home, self.host)
        shutil.rmtree(Path(first['Hades']['winePrefix']).parent / 'native')
        hades = {e['title']: e for e in self.run_adopt()['entries']}['Hades']
        self.assertTrue(hades['gameFolder'].endswith('/merged'))
        self.assertIn('/merged/', hades['executable'])

    def test_copied_game_stays_listed_after_windows_is_gone(self):
        self.run_adopt()
        adopt.overlay.native(self.home, self.host)
        self.writable()
        shutil.rmtree(self.host / 'Games')

        def refuse(options, target):
            raise OSError(1, 'Operation not permitted')
        result = self.run_adopt(mounter=refuse)
        by_title = {e['title']: e for e in result['entries']}
        for title in ('Hades', 'Itch', 'Eac'):
            self.assertIn(title, by_title)
            found = by_title[title]
            self.assertTrue(found['gameFolder'].endswith('/native'), title)
            self.assertIsNotNone(found['executable'], title)
            self.assertIn('/native/', found['executable'], title)
            self.assertFalse(found['needsExecutable'], title)

    def test_only_sideload_games_that_can_move_are_emitted(self):
        result = self.run_adopt()
        titles = {e['title'] for e in result['entries']}
        self.assertEqual(titles, {'Hades', 'Itch', 'Eac', 'Escape', 'Gog', 'GogBad', 'GogOld'})
        self.assertNotIn('Blk', titles)
        self.assertNotIn('Epic', titles)
        reasons = {s['title'] for s in result['skipped']}
        self.assertEqual(reasons, {'Blk'})

    def test_executable_is_in_merged_view_never_in_lower_layer(self):
        result = self.run_adopt()
        by_title = {e['title']: e for e in result['entries']}
        for found in result['entries']:
            self.assertEqual(Path(found['gameFolder']), Path(found['winePrefix']).parent / 'merged')
            self.assertNotIn(str(self.host), found['gameFolder'] + str(found['executable']))
        hades = by_title['Hades']
        self.assertEqual(hades['executable'], str(Path(hades['gameFolder']) / 'Hades.exe'))
        self.assertEqual(by_title['Itch']['executable'], str(Path(by_title['Itch']['gameFolder']) / 'bin/Game.exe'))
        self.assertTrue(Path(hades['winePrefix']).is_dir())
        self.assertTrue(self.mounts)

    def test_executable_that_climbs_out_is_not_used(self):
        escape = {e['title']: e for e in self.run_adopt()['entries']}['Escape']
        self.assertIsNone(escape['executable'])
        self.assertTrue(escape['needsExecutable'])

    def check_gog(self, found, view):
        folder = Path(found['winePrefix']).parent / view
        self.assertEqual(found['launcher'], 'gog')
        self.assertEqual(found['gameFolder'], str(folder))
        self.assertEqual(found['executable'], str(folder / 'DOSBOX/dosbox.exe'))
        self.assertEqual(found['arguments'], '-conf "..\\game.conf" -c exit')
        self.assertEqual(found['workingFolder'], str(folder / 'DOSBOX'))
        self.assertFalse(found['needsExecutable'])

    def test_gog_game_keeps_its_start_task_in_both_views(self):
        first = {e['title']: e for e in self.run_adopt()['entries']}
        self.check_gog(first['Gog'], 'merged')
        adopt.overlay.native(self.home, self.host)
        second = {e['title']: e for e in self.run_adopt()['entries']}
        self.check_gog(second['Gog'], 'native')
        self.assertEqual(first['Gog']['id'], second['Gog']['id'])
        self.assertEqual(tree_digest(self.host), self.before)

    def test_unsafe_start_values_are_null_and_the_game_stays(self):
        found = {e['title']: e for e in self.run_adopt()['entries']}['GogBad']
        self.assertIsNone(found['workingFolder'])
        self.assertIsNone(found['arguments'])
        self.assertTrue(found['executable'].endswith('/merged/G.exe'))

    def test_record_without_start_values_still_works(self):
        by_title = {e['title']: e for e in self.run_adopt()['entries']}
        for title, launcher in (('GogOld', 'gog'), ('Hades', 'standalone')):
            self.assertEqual(by_title[title]['launcher'], launcher)
            self.assertIsNone(by_title[title]['arguments'])
            self.assertIsNone(by_title[title]['workingFolder'])
            self.assertIsNotNone(by_title[title]['executable'])

    def test_working_folder_must_be_a_real_folder_of_the_game(self):
        folder = Path(self.tmp.name) / 'game'
        (folder / 'Data').mkdir(parents=True)
        (folder / 'file').write_bytes(b'')
        (folder / 'link').symlink_to(self.host)
        game = {'windowsPath': 'C:\\GOG Games\\Game'}
        for raw, parts in (('data', ['Data']), ('C:\\gog games\\Game\\Data', ['Data']), ('.', []),
                           ('C:\\Windows', None), ('Data\\..\\..', None), ('link', None), ('file', None),
                           ('absent', None), ('', None), (7, None), (None, None)):
            with self.subTest(raw=raw):
                self.assertEqual(adopt.relative_folder({**game, 'workingDir': raw}, folder), parts)

    def test_check_flag_is_carried_through(self):
        by_title = {e['title']: e for e in self.run_adopt()['entries']}
        self.assertEqual(by_title['Eac']['check'], ['EasyAntiCheat'])
        self.assertEqual(by_title['Hades']['check'], [])

    def test_manifest_is_written_and_windows_is_untouched(self):
        result = self.run_adopt()
        written = json.loads((self.home / '.config/wootc/heroic-sideload.json').read_text())
        self.assertEqual(written, result)
        self.assertEqual(written['version'], 1)
        self.assertEqual(tree_digest(self.host), self.before)
        self.assertFalse((self.home / '.config/heroic').exists())

    def test_stale_game_is_skipped_until_fresh(self):
        self.run_adopt()
        self.writable()
        (self.host / 'Games/Hades/patch.pak').write_bytes(b'new')
        result = self.run_adopt()
        self.assertNotIn('Hades', {e['title'] for e in result['entries']})
        self.assertIn('Hades', {s['title'] for s in result['skipped']})


class AmazonAdopt(Adopt):
    STORE = 'amazon'


if __name__ == '__main__':
    unittest.main()
