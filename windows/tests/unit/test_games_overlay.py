#!/usr/bin/env python3
"""Game overlay and prefix (issue #79, stage 3): inventory -> per-game overlayfs + prefix.

Run with: python3 tests/unit/test_games_overlay.py
A fake host tree stands in for /run/wootc/host. The mount command is a recorder:
no overlay is really mounted. The host tree is made read-only, so any write fails.
"""
import contextlib
import errno
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile
import types
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location(
    'wootc_games_overlay', ROOT / 'payload/migration/lib/wootc_games_overlay.py')
overlay = importlib.util.module_from_spec(spec)
spec.loader.exec_module(overlay)


def tree_digest(root):
    digest = hashlib.sha256()
    for path in sorted(Path(root).rglob('*')):
        digest.update(str(path.relative_to(root)).encode())
        if path.is_file():
            digest.update(path.read_bytes())
    return digest.hexdigest()


class Overlay(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.host = base / 'host'
        self.home = base / 'home'
        self.home.mkdir()
        self.game = self.host / 'Games' / 'Hades'
        self.game.mkdir(parents=True)
        (self.game / 'Hades.exe').write_bytes(b'MZ')
        (self.game / 'data.pak').write_bytes(b'x' * 100)
        saves = self.host / 'Users' / 'Ann' / 'Saved Games' / 'Hades'
        saves.mkdir(parents=True)
        (saves / 'Profile1.sav').write_bytes(b'save-one')
        other = self.host / 'Users' / 'Ann' / 'Saved Games' / 'Other'
        other.mkdir()
        (other / 'x.sav').write_bytes(b'nope')
        config = self.home / '.config/wootc'
        config.mkdir(parents=True)
        self.record = {'games': [
            {'launcher': 'standalone', 'title': 'Hades', 'launcherId': None, 'path': str(self.game),
             'state': 'found', 'antiCheat': [], 'linuxTarget': 'Heroic'},
            {'launcher': 'riot', 'title': 'VALORANT', 'path': str(self.host / 'Riot'),
             'state': 'blocked', 'antiCheat': []},
            {'launcher': 'epic', 'title': 'Outside', 'launcherId': 'o', 'path': str(base / 'elsewhere'),
             'state': 'found', 'antiCheat': []},
        ], 'saveFolders': [
            {'path': str(saves), 'windowsPath': 'C:\\Users\\Ann\\Saved Games\\Hades'},
            {'path': str(other), 'windowsPath': 'C:\\Users\\Ann\\Saved Games\\Other'},
        ]}
        (config / 'bridge-games.json').write_text(json.dumps(self.record))
        (base / 'elsewhere').mkdir()
        # The tests run without root; the check itself has its own tests below.
        privileged = mock.patch.object(overlay, 'can_read_trusted', lambda fd: True, create=True)
        privileged.start()
        self.addCleanup(privileged.stop)
        self.mounts = []
        self.before = tree_digest(self.host)
        for path in [self.host, *self.host.rglob('*')]:
            path.chmod(path.stat().st_mode & ~0o222)
        self.addCleanup(self.writable)

    def writable(self):
        for path in [self.host, *self.host.rglob('*')]:
            path.chmod(path.stat().st_mode | 0o700)

    def record_mount(self, options, target):
        # The command carries /proc/self/fd/N paths; resolve them while the fds are open.
        def resolve(match):
            return os.readlink(match.group(0))
        pattern = re.compile(r'/proc/self/fd/\d+')
        self.mounts.append((pattern.sub(resolve, options), pattern.sub(resolve, target)))

    def run_prepare(self):
        return overlay.prepare(self.home, self.host, 'ann')

    def test_game_on_the_unlocked_bitlocker_drive_is_adopted(self):
        # wootc-mount-user-dirs mounts an encrypted C: beside the host view, and
        # the inventory records paths there. The host view is then another volume.
        other = Path(self.tmp.name) / 'host-view'
        other.mkdir()
        with mock.patch.object(overlay, 'BITLOCKER_VIEW', str(self.host), create=True):
            with mock.patch.object(overlay.os.path, 'ismount', lambda path: str(path) == str(self.host)):
                result = overlay.prepare(self.home, other, 'ann')
                self.assertEqual([g['title'] for g in result['games']], ['Hades'])
                self.assertEqual(len(result['games'][0]['saves']), 1)
            # A plain folder at that path is not the Windows drive.
            with mock.patch.object(overlay.os.path, 'ismount', lambda path: False):
                self.assertEqual(overlay.prepare(self.home, other, 'ann')['games'], [])

    def test_unlocked_bitlocker_drive_is_mounted_for_writable_layers(self):
        # Without umask=000 ntfs3 shows root-owned 0755 folders, and the overlay
        # takes its folder modes from there: the user could not save in a game folder.
        source = (ROOT / 'payload/migration/wootc-mount-user-dirs').read_text(encoding='utf-8')
        body = re.search(r'^find_bitlocker_profiles\(\) \{\n.*?^\}', source, re.M | re.S).group(0)
        body = body.replace('/dev/sd*[0-9] /dev/nvme*n*p* /dev/vd*[0-9]', '/dev/test1').replace(
            '[[ -b "$dev" ]]', 'true').replace('/run/wootc/bitlk-tmp', self.tmp.name + '/bitlk')
        stubs = '''
            HOST=/nonexistent WOOTC_ETC=/nonexistent
            log() { :; }; warn() { :; }; seal_bitlocker_key() { :; }
            bitlocker_key_file() { echo key; }; bitlocker_key_material() { echo key; }
            bitlocker_recovery_password() { cat; }; blkid() { echo BitLocker; }
            cryptsetup() { echo bitlkOpen; }
            mount() { echo "$*" >&3; return 1; }
        '''
        done = subprocess.run(['bash', '-c', stubs + body + '\nfind_bitlocker_profiles 3>&1 >/dev/null'],
                              capture_output=True, text=True, check=True)
        options = [line.split()[3].split(',') for line in done.stdout.splitlines() if line.startswith('-t ntfs3 ')]
        self.assertEqual(len(options), 2, done.stdout + done.stderr)
        for option in options:
            self.assertIn('ro', option)
            self.assertIn('umask=000', option)

    def test_umount_holds_no_open_file_on_the_mount(self):
        # An open descriptor below the mount makes umount2 fail with EBUSY.
        entry = self.run_prepare()['games'][0]
        merged = os.path.realpath(self.home / '.local/share/wootc/games' / entry['id'] / 'merged')
        targets = []

        def unmounter(target):
            targets.append(os.path.realpath(target))
            for fd in os.listdir('/proc/self/fd'):
                with contextlib.suppress(FileNotFoundError):
                    self.assertNotEqual(os.readlink(f'/proc/self/fd/{fd}'), merged)
        done = overlay.umount(self.home, unmounter=unmounter, mounted=lambda parent, child: True)
        self.assertEqual((done, targets), ([entry['id']], [merged]))

    def test_prepare_builds_layers_and_prefix_without_touching_windows(self):
        result = self.run_prepare()
        self.assertEqual([g['title'] for g in result['games']], ['Hades'])
        entry = result['games'][0]
        root = self.home / '.local/share/wootc/games' / entry['id']
        self.assertTrue((root / 'upper').is_dir())
        self.assertTrue((root / 'work').is_dir())
        self.assertEqual(entry['status'], 'ready')
        saved = root / 'prefix/drive_c/users/ann/Saved Games/Hades/Profile1.sav'
        self.assertEqual(saved.read_bytes(), b'save-one')
        self.assertFalse(saved.is_symlink())
        self.assertFalse((root / 'prefix/drive_c/users/ann/Saved Games/Other').exists())
        self.assertEqual(tree_digest(self.host), self.before)
        self.assertTrue(root.joinpath('state.json').is_file())

    def test_mount_uses_host_as_lower_and_home_for_upper_and_work(self):
        entry = self.run_prepare()['games'][0]
        root = self.home / '.local/share/wootc/games' / entry['id']
        overlay.mount(self.home, self.host, mounter=self.record_mount)
        self.assertEqual(len(self.mounts), 1)
        options, target = self.mounts[0]
        self.assertIn('lowerdir=' + str(self.game), options)
        self.assertIn('upperdir=' + str(root / 'upper'), options)
        self.assertIn('workdir=' + str(root / 'work'), options)
        self.assertIn('redirect_dir=off,metacopy=off', options)
        self.assertEqual(target, str(root / 'merged'))
        self.assertEqual(tree_digest(self.host), self.before)

    def test_rerun_keeps_linux_saves_and_upper(self):
        entry = self.run_prepare()['games'][0]
        root = self.home / '.local/share/wootc/games' / entry['id']
        saved = root / 'prefix/drive_c/users/ann/Saved Games/Hades/Profile1.sav'
        saved.write_bytes(b'played-on-linux')
        (root / 'upper/settings.ini').write_text('k=v')
        again = self.run_prepare()['games'][0]
        self.assertEqual(again['status'], 'ready')
        self.assertEqual(saved.read_bytes(), b'played-on-linux')
        self.assertTrue((root / 'upper/settings.ini').exists())

    def test_failed_save_copy_is_recorded_with_its_reason(self):
        publish = overlay.safety.Home.publish

        def refuse_sources(home, relative, source=None, **kwargs):
            if source is not None:
                raise OSError(errno.EIO, 'input/output error ' + 'x' * 500)
            return publish(home, relative, source=source, **kwargs)
        with mock.patch.object(overlay.safety.Home, 'publish', refuse_sources):
            entry = self.run_prepare()['games'][0]
        self.assertEqual(entry['saves'], [])
        [skip] = entry['savesSkipped']
        self.assertEqual(skip['path'], 'C:\\Users\\Ann\\Saved Games\\Hades')
        self.assertIn('OSError', skip['reason'])
        self.assertLessEqual(len(skip['reason']), 200)
        state = self.home / '.local/share/wootc/games' / entry['id'] / 'state.json'
        self.assertEqual(json.loads(state.read_text())['savesSkipped'], [skip])

    @contextlib.contextmanager
    def unlistable_save_subfolder(self):
        """Ann's save gets a subfolder that cannot be listed, and a readable later one."""
        saves = self.host / 'Users/Ann/Saved Games/Hades'
        self.writable()
        for name in ('a-bad', 'slot1'):
            (saves / name).mkdir()
            (saves / name / 's.sav').write_bytes(name.encode())
        scandir = os.scandir

        def refuse(path='.'):
            if str(path).endswith('a-bad'):
                raise PermissionError(errno.EACCES, 'denied', str(path))
            return scandir(path)
        with mock.patch.object(overlay.os, 'scandir', refuse):
            yield

    @contextlib.contextmanager
    def failing_save_copy(self):
        publish = overlay.safety.Home.publish

        def refuse_sources(home, relative, source=None, **kwargs):
            if source is not None:
                raise OSError(errno.EIO, 'input/output error')
            return publish(home, relative, source=source, **kwargs)
        with mock.patch.object(overlay.safety.Home, 'publish', refuse_sources):
            yield

    def saved_state(self, entry):
        return json.loads((self.home / '.local/share/wootc/games' / entry['id'] / 'state.json').read_text())

    def assert_still_incomplete(self, entry, reason):
        state = self.saved_state(entry)
        self.assertEqual(state.get('saves', []), [])
        [skip] = state['savesSkipped']
        self.assertIn(reason, skip['reason'])

    def test_unlistable_subfolder_does_not_stop_the_rest_of_the_save(self):
        with self.unlistable_save_subfolder():
            entry = self.run_prepare()['games'][0]
        root = self.home / '.local/share/wootc/games' / entry['id']
        copied = root / 'prefix/drive_c/users/ann/Saved Games/Hades'
        self.assertEqual((copied / 'Profile1.sav').read_bytes(), b'save-one')
        self.assertEqual((copied / 'slot1/s.sav').read_bytes(), b'slot1')
        self.assert_still_incomplete(entry, 'PermissionError')

    def test_incomplete_save_stays_recorded_on_the_next_prepare(self):
        with self.failing_save_copy():
            self.run_prepare()
        for _ in range(2):
            entry = self.run_prepare()['games'][0]
            self.assert_still_incomplete(entry, 'input/output error')

    def test_incomplete_save_is_copied_again_after_its_folder_is_deleted(self):
        with self.failing_save_copy():
            entry = self.run_prepare()['games'][0]
        root = self.home / '.local/share/wootc/games' / entry['id']
        shutil.rmtree(root / 'prefix/drive_c/users/ann/Saved Games/Hades')
        entry = self.run_prepare()['games'][0]
        self.assertEqual(len(entry['saves']), 1)
        self.assertEqual(entry['savesSkipped'], [])
        self.assertNotIn('savesIncomplete', self.saved_state(entry))

    def test_incomplete_save_survives_a_stale_and_a_fresh_game(self):
        with self.failing_save_copy():
            entry = self.run_prepare()['games'][0]
        self.writable()
        (self.game / 'data.pak').write_bytes(b'y' * 200)  # Windows updated the game
        stale = self.run_prepare()['games'][0]
        self.assertEqual(stale['status'], 'stale')
        self.assert_still_incomplete(entry, 'input/output error')
        overlay.fresh(self.home, self.host, entry['id'])
        entry = self.run_prepare()['games'][0]
        self.assert_still_incomplete(entry, 'input/output error')

    def test_malformed_incomplete_record_does_not_stop_prepare(self):
        entry = self.run_prepare()['games'][0]
        path = self.home / '.local/share/wootc/games' / entry['id'] / 'state.json'
        destination = entry['saves'][0]
        for value in ('text', [1], {destination: 7}):
            path.write_text(json.dumps({**entry, 'savesIncomplete': value}))
            result = self.run_prepare()
            self.assertEqual((result['failed'], len(result['games'])), ([], 1), value)

    def test_second_windows_user_does_not_report_an_incomplete_folder_as_copied(self):
        self.writable()
        bob = self.host / 'Users/Bob/Saved Games/Hades'
        bob.mkdir(parents=True)
        self.record['saveFolders'].append({'path': str(bob), 'windowsPath': 'C:\\Users\\Bob\\Saved Games\\Hades'})
        (self.home / '.config/wootc/bridge-games.json').write_text(json.dumps(self.record))
        with self.failing_save_copy():
            entry = self.run_prepare()['games'][0]
        self.assertEqual(entry['saves'], [])
        self.assertEqual(len(entry['savesSkipped']), 2)

    def test_matching_save_folder_missing_on_windows_is_recorded(self):
        self.record['saveFolders'][0]['path'] = str(self.host / 'gone' / 'Hades')
        (self.home / '.config/wootc/bridge-games.json').write_text(json.dumps(self.record))
        entry = self.run_prepare()['games'][0]
        self.assertEqual(entry['saves'], [])
        self.assertEqual(len(entry['savesSkipped']), 1)

    def test_changed_lower_layer_blocks_old_upper_until_fresh(self):
        entry = self.run_prepare()['games'][0]
        root = self.home / '.local/share/wootc/games' / entry['id']
        (root / 'upper/settings.ini').write_text('k=v')
        self.writable()
        (self.game / 'data.pak').write_bytes(b'y' * 200)  # Windows updated the game
        stale = self.run_prepare()['games'][0]
        self.assertEqual(stale['status'], 'stale')
        overlay.mount(self.home, self.host, mounter=self.record_mount)
        self.assertEqual(self.mounts, [])
        overlay.fresh(self.home, self.host, entry['id'])
        self.assertFalse((root / 'upper/settings.ini').exists())
        self.assertEqual(self.run_prepare()['games'][0]['status'], 'ready')
        overlay.mount(self.home, self.host, mounter=self.record_mount)
        self.assertEqual(len(self.mounts), 1)

    def test_game_outside_host_is_refused(self):
        result = self.run_prepare()
        self.assertNotIn('Outside', [g['title'] for g in result['games']])
        self.assertTrue(any(s['title'] == 'Outside' for s in result['skipped']))

    def test_lower_path_with_option_separator_is_refused(self):
        bad = self.host / 'Games' / 'a,b'
        self.writable()
        bad.mkdir()
        self.record['games'][0]['path'] = str(bad)
        (self.home / '.config/wootc/bridge-games.json').write_text(json.dumps(self.record))
        self.assertEqual(self.run_prepare()['games'], [])

    def test_umount_unmounts_only_mounted_overlays(self):
        entry = self.run_prepare()['games'][0]
        root = self.home / '.local/share/wootc/games' / entry['id']
        calls = []

        def unmount(target):
            calls.append(os.path.realpath(target))
        overlay.umount(self.home, unmounter=unmount)
        self.assertEqual(calls, [])
        overlay.umount(self.home, unmounter=unmount, mounted=lambda parent, child: True)
        self.assertEqual(calls, [str(root / 'merged')])

    def test_created_inodes_belong_to_the_user_and_fingerprint_sees_every_file(self):
        entry = self.run_prepare()['games'][0]
        root = self.home / '.local/share/wootc/games' / entry['id']
        for path in root.rglob('*'):
            self.assertEqual(path.lstat().st_uid, os.getuid())
        before = overlay.fingerprint(self.game)
        self.writable()
        deep = self.game / 'a' / 'b'
        deep.mkdir(parents=True)
        (deep / 'late.bin').write_bytes(b'1')
        self.assertNotEqual(overlay.fingerprint(self.game), before)

    def plant(self, name, target):
        root = self.home / '.local/share/wootc/games' / self.entry['id']
        path = root / name
        if path.is_dir() and not path.is_symlink():
            path.rmdir()
        else:
            path.unlink(missing_ok=True)
        path.symlink_to(target)
        return root

    def test_symlink_planted_at_merged_upper_or_work_is_not_mounted(self):
        self.entry = self.run_prepare()['games'][0]
        victim = Path(self.tmp.name) / 'victim'
        victim.mkdir()
        for name in ('merged', 'upper', 'work'):
            root = self.plant(name, victim)
            overlay.mount(self.home, self.host, mounter=self.record_mount)
            self.assertEqual(self.mounts, [], name)
            root.joinpath(name).unlink()
            root.joinpath(name).mkdir()

    def test_symlink_planted_at_state_tmp_is_not_followed_by_prepare(self):
        self.entry = self.run_prepare()['games'][0]
        victim = Path(self.tmp.name) / 'victim.txt'
        victim.write_text('keep')
        root = self.home / '.local/share/wootc/games' / self.entry['id']
        (root / 'state.json.tmp').symlink_to(victim)
        self.run_prepare()
        self.assertEqual(victim.read_text(), 'keep')

    def test_symlinked_games_directory_is_refused(self):
        victim = Path(self.tmp.name) / 'victim'
        victim.mkdir()
        base = self.home / '.local/share/wootc'
        base.mkdir(parents=True)
        (base / 'games').symlink_to(victim)
        with self.assertRaises((OSError, ValueError)):
            self.run_prepare()
        self.assertEqual(list(victim.iterdir()), [])

    def test_lower_comes_from_inventory_not_state_json(self):
        self.entry = self.run_prepare()['games'][0]
        root = self.home / '.local/share/wootc/games' / self.entry['id']
        state = json.loads((root / 'state.json').read_text())
        state['lower'] = '/etc'
        (root / 'state.json').write_text(json.dumps(state))
        overlay.mount(self.home, self.host, mounter=self.record_mount)
        self.assertIn('lowerdir=' + str(self.game), self.mounts[0][0])

    def adopted_root(self):
        entry = self.run_prepare()['games'][0]
        return entry, self.home / '.local/share/wootc/games' / entry['id']

    def test_native_copy_has_lower_files_and_upper_wins(self):
        entry, root = self.adopted_root()
        (root / 'upper/data.pak').write_bytes(b'changed')
        (root / 'upper/settings.ini').write_text('k=v')
        result = overlay.native(self.home, self.host)
        self.assertEqual([g['id'] for g in result['copied']], [entry['id']])
        copy = root / 'native'
        self.assertEqual((copy / 'Hades.exe').read_bytes(), b'MZ')
        self.assertEqual((copy / 'data.pak').read_bytes(), b'changed')
        self.assertEqual((copy / 'settings.ini').read_text(), 'k=v')
        state = json.loads((root / 'state.json').read_text())
        self.assertTrue(state['nativeAt'])
        self.assertEqual(state['nativePath'], str(copy))
        self.assertEqual(tree_digest(self.host), self.before)

    def test_native_refuses_while_the_overlay_is_mounted(self):
        entry, root = self.adopted_root()
        original = overlay.is_mounted
        overlay.is_mounted = lambda a, b: True
        try:
            result = overlay.native(self.home, self.host)
        finally:
            overlay.is_mounted = original
        self.assertEqual(result['copied'], [])
        self.assertIn('unmount', result['failed'][0]['error'])
        self.assertNotIn('nativeAt', json.loads((root / 'state.json').read_text()))

    def assert_refused_for_link(self, entry, root, path):
        for attempt in ('first run', 'second run'):
            with self.subTest(attempt=attempt):
                result = overlay.native(self.home, self.host)
                self.assertEqual(result['copied'], [])
                self.assertEqual(result['skipped'], [])
                self.assertEqual([g['id'] for g in result['failed']], [entry['id']])
                self.assertEqual(result['failed'][0]['notCopied'], [path])
                self.assertIn(path, result['failed'][0]['error'])
                self.assertNotIn('nativeAt', json.loads((root / 'state.json').read_text()))
                self.assertFalse(os.path.lexists(root / 'native'))
                self.assertFalse(os.path.lexists(root / 'native.partial'))

    def test_native_refuses_a_game_with_a_link_in_the_windows_folder(self):
        self.writable()
        (self.host / 'Shared').mkdir()
        (self.host / 'Shared/level.pak').write_bytes(b'level')
        (self.game / 'assets').symlink_to(self.host / 'Shared')
        entry, root = self.adopted_root()
        self.assert_refused_for_link(entry, root, 'assets')
        account = mock.Mock(pw_dir=str(self.home), pw_uid=os.getuid(), pw_gid=os.getgid())
        with mock.patch.object(overlay.pwd, 'getpwnam', return_value=account), \
                mock.patch.dict(os.environ, {'WOOTC_HOST': str(self.host)}), \
                contextlib.redirect_stdout(io.StringIO()) as printed:
            self.assertNotEqual(overlay.main(['native', 'ann']), 0)
        self.assertEqual(json.loads(printed.getvalue())['failed'][0]['notCopied'], ['assets'])

    def test_native_refuses_a_game_with_a_link_in_the_upper_layer(self):
        entry, root = self.adopted_root()
        (root / 'upper/saves').mkdir()
        (root / 'upper/saves/slot').symlink_to('../data.pak')  # links inside the game count too
        self.assert_refused_for_link(entry, root, 'saves/slot')

    def test_native_fails_when_the_game_is_mounted_during_the_copy(self):
        entry, root = self.adopted_root()
        with mock.patch.object(overlay, 'is_mounted', side_effect=[False, True]) as mounted:
            result = overlay.native(self.home, self.host)
        self.assertEqual(mounted.call_count, 2)
        self.assertEqual(result['copied'], [])
        self.assertEqual([g['id'] for g in result['failed']], [entry['id']])
        self.assertIn('unmount', result['failed'][0]['error'])
        self.assertNotIn('nativeAt', json.loads((root / 'state.json').read_text()))
        self.assertFalse((root / 'native').exists())
        self.assertEqual(self.leftovers(root), [])

    def test_native_command_exits_nonzero_when_a_game_has_no_copy(self):
        account = mock.Mock(pw_dir=str(self.home))
        for result, code in (({}, 0), ({'copied': [{}], 'skipped': [{}]}, 0),
                             ({'copied': [{}], 'failed': [{}]}, 1), ({'no-space': [{}]}, 1)):
            out = {'copied': [], 'skipped': [], 'no-space': [], 'failed': [], **result}
            with self.subTest(result=result), \
                    mock.patch.object(overlay.pwd, 'getpwnam', return_value=account), \
                    mock.patch.object(overlay, 'native', return_value=out), \
                    contextlib.redirect_stdout(io.StringIO()) as printed:
                self.assertEqual(overlay.main(['native', 'ann']), code)
            self.assertEqual(json.loads(printed.getvalue()), out)

    def test_prepare_with_a_game_id_adopts_only_that_game(self):
        second = dict(self.record['games'][0], title='Hades Two')
        self.record['games'].append(second)
        (self.home / overlay.RECORD).write_text(json.dumps(self.record))
        wanted = overlay.game_id(second)
        account = overlay.account_for(self.home, None)
        with mock.patch.dict(os.environ, {'WOOTC_HOST': str(self.host)}), \
                mock.patch.object(overlay.pwd, 'getpwnam', return_value=account), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(overlay.main(['prepare', 'ann', wanted]), 0)
            self.assertEqual(os.listdir(self.home / overlay.GAMES), [wanted])
            # An id that is not in the list prepares nothing and says so by its exit code.
            self.assertEqual(overlay.main(['prepare', 'ann', 'gone-0000000000']), 1)
            self.assertEqual(os.listdir(self.home / overlay.GAMES), [wanted])

    def test_native_can_be_retried_after_fresh(self):
        entry, root = self.adopted_root()
        (root / 'upper/settings.ini').write_text('one')
        overlay.native(self.home, self.host)
        overlay.fresh(self.home, self.host, entry['id'])
        self.assertFalse((root / 'native').exists())
        self.run_prepare()
        (root / 'upper/settings.ini').write_text('two')
        result = overlay.native(self.home, self.host)
        self.assertEqual(len(result['copied']), 1, result)
        self.assertEqual((root / 'native/settings.ini').read_text(), 'two')

    def leftovers(self, root):
        return sorted(p.name for p in root.iterdir() if p.name.startswith('native.partial'))

    def test_native_removes_the_partial_copy_of_an_interrupted_run(self):
        entry, root = self.adopted_root()
        (root / 'native.partial/sub').mkdir(parents=True)
        (root / 'native.partial/Hades.exe').write_bytes(b'half')
        result = overlay.native(self.home, self.host)
        self.assertEqual(len(result['copied']), 1, result)
        self.assertEqual((root / 'native/Hades.exe').read_bytes(), b'MZ')
        self.assertFalse((root / 'native/sub').exists())
        self.assertEqual(self.leftovers(root), [])

    def test_native_removes_the_partial_copy_before_it_checks_the_free_space(self):
        entry, root = self.adopted_root()
        (root / 'native.partial').mkdir()
        (root / 'native.partial/Hades.exe').write_bytes(b'half')
        seen = []

        def usage(path):
            seen.append(self.leftovers(root))
            return mock.Mock(free=0)
        with mock.patch.object(overlay.shutil, 'disk_usage', usage):
            result = overlay.native(self.home, self.host)
        self.assertEqual(len(result['no-space']), 1, result)
        self.assertEqual(seen, [[]])

    def test_native_removes_every_partial_copy_before_the_first_free_space_check(self):
        """A later game, and one that left the list, must not take the space of an earlier one."""
        later = self.second_game()
        self.run_prepare()
        games = self.home / '.local/share/wootc/games'
        (games / later / 'native.partial').mkdir()
        gone = games / 'gone-0000000000'
        (gone / 'native.partial').mkdir(parents=True)
        (gone / 'state.json').write_text(json.dumps({'status': 'ready'}))
        seen = []

        def usage(path):
            seen.append(sorted(p.parent.name for p in games.glob('*/native.partial')))
            return mock.Mock(free=10**9)
        with mock.patch.object(overlay.shutil, 'disk_usage', usage):
            overlay.native(self.home, self.host)
        self.assertEqual(seen, [[], []])

    def test_native_removes_a_partial_link_without_following_it(self):
        entry, root = self.adopted_root()
        outside = self.home / 'keep'
        outside.mkdir()
        (outside / 'file').write_text('mine')
        (root / 'native.partial').symlink_to(outside)
        result = overlay.native(self.home, self.host)
        self.assertEqual(len(result['copied']), 1, result)
        self.assertEqual((outside / 'file').read_text(), 'mine')
        self.assertEqual(self.leftovers(root), [])

    def test_failed_copy_leaves_no_partial_copy(self):
        entry, root = self.adopted_root()
        publish = overlay.safety.Home.publish
        calls = []

        def full(home, relative, **options):
            calls.append(relative)
            if len(calls) == 2:
                raise OSError(errno.ENOSPC, 'No space left on device')
            return publish(home, relative, **options)
        with mock.patch.object(overlay.safety.Home, 'publish', full):
            result = overlay.native(self.home, self.host)
        self.assertEqual([g['id'] for g in result['failed']], [entry['id']])
        self.assertEqual(self.leftovers(root), [])
        self.assertFalse((root / 'native').exists())
        self.assertEqual(len(overlay.native(self.home, self.host)['copied']), 1)
        self.assertEqual(self.leftovers(root), [])

    def test_second_native_run_does_not_touch_the_copy_of_the_first(self):
        entry, root = self.adopted_root()
        (root / 'native.partial').mkdir()
        account = overlay.account_for(self.home, None)
        first = overlay.safety.Home(account)
        self.addCleanup(first.close)
        with first.lock(overlay.NATIVE_LOCK):
            with self.assertRaises(overlay.Refusal):
                overlay.native(self.home, self.host)
        self.assertEqual(self.leftovers(root), ['native.partial'])

    def test_native_fails_when_it_cannot_read_trusted_attributes(self):
        entry, root = self.adopted_root()
        mock.patch.stopall()
        with mock.patch.object(overlay.os, 'setxattr', side_effect=PermissionError(errno.EPERM, 'no')):
            result = overlay.native(self.home, self.host)
        self.assertEqual([g['id'] for g in result['failed']], [entry['id']])
        self.assertIn('root', result['failed'][0]['error'])
        self.assertFalse((root / 'native').exists())
        self.assertNotIn('nativeAt', json.loads((root / 'state.json').read_text()))

    @unittest.skipIf(os.geteuid() == 0, 'root can read trusted attributes')
    def test_native_fails_for_a_normal_user(self):
        entry, root = self.adopted_root()
        mock.patch.stopall()
        result = overlay.native(self.home, self.host)
        self.assertEqual([g['id'] for g in result['failed']], [entry['id']])
        self.assertEqual(result['copied'], [])

    def test_native_reports_a_prepared_game_that_left_the_inventory(self):
        entry, root = self.adopted_root()
        (self.home / '.config/wootc/bridge-games.json').write_text('{"games": []}')
        result = overlay.native(self.home, self.host)
        self.assertEqual([(g['id'], g['title']) for g in result['failed']], [(entry['id'], 'Hades')])

    def test_native_does_not_report_a_native_game_that_left_the_inventory(self):
        self.adopted_root()
        overlay.native(self.home, self.host)
        (self.home / '.config/wootc/bridge-games.json').write_text('{"games": []}')
        self.assertEqual(overlay.native(self.home, self.host)['failed'], [])

    def test_mount_skips_a_game_with_a_native_copy(self):
        entry, root = self.adopted_root()
        overlay.native(self.home, self.host)
        calls = []
        done = overlay.mount(self.home, self.host, mounter=lambda o, t: calls.append(t),
                             mounted=lambda a, b: False)
        self.assertEqual(done, [])
        self.assertEqual(calls, [])

    def test_native_reports_a_game_whose_windows_folder_is_gone(self):
        entry, root = self.adopted_root()
        for path in [self.host, *self.host.rglob('*')]:
            path.chmod(path.stat().st_mode | 0o700)
        shutil.rmtree(self.host / 'Games')
        result = overlay.native(self.home, self.host)
        self.assertEqual([g['id'] for g in result['failed']], [entry['id']])

    def test_native_honours_whiteouts(self):
        entry, root = self.adopted_root()
        try:
            os.mknod(root / 'upper/data.pak', 0o600 | stat.S_IFCHR, os.makedev(0, 0))
        except PermissionError:
            self.skipTest('cannot create a whiteout device without privileges')
        overlay.native(self.home, self.host)
        self.assertFalse((root / 'native/data.pak').exists())
        self.assertTrue((root / 'native/Hades.exe').exists())

    def test_native_honours_opaque_folders(self):
        self.writable()
        (self.game / 'mods').mkdir()
        (self.game / 'mods/old.pak').write_bytes(b'old')
        _, root = self.adopted_root()
        (root / 'upper/mods').mkdir()
        (root / 'upper/mods/new.pak').write_bytes(b'new')
        try:
            os.setxattr(root / 'upper/mods', 'user.overlay.opaque', b'y')
        except OSError as error:
            if error.errno != errno.ENOTSUP:
                raise
            self.skipTest('no user xattrs on this filesystem')
        overlay.native(self.home, self.host)
        self.assertEqual([p.name for p in (root / 'native/mods').iterdir()], ['new.pak'])
        self.assertTrue((root / 'native/Hades.exe').exists())

    def test_native_copies_again_when_the_native_folder_was_deleted(self):
        entry, root = self.adopted_root()
        overlay.native(self.home, self.host)
        shutil.rmtree(root / 'native')
        result = overlay.native(self.home, self.host)
        self.assertEqual(result['skipped'], [])
        self.assertEqual([g['id'] for g in result['copied']], [entry['id']])
        self.assertEqual((root / 'native/Hades.exe').read_bytes(), b'MZ')

    def test_native_does_not_trust_a_link_in_place_of_the_native_folder(self):
        entry, root = self.adopted_root()
        overlay.native(self.home, self.host)
        shutil.rmtree(root / 'native')
        (root / 'native').symlink_to(self.game)
        result = overlay.native(self.home, self.host)
        self.assertEqual([g['id'] for g in result['copied']], [entry['id']])
        self.assertFalse((root / 'native').is_symlink())

    def test_deleted_native_copy_without_windows_is_reported_as_failed(self):
        entry, root = self.adopted_root()
        overlay.native(self.home, self.host)
        shutil.rmtree(root / 'native')
        self.writable()
        shutil.rmtree(self.host / 'Games')
        result = overlay.native(self.home, self.host)
        self.assertEqual(result['skipped'], [])
        self.assertEqual([g['id'] for g in result['failed']], [entry['id']])

    def test_deleted_native_copy_is_forgotten_by_prepare_and_mounts_again(self):
        entry, root = self.adopted_root()
        overlay.native(self.home, self.host)
        shutil.rmtree(root / 'native')
        self.assertEqual(overlay.mount(self.home, self.host, mounter=self.record_mount), [entry['id']])
        self.run_prepare()
        state = json.loads((root / 'state.json').read_text())
        self.assertNotIn('nativeAt', state)
        self.assertNotIn('nativePath', state)

    def test_native_reports_a_game_that_prepare_marked_stale(self):
        entry, root = self.adopted_root()
        self.writable()
        (self.game / 'data.pak').write_bytes(b'y' * 200)
        self.assertEqual(self.run_prepare()['games'][0]['status'], 'stale')
        result = overlay.native(self.home, self.host)
        self.assertEqual([g['id'] for g in result['failed']], [entry['id']])
        self.assertIn('fresh', result['failed'][0]['error'])
        self.assertFalse((root / 'native').exists())

    def test_native_reports_a_game_that_was_never_prepared(self):
        result = overlay.native(self.home, self.host)
        self.assertEqual([g['title'] for g in result['failed']], ['Hades'])
        self.assertIn('prepare', result['failed'][0]['error'])

    def test_native_reports_a_game_that_does_not_fit_and_copies_nothing(self):
        entry, root = self.adopted_root()
        result = overlay.native(self.home, self.host, free=100)
        self.assertEqual(result['copied'], [])
        self.assertEqual(result['no-space'][0]['id'], entry['id'])
        self.assertEqual(result['no-space'][0]['bytesNeeded'], 102)
        self.assertFalse((root / 'native').exists())
        self.assertNotIn('nativeAt', json.loads((root / 'state.json').read_text()))
        # The margin counts: exactly the size is not enough.
        self.assertEqual(len(overlay.native(self.home, self.host, free=102)['no-space']), 1)
        self.assertEqual(len(overlay.native(self.home, self.host, free=113)['copied']), 1)

    def test_native_second_run_skips_games_already_copied(self):
        entry, root = self.adopted_root()
        overlay.native(self.home, self.host)
        (root / 'native/Hades.exe').write_bytes(b'played')
        again = overlay.native(self.home, self.host)
        self.assertEqual(again['copied'], [])
        self.assertEqual(again['skipped'][0]['id'], entry['id'])
        self.assertEqual((root / 'native/Hades.exe').read_bytes(), b'played')

    def test_native_skips_stale_games(self):
        entry, root = self.adopted_root()
        self.writable()
        (self.game / 'data.pak').write_bytes(b'y' * 200)
        result = overlay.native(self.home, self.host)
        self.assertEqual(result['copied'], [])
        self.assertEqual(len(result['failed']), 1)
        self.assertFalse((root / 'native').exists())

    def test_prepare_after_native_keeps_the_native_copy(self):
        entry, root = self.adopted_root()
        overlay.native(self.home, self.host)
        self.run_prepare()
        state = json.loads((root / 'state.json').read_text())
        self.assertTrue(state['nativeAt'])
        self.assertEqual(state['nativePath'], str(root / 'native'))
        (root / 'native/marker.txt').write_text('played')
        again = overlay.native(self.home, self.host)
        self.assertEqual(again['copied'], [])
        self.assertEqual(again['skipped'][0]['id'], entry['id'])
        self.assertEqual((root / 'native/marker.txt').read_text(), 'played')
        self.assertEqual(list(root.glob('native.old-*')), [])

    def test_prepare_keeps_native_copy_when_the_game_goes_stale(self):
        entry, root = self.adopted_root()
        overlay.native(self.home, self.host)
        self.writable()
        (self.game / 'data.pak').write_bytes(b'y' * 200)
        self.assertEqual(self.run_prepare()['games'][0]['status'], 'stale')
        state = json.loads((root / 'state.json').read_text())
        self.assertTrue(state['nativeAt'])
        self.assertEqual(state['nativePath'], str(root / 'native'))

    def second_game(self):
        """A second adoptable game, so that a test can see that one bad game does not stop it."""
        self.writable()
        other = self.host / 'Games' / 'Celeste'
        other.mkdir()
        (other / 'Celeste.exe').write_bytes(b'MZ')
        self.record['games'].append({'launcher': 'itch', 'title': 'Celeste', 'launcherId': None,
                                     'path': str(other), 'state': 'found', 'antiCheat': []})
        (self.home / '.config/wootc/bridge-games.json').write_text(json.dumps(self.record))
        return overlay.game_id(self.record['games'][-1])

    def run_copy(self, **options):
        return overlay.copy(self.home, self.host, 'ann', mounter=self.record_mount, **options)

    def steps(self):
        """Record the order of the steps of copy(), with the real native()."""
        order = []
        real_native = overlay.native

        def native(*args, **kwargs):
            order.append('native')
            return real_native(*args, **kwargs)
        patches = [mock.patch.object(overlay, 'umount', lambda *a, **k: order.append('umount') or []),
                   mock.patch.object(overlay, 'native', native),
                   mock.patch.object(overlay, 'refresh_manifest',
                                     lambda *a, **k: order.append('manifest') or []),
                   mock.patch.object(overlay, 'mount', lambda *a, **k: order.append('mount') or [])]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        return order

    def test_copy_unmounts_copies_refreshes_and_mounts_again_in_this_order(self):
        entry, _root = self.adopted_root()
        order = self.steps()
        result = self.run_copy()
        self.assertEqual(order, ['umount', 'native', 'manifest', 'mount'])
        self.assertEqual([g['id'] for g in result['copied']], [entry['id']])
        self.assertEqual(result['manifest-failed'], [])

    def test_copy_mounts_again_after_a_failed_copy(self):
        self.adopted_root()
        order = self.steps()
        with mock.patch.object(overlay, 'native', side_effect=OSError(errno.EIO, 'read error')), \
                self.assertRaises(OSError):
            self.run_copy()
        self.assertEqual(order, ['umount', 'mount'])

    def test_copy_reports_a_game_in_use_as_failed_and_copies_the_others(self):
        good = self.second_game()
        busy, root = self.adopted_root()
        real = overlay.is_mounted
        inode = (root / 'merged').stat().st_ino

        def unmounter(target):
            raise OSError(errno.EBUSY, 'Device or resource busy')
        mounted = lambda base, view: os.fstat(view).st_ino == inode
        with mock.patch.object(overlay, 'is_mounted', mounted), contextlib.redirect_stderr(io.StringIO()):
            result = self.run_copy(unmounter=unmounter, mounted=mounted)
        self.assertIs(overlay.is_mounted, real)
        self.assertEqual([g['id'] for g in result['failed']], [busy['id']])
        self.assertEqual([g['id'] for g in result['copied']], [good])
        self.assertFalse((root / 'native').exists())

    def test_copy_without_space_copies_nothing_and_mounts_the_game_again(self):
        entry, root = self.adopted_root()
        result = self.run_copy(free=10)
        self.assertEqual([g['id'] for g in result['no-space']], [entry['id']])
        self.assertEqual(result['copied'], [])
        self.assertFalse((root / 'native').exists())
        self.assertIn(str(root / 'merged'), [target for _options, target in self.mounts])

    def manifest_entries(self):
        return json.loads((self.home / '.config/wootc/heroic-sideload.json').read_text())['entries']

    def movable(self):
        self.record['games'][0]['linuxTarget'] = 'heroic-sideload'
        self.record['games'][0]['executable'] = 'Hades.exe'
        (self.home / '.config/wootc/bridge-games.json').write_text(json.dumps(self.record))

    def test_copy_points_the_manifest_at_the_native_copy(self):
        self.movable()
        entry, root = self.adopted_root()
        result = self.run_copy()
        self.assertEqual(result['manifest-failed'], [])
        listed = self.manifest_entries()
        self.assertEqual([g['id'] for g in listed], [entry['id']])
        self.assertEqual(listed[0]['gameFolder'], str(root / 'native'))
        self.assertEqual(listed[0]['executable'], str(root / 'native/Hades.exe'))

    def test_copy_reports_a_manifest_that_could_not_be_refreshed(self):
        self.movable()
        entry, _root = self.adopted_root()
        (self.home / '.config/wootc/heroic-sideload.json').mkdir()
        result = self.run_copy()
        self.assertEqual([g['id'] for g in result['copied']], [entry['id']])
        self.assertEqual([g['id'] for g in result['manifest-failed']], [entry['id']])
        self.assertTrue(result['manifest-failed'][0]['error'])

    def test_copy_command_needs_root_and_exits_nonzero_on_a_partial_result(self):
        account = mock.Mock(pw_dir=str(self.home))
        empty = {'copied': [], 'skipped': [], 'no-space': [], 'failed': [], 'manifest-failed': []}
        with mock.patch.object(overlay.pwd, 'getpwnam', return_value=account), \
                contextlib.redirect_stdout(io.StringIO()) as printed:
            with mock.patch.object(overlay.os, 'geteuid', return_value=1000), \
                    mock.patch.object(overlay, 'copy') as copy:
                self.assertEqual(overlay.main(['copy', 'ann']), 1)
            copy.assert_not_called()
            self.assertIn('root', json.loads(printed.getvalue())['failed'][0]['error'])
            for change, code in (({}, 0), ({'failed': [{}]}, 1), ({'no-space': [{}]}, 1),
                                 ({'manifest-failed': [{}]}, 1)):
                with self.subTest(change=change), mock.patch.object(overlay.os, 'geteuid', return_value=0), \
                        mock.patch.object(overlay, 'copy', return_value={**empty, **change}):
                    self.assertEqual(overlay.main(['copy', 'ann']), code)

    def second_run_during_a_copy(self, action):
        """Run `action` while a copy() reads the game folders; its result."""
        real = overlay.merged_entries
        seen = []

        def reading(lower, upper):
            if not seen:
                seen.append(None)
                try:
                    seen[0] = action()
                except ValueError as error:
                    seen[0] = error
            return real(lower, upper)
        mounted = lambda base, view: any(target == os.readlink(f'/proc/self/fd/{view}')
                                         for _options, target in self.mounts)
        with mock.patch.object(overlay, 'merged_entries', reading), contextlib.redirect_stderr(io.StringIO()):
            result = self.run_copy(mounted=mounted)
        return result, seen[0]

    def test_a_second_copy_does_not_mount_or_unmount_during_the_first(self):
        entry, _root = self.adopted_root()
        calls = []

        def second():
            return overlay.copy(self.home, self.host, 'ann', mounter=lambda *a: calls.append('mount'),
                                unmounter=lambda *a: calls.append('umount'), mounted=lambda *a: True)
        result, refused = self.second_run_during_a_copy(second)
        self.assertIsInstance(refused, ValueError)
        self.assertEqual(str(refused), overlay.BUSY)
        self.assertEqual(calls, [])
        self.assertEqual([g['id'] for g in result['copied']], [entry['id']])
        self.assertEqual(result['failed'], [])

    def test_a_mount_during_a_copy_mounts_nothing(self):
        entry, _root = self.adopted_root()
        result, mounted = self.second_run_during_a_copy(
            lambda: overlay.mount(self.home, self.host, mounter=self.record_mount))
        self.assertEqual(mounted, [])
        self.assertEqual([g['id'] for g in result['copied']], [entry['id']])

    def test_prepare_fresh_adopt_and_native_are_refused_during_a_copy(self):
        self.movable()
        entry, _root = self.adopted_root()
        adopter_spec = importlib.util.spec_from_file_location(
            'games_adopt_for_lock', Path(overlay.__file__).parent / 'wootc_games_adopt.py')
        adopter = importlib.util.module_from_spec(adopter_spec)
        adopter_spec.loader.exec_module(adopter)
        commands = {
            'prepare': self.run_prepare,
            'fresh': lambda: overlay.fresh(self.home, self.host, entry['id']),
            'adopt': lambda: adopter.adopt(self.home, self.host, 'ann', mounter=self.record_mount,
                                           only=entry['id']),
            'native': lambda: overlay.native(self.home, self.host),
        }
        for name, command in commands.items():
            with self.subTest(command=name):
                self.mounts.clear()
                shutil.rmtree(_root / 'native', ignore_errors=True)
                result, refused = self.second_run_during_a_copy(command)
                self.assertIsInstance(refused, ValueError)
                self.assertEqual(str(refused), overlay.BUSY)
                self.assertEqual([g['id'] for g in result['copied']], [entry['id']])

    def test_the_busy_lock_does_not_claim_that_a_copy_runs(self):
        # Prepare and the boot mount take the same lock as a copy.
        self.assertNotIn('copy', overlay.BUSY)

    def broken_pipe(self):
        """A stream as after the window was closed: nothing reads its pipe."""
        read, write = os.pipe()
        os.close(read)
        stream = os.fdopen(write, 'w', buffering=1)

        def close():
            with contextlib.suppress(OSError):
                stream.close()
        self.addCleanup(close)
        return stream

    def test_copy_finishes_when_nothing_reads_its_messages(self):
        self.movable()
        self.writable()
        hades = self.record['games'][0]
        for title, target in (('Celeste', 'Celeste'), ('Braid', 'Braid')):
            folder = self.host / 'Games' / target
            folder.mkdir()
            (folder / 'Hades.exe').write_bytes(b'MZ')
            self.record['games'].append({**hades, 'title': title, 'path': str(folder)})
        os.symlink('Hades.exe', self.host / 'Games/Braid/link')  # not copied: it is mounted again
        (self.home / '.config/wootc/bridge-games.json').write_text(json.dumps(self.record))
        changed, good, unmovable = [g['id'] for g in self.run_prepare()['games']]
        (self.game / 'data.pak').write_bytes(b'patched by Windows')  # the first game cannot be mounted
        with mock.patch.object(overlay.sys, 'stderr', self.broken_pipe()):
            result = self.run_copy()
        self.assertEqual([g['id'] for g in result['copied']], [good])
        self.assertEqual([g['id'] for g in result['failed']], [changed, unmovable])
        self.assertEqual(result['manifest-failed'], [])
        root = self.home / '.local/share/wootc/games'
        self.assertIn(str(root / good / 'native'), [g['gameFolder'] for g in self.manifest_entries()])
        self.assertIn(str(root / unmovable / 'merged'), [target for _, target in self.mounts])

    def test_a_command_returns_normally_when_nothing_reads_its_result(self):
        account = mock.Mock(pw_dir=str(self.home))
        empty = {key: [] for key in ('copied', 'skipped', 'no-space', 'failed', 'manifest-failed')}
        with mock.patch.object(overlay.pwd, 'getpwnam', return_value=account), \
                mock.patch.object(overlay.os, 'geteuid', return_value=0), \
                mock.patch.object(overlay, 'copy', return_value=empty), \
                mock.patch.object(overlay.sys, 'stdout', self.broken_pipe()):
            self.assertEqual(overlay.main(['copy', 'ann']), 0)

        spec = importlib.util.spec_from_file_location(
            'games_adopt_for_pipe', Path(overlay.__file__).parent / 'wootc_games_adopt.py')
        adopter = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(adopter)
        with mock.patch.object(adopter.pwd, 'getpwnam', return_value=account), \
                mock.patch.object(adopter, 'adopt', return_value={'entries': []}), \
                mock.patch.object(adopter.overlay.sys, 'stdout', self.broken_pipe()):
            self.assertEqual(adopter.main(['ann']), 0)

    def old_manifest(self):
        """A manifest entry that leads to merged/, as after Prepare."""
        self.movable()
        entry, root = self.adopted_root()
        (self.home / '.config/wootc/heroic-sideload.json').write_text(json.dumps(
            {'version': 1, 'entries': [{'id': entry['id'], 'gameFolder': str(root / 'merged')}]}))
        return entry, root

    def test_a_second_copy_repairs_an_entry_that_the_first_could_not_refresh(self):
        entry, root = self.old_manifest()
        with mock.patch.object(overlay.importlib.util, 'module_from_spec', side_effect=OSError('broken')), \
                self.assertRaises(OSError):
            self.run_copy()
        self.assertEqual(self.manifest_entries()[0]['gameFolder'], str(root / 'merged'))
        result = self.run_copy()
        self.assertEqual([g['id'] for g in result['skipped']], [entry['id']])
        self.assertEqual(result['manifest-failed'], [])
        self.assertEqual(self.manifest_entries()[0]['gameFolder'], str(root / 'native'))

    def test_a_second_copy_repairs_an_entry_after_a_failed_refresh(self):
        entry, root = self.old_manifest()
        manifest = self.home / '.config/wootc/heroic-sideload.json'
        os.link(manifest, self.home / 'second-link')  # a hard-linked manifest is refused
        first = self.run_copy()
        self.assertEqual([g['id'] for g in first['manifest-failed']], [entry['id']])
        self.assertEqual(self.manifest_entries()[0]['gameFolder'], str(root / 'merged'))
        (self.home / 'second-link').unlink()
        self.assertEqual(self.run_copy()['manifest-failed'], [])
        self.assertEqual(self.manifest_entries()[0]['gameFolder'], str(root / 'native'))

    def assert_plain(self, result):
        self.assertTrue(result['failed'])
        for game in result['failed']:
            self.assertNotIn('sudo', game['error'])
            self.assertNotIn('wootc-games', game['error'])
            self.assertNotIn('run fresh', game['error'])
            self.assertNotIn('prepare first', game['error'])

    def test_copy_of_a_game_in_use_names_the_button_and_no_command(self):
        _entry, _root = self.adopted_root()
        busy = mock.Mock(side_effect=OSError(errno.EBUSY, 'busy'))
        with mock.patch.object(overlay, 'is_mounted', return_value=True), contextlib.redirect_stderr(io.StringIO()):
            result = self.run_copy(mounted=lambda *a: True, unmounter=busy)
        self.assert_plain(result)
        self.assertIn('Copy to Linux', result['failed'][0]['error'])

    def test_copy_of_a_game_mounted_during_the_copy_names_no_command(self):
        _entry, root = self.adopted_root()
        with mock.patch.object(overlay, 'is_mounted', side_effect=[False, True]), \
                mock.patch.object(overlay, 'umount', return_value=[]), \
                mock.patch.object(overlay, 'mount', return_value=[]):
            result = self.run_copy()
        self.assert_plain(result)
        self.assertIn('Copy to Linux', result['failed'][0]['error'])
        self.assertFalse((root / 'native').exists())

    def test_copy_failures_never_name_a_command(self):
        _entry, root = self.adopted_root()
        state = (root / 'state.json').read_text()
        cases = {
            'changed on Windows': lambda: (root / 'state.json').write_text(
                json.dumps({**json.loads(state), 'version': 'old'})),
            'stale': lambda: (root / 'state.json').write_text(json.dumps({**json.loads(state), 'status': 'stale'})),
            'set aside': lambda: (root / 'state.json').write_text(json.dumps({'status': 'fresh'})),
            'unusable state': lambda: (root / 'state.json').write_text('['),
        }
        for name, make in cases.items():
            with self.subTest(case=name), contextlib.redirect_stderr(io.StringIO()):
                make()
                self.assert_plain(self.run_copy())
        with self.subTest(case='unusable state of a game that left the list'):
            (self.home / '.config/wootc/bridge-games.json').write_text(json.dumps({**self.record, 'games': []}))
            self.assert_plain(self.run_copy())
        with self.subTest(case='trusted attributes not readable'), \
                mock.patch.object(overlay, 'can_read_trusted', return_value=False):
            (self.home / '.config/wootc/bridge-games.json').write_text(json.dumps(self.record))
            (root / 'state.json').write_text(state)
            self.assert_plain(self.run_copy())

    def test_every_prepare_hint_names_the_one_game(self):
        # `prepare` without a game-id adopts every game, and each of those then
        # blocks the removal of Windows.
        entry, root = self.adopted_root()
        identifier = entry['id']
        state = json.loads((root / 'state.json').read_text())
        prepare = f'wootc-games-overlay prepare ann {identifier}'
        reset = f'wootc-games-overlay fresh ann {identifier}'
        cases = {  # state.json -> (needs a reset, mount() says it too)
            'damaged': ('[', True, True),
            'stale': (json.dumps({**state, 'status': 'stale'}), True, True),
            'changed on Windows': (json.dumps({**state, 'version': 'old'}), True, True),
            'set aside': (json.dumps({'status': 'fresh'}), False, True),
            'never prepared': (None, False, False),
        }
        account = overlay.account_for(self.home, None)
        account.pw_name = 'ann'
        for name, (text, needs_reset, mount_says) in cases.items():
            with self.subTest(case=name):
                (root / 'state.json').unlink(missing_ok=True)
                if text is not None:
                    (root / 'state.json').write_text(text)
                messages = [overlay.native(self.home, self.host, account)['failed'][0]['error']]
                if mount_says:
                    err = io.StringIO()
                    with contextlib.redirect_stderr(err):
                        overlay.mount(self.home, self.host, account, mounter=self.record_mount)
                    messages.append(err.getvalue())
                for message in messages:
                    self.assertIn(prepare, message)
                    self.assertEqual(message.count('wootc-games-overlay prepare'), 1, message)
                    self.assertEqual(reset in message, needs_reset, message)

    def test_copy_does_not_count_a_game_that_was_never_prepared_as_a_failure(self):
        self.adopted_root()
        other = self.second_game()
        result = self.run_copy()
        self.assertEqual(result['failed'], [])
        self.assertEqual([g['id'] for g in result['skipped']], [other])

    @staticmethod
    def unusable_states():
        """Every kind of state.json that no command can use: name -> how to make it."""
        def hard_link(path):
            path.write_text('{"status": "ready"}')
            os.link(path, path.parent / 'other-name')
        return {
            'folder': lambda path: path.mkdir(),
            'hard link': hard_link,
            'dangling link': lambda path: path.symlink_to('nowhere'),
            'fifo': lambda path: os.mkfifo(path),
            'list': lambda path: path.write_text('[1]'),
            'null': lambda path: path.write_text('null'),
            'cut off': lambda path: path.write_text('{"status": "rea'),
            'not text': lambda path: path.write_bytes(b'\xff\xfe'),
            'nested too deep': lambda path: path.write_text('[' * 200000),
        }

    @staticmethod
    def remove(path):
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path)
        else:
            path.unlink(missing_ok=True)
        (path.parent / 'other-name').unlink(missing_ok=True)

    def test_one_unusable_state_does_not_stop_the_other_games(self):
        good = self.second_game()
        bad, root = self.adopted_root()
        other = root.parent / good
        for name, make in self.unusable_states().items():
            with self.subTest(state=name):
                self.remove(root / 'state.json')
                make(root / 'state.json')
                self.remove(other / 'native')
                prepared = self.run_prepare()
                self.assertEqual([g['id'] for g in prepared['games']], [good])
                self.assertEqual([(g['id'], g['title']) for g in prepared['failed']], [(bad['id'], 'Hades')])
                self.mounts.clear()
                self.assertEqual(overlay.mount(self.home, self.host, mounter=self.record_mount), [good])
                result = overlay.native(self.home, self.host)
                self.assertEqual([g['id'] for g in result['copied']], [good])
                self.assertEqual([(g['id'], g['title']) for g in result['failed']], [(bad['id'], 'Hades')])
                self.assertIn('state.json', result['failed'][0]['error'])
                self.assertFalse((root / 'native').exists())

    def test_a_mount_error_is_printed_and_does_not_stop_the_other_games(self):
        good = self.second_game()
        bad, _root = self.adopted_root()

        def mounter(options, target):
            self.record_mount(options, target)
            if bad['id'] in self.mounts[-1][1]:
                raise OSError(errno.EINVAL, 'wrong fs type')
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.assertEqual(overlay.mount(self.home, self.host, mounter=mounter), [good])
        self.assertEqual(len(self.mounts), 2)
        self.assertEqual(out.getvalue(), '')
        self.assertEqual(len(err.getvalue().splitlines()), 1, err.getvalue())
        self.assertIn(bad['id'], err.getvalue())
        self.assertIn('wrong fs type', err.getvalue())

    def test_unusable_state_is_reported_when_the_windows_folder_is_gone(self):
        entry, root = self.adopted_root()
        self.writable()
        shutil.rmtree(self.host / 'Games')
        (root / 'state.json').write_text('[1]')
        self.assertEqual([g['id'] for g in overlay.native(self.home, self.host)['failed']], [entry['id']])
        (self.home / '.config/wootc/bridge-games.json').write_text('{"games": []}')
        self.assertEqual([g['id'] for g in overlay.native(self.home, self.host)['failed']], [entry['id']])

    def test_fresh_repairs_an_unusable_state_and_keeps_the_old_layer(self):
        entry, root = self.adopted_root()
        for name, make in self.unusable_states().items():
            with self.subTest(state=name):
                for old in root.glob('*.old-*'):
                    self.remove(old)
                self.remove(root / 'state.json')
                make(root / 'state.json')
                (root / 'upper/settings.ini').write_text('k=v')
                overlay.fresh(self.home, self.host, entry['id'])
                self.assertEqual(json.loads((root / 'state.json').read_text())['status'], 'fresh')
                self.assertEqual(len(list(root.glob('upper.old-*/settings.ini'))), 1)
                self.assertEqual(self.run_prepare()['games'][0]['status'], 'ready')
                self.assertEqual(len(overlay.native(self.home, self.host)['copied']), 1)

    def test_a_game_that_cannot_be_read_does_not_stop_prepare(self):
        good = self.second_game()
        fingerprint = overlay.fingerprint

        def broken(lower):
            if Path(lower) == self.game:
                raise OSError(errno.EIO, 'Input/output error')
            return fingerprint(lower)
        with mock.patch.object(overlay, 'fingerprint', broken):
            result = self.run_prepare()
        self.assertEqual([g['id'] for g in result['games']], [good])
        self.assertEqual([g['title'] for g in result['failed']], ['Hades'])

    def test_a_native_mark_that_is_not_a_time_is_not_a_copy(self):
        # The gates that keep Windows want a number; `native` must then copy.
        entry, root = self.adopted_root()
        for mark in ('yes', True, -1, [1]):
            with self.subTest(mark=mark):
                self.remove(root / 'native')
                (root / 'native').mkdir()
                state = json.loads((root / 'state.json').read_text())
                (root / 'state.json').write_text(json.dumps({**state, 'nativeAt': mark}))
                self.assertEqual(len(overlay.native(self.home, self.host)['copied']), 1)

    def gate(self):
        """`wootc-go-native check` for this home, on a system where only a game can block."""
        conf = Path(self.tmp.name) / 'host-esp.conf'
        conf.write_text('BOOTLOADER=grub\n')
        env = {**os.environ, 'WOOTC_GN_HOSTCONF': str(conf), 'WOOTC_GN_HOME': str(self.home),
               'WOOTC_GN_FORCE_LOOP': '1'}
        return subprocess.run(['bash', str(ROOT / 'payload/migration/wootc-go-native'), 'check'],
                              env=env, capture_output=True, text=True, timeout=60)

    def test_fresh_does_not_open_the_gate_that_keeps_windows(self):
        self.assertEqual(self.gate().returncode, 0)
        entry, root = self.adopted_root()
        (root / 'upper/save.dat').write_text('mine')
        self.writable()
        (self.game / 'data.pak').write_bytes(b'y' * 200)
        self.assertEqual(self.run_prepare()['games'][0]['status'], 'stale')
        self.assertNotEqual(self.gate().returncode, 0)

        overlay.fresh(self.home, self.host, entry['id'])
        after_fresh = self.gate()
        self.assertNotEqual(after_fresh.returncode, 0)
        self.assertIn(entry['id'], after_fresh.stdout)
        state = json.loads((root / 'state.json').read_text())
        self.assertEqual((state['status'], state['title']), ('fresh', 'Hades'))
        self.assertEqual(overlay.mount(self.home, self.host, mounter=self.record_mount), [])
        waiting = overlay.native(self.home, self.host)
        self.assertEqual([g['id'] for g in waiting['failed']], [entry['id']])
        self.assertIn('prepare', waiting['failed'][0]['error'])

        ready = self.run_prepare()['games'][0]
        self.assertEqual((ready['status'], ready['version']), ('ready', overlay.fingerprint(self.game)))
        self.assertNotEqual(self.gate().returncode, 0)
        self.assertEqual(len(overlay.native(self.home, self.host)['copied']), 1)
        self.assertEqual(self.gate().returncode, 0)

    def test_fresh_game_that_prepare_skips_still_blocks(self):
        entry, root = self.adopted_root()
        overlay.native(self.home, self.host)
        overlay.fresh(self.home, self.host, entry['id'])
        self.writable()
        shutil.rmtree(self.host / 'Games')
        self.assertEqual(self.run_prepare()['games'], [])
        self.assertNotEqual(self.gate().returncode, 0)
        self.assertEqual([g['id'] for g in overlay.native(self.home, self.host)['failed']], [entry['id']])

    def household(self, *names):
        """Home folders for mount-all: {name: home}. Each has the same game in its inventory."""
        self.root = Path(self.tmp.name) / 'homes'
        homes = {}
        for name in names:
            homes[name] = self.root / name
            shutil.copytree(self.home / '.config', homes[name] / '.config')

        def getpwnam(name):
            if name not in homes:
                raise KeyError(name)
            return types.SimpleNamespace(pw_name=name, pw_uid=os.getuid(), pw_gid=os.getgid(),
                                         pw_dir=str(self.root / name))
        for patch in (mock.patch.dict(os.environ, {'WOOTC_HOME_ROOT': str(self.root)}),
                      mock.patch.object(overlay.pwd, 'getpwnam', getpwnam),
                      mock.patch.object(overlay, 'FIRST_USER_UID', os.getuid(), create=True)):
            patch.start()
            self.addCleanup(patch.stop)
        return homes

    def everyone(self, action, **options):
        """Run mount_all or umount_all: (result, stderr)."""
        with contextlib.redirect_stderr(io.StringIO()) as err:
            result = action(**options)
        return result, err.getvalue()

    def test_mount_all_mounts_every_user_and_one_failure_does_not_stop_the_others(self):
        homes = self.household('ann', 'bob', 'cleo')
        for name, home in homes.items():
            overlay.prepare(home, self.host, name)
        identifier = overlay.game_id(self.record['games'][0])
        (self.root / 'lost+found').mkdir()  # no account has this name
        # Each is a file that the user controls; none may stop the others.
        for broken in ('{"games": [1]}', '{"games": 5}', None):
            with self.subTest(inventory=broken):
                record = homes['ann'] / '.config/wootc/bridge-games.json'
                record.unlink()
                if broken is None:
                    record.symlink_to('nowhere')
                else:
                    record.write_text(broken)
                self.mounts.clear()
                result, err = self.everyone(overlay.mount_all, host=self.host, mounter=self.record_mount)
                self.assertEqual(result['mounted'], {'bob': [identifier], 'cleo': [identifier]})
                self.assertEqual(result['failed'], ['ann'])
                self.assertEqual([target for _, target in self.mounts],
                                 [str(homes[n] / overlay.GAMES / identifier / 'merged') for n in ('bob', 'cleo')])
                self.assertIn('ann', err)

    def test_all_commands_take_no_user_and_exit_1_when_a_user_failed(self):
        for command, name in (('mount-all', 'mount_all'), ('umount-all', 'umount_all')):
            for failed, code in (([], 0), (['ann'], 1)):
                with self.subTest(command=command, failed=failed), \
                        mock.patch.object(overlay, name, return_value={'failed': failed}), \
                        contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(overlay.main([command]), code)
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(overlay.main([command, 'ann']), 2)
                self.assertEqual(overlay.main(['mount']), 2)

    def test_mount_all_adopts_nothing(self):
        homes = self.household('ann', 'bob')
        shutil.rmtree(homes['bob'] / '.config')  # bob has no inventory
        before = sorted(self.root.rglob('*'))
        result, err = self.everyone(overlay.mount_all, host=self.host, mounter=self.record_mount)
        self.assertEqual((result['failed'], self.mounts, err), ([], [], ''))
        self.assertEqual(self.everyone(overlay.umount_all)[0]['failed'], [])
        self.assertEqual(sorted(self.root.rglob('*')), before)

    def test_mount_all_skips_system_accounts(self):
        homes = self.household('ann')
        overlay.prepare(homes['ann'], self.host, 'ann')
        with mock.patch.object(overlay, 'FIRST_USER_UID', os.getuid() + 1):
            result, _ = self.everyone(overlay.mount_all, host=self.host, mounter=self.record_mount)
        self.assertEqual((result['mounted'], result['failed'], self.mounts), ({}, [], []))

    def test_mount_all_reports_a_stale_game_and_does_not_mount_it(self):
        homes = self.household('ann')
        overlay.prepare(homes['ann'], self.host, 'ann')
        identifier = overlay.game_id(self.record['games'][0])
        self.writable()
        (self.game / 'data.pak').write_bytes(b'y' * 200)  # Windows updated the game
        for prepared in (False, True):  # the second time, prepare recorded it as stale
            with self.subTest(prepared=prepared):
                if prepared:
                    overlay.prepare(homes['ann'], self.host, 'ann')
                result, err = self.everyone(overlay.mount_all, host=self.host, mounter=self.record_mount)
                self.assertEqual((result['failed'], self.mounts), ([], []))
                self.assertEqual(len(err.splitlines()), 1, err)
                self.assertIn(f'fresh ann {identifier}', err)
                self.assertIn('prepare ann', err)

    def another_game(self, home):
        """Install a second game in Windows, only in this user's inventory. Returns its id."""
        self.writable()
        folder = self.host / 'Games' / 'Celeste'
        folder.mkdir()
        (folder / 'Celeste.exe').write_bytes(b'MZ')
        game = {**self.record['games'][0], 'title': 'Celeste', 'path': str(folder)}
        self.inventory(home, [*self.record['games'], game])
        return overlay.game_id(game)

    def inventory(self, home, games):
        (home / '.config/wootc/bridge-games.json').write_text(json.dumps({**self.record, 'games': games}))

    def test_mount_all_reports_an_adopted_game_without_a_lower_layer(self):
        homes = self.household('ann', 'bob')
        good = self.another_game(homes['ann'])
        for name, home in homes.items():
            overlay.prepare(home, self.host, name)
        hades = self.record['games'][0]
        identifier = overlay.game_id(hades)
        celeste = {**hades, 'title': 'Celeste', 'path': str(self.host / 'Games' / 'Celeste')}
        state = homes['ann'] / overlay.GAMES / identifier / 'state.json'
        away = self.host / 'Games' / 'Moved'
        blocked = {'antiCheat': [{'name': 'Vanguard', 'linux': 'blocked'}]}
        # Each case: the entry in the inventory of ann (None: not listed), whether
        # the folder is in Windows, and what the line must say.
        for status in ('ready', 'stale'):
            state.write_text(json.dumps({**json.loads(state.read_text()), 'status': status}))
            for entry, present, reason in ((hades, False, 'not a folder on the Windows drive'),
                                           ({**hades, 'state': 'missing'}, True, 'not adoptable: missing'),
                                           ({**hades, **blocked}, True, 'anti-cheat'),
                                           (None, True, 'bridge-games.json')):
                with self.subTest(status=status, reason=reason):
                    self.inventory(homes['ann'], [g for g in (entry, *self.record['games'][1:], celeste) if g])
                    if not present:
                        self.game.rename(away)
                    self.mounts.clear()
                    result, err = self.everyone(overlay.mount_all, host=self.host, mounter=self.record_mount)
                    if not present:
                        away.rename(self.game)
                    self.assertTrue(all(identifier in line and reason in line for line in err.splitlines()), err)
                    self.assertEqual(result['mounted'], {'ann': [good], 'bob': [identifier] if present else []})
                    self.assertEqual(result['failed'], [])
                    # One line for each adopted game that is not mounted, and none for the others.
                    self.assertEqual(len(err.splitlines()), 1 if present else 2, err)
                    self.assertNotIn(good, err)

    def test_mount_all_reports_every_adopted_game_when_the_inventory_is_gone(self):
        homes = self.household('ann')
        overlay.prepare(homes['ann'], self.host, 'ann')
        identifier = overlay.game_id(self.record['games'][0])
        record = homes['ann'] / '.config/wootc/bridge-games.json'
        for content in ('[]', '{"games": [', None):
            with self.subTest(inventory=content):
                record.unlink() if content is None else record.write_text(content)
                result, err = self.everyone(overlay.mount_all, host=self.host, mounter=self.record_mount)
                self.assertEqual((result['failed'], self.mounts), ([], []))
                self.assertEqual(len(err.splitlines()), 1, err)
                self.assertIn(identifier, err)

    def test_mount_all_reports_a_state_that_mounts_nothing(self):
        homes = self.household('ann')
        good = self.another_game(homes['ann'])
        overlay.prepare(homes['ann'], self.host, 'ann')
        identifier = overlay.game_id(self.record['games'][0])
        state = homes['ann'] / overlay.GAMES / identifier / 'state.json'
        # Not a JSON object: only `fresh` repairs it. Set aside with fresh: prepare is next.
        for content, command in (('{"status": ', 'fresh'), ('[]', 'fresh'), ('{"status": "fresh"}', 'prepare ann')):
            with self.subTest(state=content):
                state.write_text(content)
                result, err = self.everyone(overlay.mount_all, host=self.host, mounter=self.record_mount)
                self.assertEqual((result['mounted'], result['failed']), ({'ann': [good]}, []))
                self.assertEqual(len(err.splitlines()), 1, err)
                self.assertIn(identifier, err)
                self.assertIn(command, err)

    def test_mount_all_goes_on_after_a_folder_that_cannot_be_read(self):
        homes = self.household('ann')
        good = self.another_game(homes['ann'])
        overlay.prepare(homes['ann'], self.host, 'ann')
        identifier = overlay.game_id(self.record['games'][0])
        find = overlay.game_lower

        def broken(host, game):
            if game.get('title') == 'Hades':
                raise OSError(errno.EIO, 'Input/output error')
            return find(host, game)
        with mock.patch.object(overlay, 'game_lower', broken):
            result, err = self.everyone(overlay.mount_all, host=self.host, mounter=self.record_mount)
        self.assertEqual((result['mounted'], result['failed']), ({'ann': [good]}, []))
        self.assertEqual(len(err.splitlines()), 1, err)
        self.assertIn(identifier, err)

    def test_mount_all_does_not_mount_or_report_a_game_with_a_native_copy(self):
        homes = self.household('ann')
        overlay.prepare(homes['ann'], self.host, 'ann')
        self.assertEqual(len(overlay.native(homes['ann'], self.host)['copied']), 1)
        self.writable()
        (self.game / 'data.pak').write_bytes(b'y' * 200)  # no matter for the copy
        result, err = self.everyone(overlay.mount_all, host=self.host, mounter=self.record_mount)
        self.assertEqual((result['failed'], self.mounts, err), ([], [], ''))

    def test_umount_all_releases_every_user_and_reports_a_mount_that_stays(self):
        homes = self.household('ann', 'bob')
        for name, home in homes.items():
            overlay.prepare(home, self.host, name)
        identifier = overlay.game_id(self.record['games'][0])
        merged = {name: str(home / overlay.GAMES / identifier / 'merged') for name, home in homes.items()}
        released = []

        def unmounter(target, busy=()):
            if os.path.realpath(target) in busy:
                raise OSError(errno.EBUSY, 'target is busy')
            released.append(os.path.realpath(target))
        result, err = self.everyone(overlay.umount_all, unmounter=unmounter, mounted=lambda a, b: True)
        self.assertEqual((released, err), (list(merged.values()), ''))
        self.assertEqual(result['unmounted'], {'ann': [identifier], 'bob': [identifier]})
        released.clear()
        result, err = self.everyone(overlay.umount_all, mounted=lambda a, b: True,
                                    unmounter=lambda target: unmounter(target, busy=[merged['ann']]))
        self.assertEqual(released, [merged['bob']])
        self.assertEqual(result['unmounted'], {'ann': [], 'bob': [identifier]})
        self.assertEqual(len(err.splitlines()), 1, err)
        self.assertIn(merged['ann'], err)
        self.assertIn('target is busy', err)

    def test_a_mounted_game_is_refused_with_the_command_that_unmounts_it(self):
        entry, _root = self.adopted_root()
        account = types.SimpleNamespace(pw_name='ann', pw_uid=os.getuid(), pw_gid=os.getgid(), pw_dir=str(self.home))
        command = 'sudo wootc-games-overlay umount ann'
        with mock.patch.object(overlay, 'is_mounted', lambda a, b: True):
            self.assertIn(command, overlay.native(self.home, self.host, account)['failed'][0]['error'])
            with self.assertRaises(ValueError) as refused:
                overlay.fresh(self.home, self.host, entry['id'], account)
        self.assertIn(command, str(refused.exception))

    def test_the_unit_mounts_after_the_drive_and_stops_before_it(self):
        unit = {}
        for line in (ROOT / 'payload/migration/wootc-games-overlay.service').read_text().splitlines():
            key, separator, value = line.partition('=')
            if separator and not line.startswith('#'):
                unit.setdefault(key, []).extend(value.split())
        host, bridge = 'wootc-host-bind.service', 'wootc-passthrough.service'
        self.assertLessEqual({host, bridge}, set(unit['After']))
        self.assertEqual((unit['BindsTo'], unit['PartOf']), ([host], [bridge]))
        self.assertEqual((unit['Type'], unit['RemainAfterExit']), (['oneshot'], ['yes']))
        command = '/var/usrlocal/bin/wootc-games-overlay'
        self.assertEqual((unit['ExecStart'], unit['ExecStop']), ([command, 'mount-all'], [command, 'umount-all']))
        # systemd does not run ExecStop= for a unit that failed to start. One user
        # that fails (exit 1) must not leave the other users' games mounted for good.
        self.assertEqual(unit['SuccessExitStatus'], ['1'])
        self.assertEqual(unit['ExecStopPost'], [command, 'umount-all'])
        self.assertGreater(int(unit['TimeoutStartSec'][0]), 0)  # oneshot has no limit by default
        self.assertEqual(unit['WantedBy'], ['multi-user.target'])
        # The lower layers are on the read-only view. Nothing holds up the login.
        self.assertFalse({'Environment', 'Before', 'RequiredBy'} & set(unit))
        self.assertFalse((ROOT / 'payload/migration/wootc-games-overlay@.service').exists())

    def install_unit(self, shipped):
        """Run the lines of deploy.sh that install the unit: the target's /etc/systemd/system."""
        deploy = (ROOT / 'payload/deployer/deploy.sh').read_text(encoding='utf-8')
        helper = re.search(r'^    mig_opt\(\) \{.*?^    \}\n', deploy, re.M | re.S).group(0)
        block = re.search(r'^    mig_opt 644 wootc-games-overlay\.service .*?^    fi\n', deploy, re.M | re.S).group(0)
        base = Path(tempfile.mkdtemp(dir=self.tmp.name))
        source = base / 'migration'
        source.mkdir()
        if shipped:
            shutil.copy(ROOT / 'payload/migration/wootc-games-overlay.service', source)
        script = 'set -Eeuo pipefail\nlog() { :; }\n' + (helper + block).replace(
            '/usr/lib/wootc/migration', str(source)) + 'echo finished\n'
        done = subprocess.run(['bash', '-c', script], env={**os.environ, 'DEPLOY_ROOT': str(base / 'root')},
                              capture_output=True, text=True)
        self.assertEqual((done.returncode, done.stdout), (0, 'finished\n'), done.stderr)
        return base / 'root/etc/systemd/system'

    def test_the_deployer_enables_the_unit_only_when_it_is_shipped(self):
        link = 'multi-user.target.wants/wootc-games-overlay.service'
        units = self.install_unit(shipped=True)
        self.assertTrue((units / link).is_symlink())
        self.assertEqual((units / link).resolve(), (units / 'wootc-games-overlay.service').resolve(strict=True))
        self.assertFalse(os.path.lexists(self.install_unit(shipped=False) / link))
        module = (ROOT / 'payload/deployer/module-setup.sh').read_text(encoding='utf-8')
        self.assertIn('inst /usr/lib/wootc/migration/wootc-games-overlay.service\n', module)


if __name__ == '__main__':
    unittest.main()
