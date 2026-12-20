#!/usr/bin/env python3
"""Game overlay and prefix (issue #79, stage 3): inventory -> per-game overlayfs + prefix.

Run with: python3 tests/unit/test_games_overlay.py
A fake host tree stands in for /run/wootc/host. The mount command is a recorder:
no overlay is really mounted. The host tree is made read-only, so any write fails.
"""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import stat
import tempfile
import unittest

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
        self.mounts = []
        self.before = tree_digest(self.host)
        for path in [self.host, *self.host.rglob('*')]:
            path.chmod(path.stat().st_mode & ~0o222)
        self.addCleanup(self.writable)

    def writable(self):
        for path in [self.host, *self.host.rglob('*')]:
            path.chmod(path.stat().st_mode | 0o700)

    def run_prepare(self):
        return overlay.prepare(self.home, self.host, 'ann')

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
        overlay.mount(self.home, self.host, runner=self.mounts.append)
        self.assertEqual(len(self.mounts), 1)
        command = self.mounts[0]
        self.assertEqual(command[:4], ['mount', '-t', 'overlay', 'overlay'])
        options = command[command.index('-o') + 1]
        self.assertIn('lowerdir=' + str(self.game), options)
        self.assertIn('upperdir=' + str(root / 'upper'), options)
        self.assertIn('workdir=' + str(root / 'work'), options)
        self.assertEqual(command[-1], str(root / 'merged'))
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

    def test_changed_lower_layer_blocks_old_upper_until_fresh(self):
        entry = self.run_prepare()['games'][0]
        root = self.home / '.local/share/wootc/games' / entry['id']
        (root / 'upper/settings.ini').write_text('k=v')
        self.writable()
        (self.game / 'data.pak').write_bytes(b'y' * 200)  # Windows updated the game
        stale = self.run_prepare()['games'][0]
        self.assertEqual(stale['status'], 'stale')
        overlay.mount(self.home, self.host, runner=self.mounts.append)
        self.assertEqual(self.mounts, [])
        overlay.fresh(self.home, self.host, entry['id'])
        self.assertFalse((root / 'upper/settings.ini').exists())
        self.assertEqual(self.run_prepare()['games'][0]['status'], 'ready')
        overlay.mount(self.home, self.host, runner=self.mounts.append)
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
        overlay.umount(self.home, runner=calls.append, mounted=lambda p: False)
        self.assertEqual(calls, [])
        overlay.umount(self.home, runner=calls.append, mounted=lambda p: True)
        self.assertEqual(calls, [['umount', str(root / 'merged')]])

    def test_service_orders_after_host_bind_and_stops_before_it(self):
        text = (ROOT / 'payload/migration/wootc-games-overlay@.service').read_text()
        self.assertIn('wootc-host-bind.service', text.split('[Service]')[0])
        for key in ('After=', 'BindsTo='):
            self.assertTrue(any(l.startswith(key) and 'wootc-host-bind.service' in l
                                for l in text.splitlines()), key)


if __name__ == '__main__':
    unittest.main()
