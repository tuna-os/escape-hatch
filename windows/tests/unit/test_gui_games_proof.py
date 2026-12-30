#!/usr/bin/env python3
"""Exercise the GUI Games Case A acceptance gate with observable failures."""
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import types
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
PROOF_SOURCE = ROOT / 'tests' / 'e2e' / 'gui-games-proof.py'
GUEST_SOURCE = ROOT / 'tests' / 'e2e' / 'gui-games-guest.py'
SEED_SOURCE = ROOT / 'tests' / 'e2e' / 'oem' / 'seed-profile.ps1'

RUN_ID = 'run-games-1'
PASSWORD = 'wootc-e2e-pass'
GAME_ID = 'wootc-quest-1234567890'
SAVE_REL = 'Documents/My Games/Wootc Quest/save01.sav'
SAVE_TEXT = f'wootc-quest-save {RUN_ID}\n'
MARKER_REL = f'Documents/My Games/Wootc Quest/linux-save-{RUN_ID}.sav'
MARKER_TEXT = f'wootc-linux-save-{RUN_ID}'


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class FakeGamesDesktop:
    def __init__(self, defect=None, windows_user='wootc'):
        self.defect = defect
        self.windows_user = windows_user
        self.events = []
        self.installed = defect not in ('install', 'install-fails', 'install-fails-listed', 'install-lies',
                                         'install-running', 'tooling-heroic')
        self.installs = 0
        self.polls = 0
        self.gui_open = False
        self.dialog = None  # None | 'prepare-confirm' | 'allow-confirm' | 'copy-confirm' | 'copied-ok' | 'heroic-error'
        self.polkit = None  # None | 'prepare' | 'copy'
        self.polkit_focused = True
        self.prepared = False
        self.override_allowed = False
        self.native_copied = False
        self.overlay_mounted = False
        self.overlay_service_active = True
        self.has_marker = False
        self.windows_has_marker = False
        self.heroic_running = False
        self.heroic_probes = 0
        self.pid_seq = 100
        self.typed = []

    def _game_root(self):
        return f'/home/wootc/.local/share/wootc/games/{GAME_ID}'

    def _game_folder(self):
        return f'{self._game_root()}/{"native" if self.native_copied else "merged"}'

    def _prefix_dir(self):
        return f'{self._game_root()}/prefix/drive_c/users/wootc'

    def _buttons(self):
        # GTK 4 over AT-SPI never sets ENABLED (run 52633832246); SENSITIVE says whether a button works.
        if self.dialog == 'prepare-confirm':
            return [{'name': 'Cancel', 'showing': True, 'visible': True, 'enabled': False, 'sensitive': True},
                    {'name': 'Prepare', 'showing': True, 'visible': True, 'enabled': False, 'sensitive': True}]
        if self.dialog == 'allow-confirm':
            return [{'name': 'Cancel', 'showing': True, 'visible': True, 'enabled': False, 'sensitive': True},
                    {'name': 'Allow Access', 'showing': True, 'visible': True, 'enabled': False, 'sensitive': True}]
        if self.dialog == 'copy-confirm':
            return [{'name': 'Cancel', 'showing': True, 'visible': True, 'enabled': False, 'sensitive': True},
                    {'name': 'Copy to Linux', 'showing': True, 'visible': True, 'enabled': False, 'sensitive': True}]
        if self.dialog == 'copied-ok':
            return [{'name': 'OK', 'showing': True, 'visible': True, 'enabled': False, 'sensitive': True}]
        if self.dialog == 'heroic-error':
            return [{'name': 'OK', 'showing': True, 'visible': True, 'enabled': False, 'sensitive': True}]
        buttons = []
        if not self.prepared:
            buttons.append({'name': 'Prepare Wootc Quest', 'showing': True, 'visible': True,
                            'enabled': False, 'sensitive': self.polkit is None})
        else:
            if not self.override_allowed:
                buttons.append({'name': 'Allow Access to the prepared games for Heroic', 'showing': True,
                                'visible': True, 'enabled': False, 'sensitive': True})
            if not self.native_copied:
                buttons.append({'name': 'Copy the prepared games to Linux', 'showing': True,
                                'visible': True, 'enabled': False, 'sensitive': self.polkit is None})
            buttons.append({'name': 'Open Heroic to sign in to GOG', 'showing': True,
                            'visible': True, 'enabled': False, 'sensitive': True})
        return buttons

    def _texts(self):
        if self.defect == 'reworded-ui':
            return [{'role': 'label', 'name': 'Reworded Heading', 'description': '', 'text': 'Reworded Heading', 'showing': True}]
        texts = [{'role': 'label', 'name': 'Your Windows Games', 'description': '', 'text': 'Your Windows Games', 'showing': True}]
        if self.dialog == 'copied-ok':
            texts.append({'role': 'label', 'name': 'The Games Were Copied', 'description': '', 'text': 'The Games Were Copied', 'showing': True})
            texts.append({'role': 'label', 'name': f'Copied: Wootc Quest\nNew folder: {self._game_root()}/native', 'description': '', 'text': f'Copied: Wootc Quest\nNew folder: {self._game_root()}/native', 'showing': True})
        if self.dialog == 'heroic-error':
            texts.append({'role': 'label', 'name': 'Could Not Open Heroic', 'description': '', 'text': 'Could Not Open Heroic', 'showing': True})
            texts.append({'role': 'label', 'name': 'Heroic exited immediately', 'description': '', 'text': 'Heroic exited immediately', 'showing': True})
        if self.prepared:
            texts.append({'role': 'list item', 'name': 'Add Wootc Quest in Heroic', 'description': 'Prepared.', 'text': '', 'showing': True})
            texts.append({'role': 'list item', 'name': 'Access for Heroic',
                          'description': 'Heroic can use the prepared games.' if self.override_allowed
                          else 'Heroic does not have access to the folder of the prepared games yet.',
                          'text': '', 'showing': True})
        return texts

    def observe(self, action, **kwargs):
        self.events.append((action, kwargs))
        if action == 'tooling':
            return {
                'gamesGui': self.defect != 'tooling-gui',
                'heroicInstalled': self.installed,
                'systemFlatpaks': ['com.heroicgameslauncher.hgl'] if self.installed else [],
                'libatspi': self.defect != 'tooling-accessibility',
                'gdm': self.defect != 'tooling-gdm',
                'bridgeGames': self.defect != 'tooling-bridge',
            }
        if action == 'provision':
            self.installs += 1
            return {'started': True, 'unit': 'wootc-e2e-heroic-install'}
        if action == 'provisioned':
            self.polls += 1
            if self.defect == 'install-running' and self.polls < 3:
                return {'finished': False, 'installed': True, 'unit': {'Result': 'success', 'ActiveState': 'activating'}}
            self.installed = self.defect in ('install', 'install-running', 'install-fails-listed')
            return {'finished': True, 'installed': self.installed or self.defect == 'install-lies',
                    'unit': {'Result': 'exit-code' if self.defect in ('install-fails', 'install-fails-listed') else 'success'}}
        if action == 'prepare':
            return {'prepared': True}
        if action == 'desktop':
            return {'Active': 'no' if self.defect == 'desktop' else 'yes', 'Type': 'wayland', 'Name': 'wootc', 'uid': 1000}
        if action == 'leave-overview':
            return {'before': True, 'after': False}
        if action == 'launch':
            if self.gui_open:
                raise RuntimeError('Existing wootc-games-gui process')
            self.gui_open = True
            self.pid_seq += 1
            return {'launched': ['/var/usrlocal/bin/wootc-games-gui'], 'unit': 'wootc-gui-games-1'}
        if action == 'closed':
            return {'processes': [{'pid': self.pid_seq}] if self.gui_open else []}
        if action == 'probe':
            if self.defect == 'accessibility':
                raise RuntimeError('No accessibility bus')
            gui = None
            if self.gui_open:
                gui = {
                    'process': {'pid': self.pid_seq, 'startTicks': str(self.pid_seq),
                                'uid': 0 if self.defect == 'root' else 1000,
                                'exe': '/usr/bin/python3',
                                'command': '/usr/bin/python3 /var/usrlocal/bin/wootc-games-gui'},
                    'windows': ['Your Games'],
                    'buttons': self._buttons(),
                    'texts': self._texts(),
                }
            polkit = {'showing': self.polkit is not None, 'focused': self.polkit_focused and self.polkit is not None,
                      'editable': self.polkit is not None, 'pkexecRunning': self.polkit is not None}
            return {'gui': gui, 'polkit': polkit, 'rejected': []}
        if action == 'click':
            target = kwargs['target']
            if not any(b['name'] == target and b['sensitive'] and b['visible'] for b in self._buttons()):
                raise RuntimeError(f'Button {target!r} not clickable')
            if target == 'Prepare Wootc Quest':
                self.dialog = 'prepare-confirm'
            elif target == 'Prepare':
                self.dialog = None
                if self.defect != 'no-polkit':
                    self.polkit = 'prepare'
            elif target == 'Allow Access to the prepared games for Heroic':
                self.dialog = 'allow-confirm'
            elif target == 'Cancel':
                if self.dialog == 'allow-confirm' and self.defect == 'allow-cancel-grants':
                    self.override_allowed = True
                self.dialog = None
            elif target == 'Allow Access':
                self.dialog = None
                if self.defect != 'allow-does-not-grant':
                    self.override_allowed = True
            elif target == 'Open Heroic to sign in to GOG':
                self.heroic_running = self.defect != 'heroic-crashes'
                if self.defect == 'heroic-crashes':
                    self.dialog = 'heroic-error'
            elif target == 'Copy the prepared games to Linux':
                self.dialog = 'copy-confirm'
            elif target == 'Copy to Linux':
                self.dialog = None
                self.polkit = 'copy'
            elif target == 'OK':
                self.dialog = None
            return {'clicked': target}
        if action == 'state':
            games_present = self.prepared or (self.defect == 'prepare-cancel-leaks' and ('click', {'target': 'Prepare'}) in self.events)
            saves = {}
            if self.prepared and self.defect != 'missing-save':
                saves[SAVE_REL] = {'text': SAVE_TEXT, 'size': len(SAVE_TEXT)}
            if self.has_marker and self.defect != 'lost-marker':
                saves[MARKER_REL] = {'text': MARKER_TEXT + '\n', 'size': len(MARKER_TEXT) + 1}
            sideload = None
            if self.prepared:
                folder = self._game_folder()
                if self.defect == 'sideload-still-merged':
                    folder = f'{self._game_root()}/merged'
                sideload = {'entries': [{'id': GAME_ID, 'title': 'Wootc Quest', 'launcher': 'gog',
                                         'gameFolder': folder,
                                         'executable': f'{folder}/DOSBOX/dosbox.exe',
                                         'winePrefix': f'{self._game_root()}/prefix'}]}
            mounts = {}
            if self.overlay_mounted and self.defect != 'no-overlay':
                mounts[f'{self._game_root()}/merged'] = 'overlay'
            override_lines = '[Context]\n'
            if self.override_allowed:
                override_lines += 'filesystems=~/.local/share/wootc/games;\n'
            return {
                'gamesDirExists': games_present,
                'gamesEntries': [GAME_ID] if games_present else [],
                'gameId': GAME_ID,
                'stateJson': {'id': GAME_ID, 'title': 'Wootc Quest', 'status': 'ready',
                              **({'nativeAt': 12345, 'nativePath': f'{self._game_root()}/native'}
                                 if self.native_copied and self.defect != 'no-native-state' else {})} if games_present else None,
                'nativeDirExists': self.native_copied and self.defect != 'no-native-dir',
                'nativeFiles': ['DOSBOX/dosbox.exe', 'quest.conf'] if self.native_copied and self.defect != 'no-native-dir' else [],
                'sideload': sideload,
                'overlayService': {'ActiveState': 'failed' if self.defect == 'service-failed' else ('active' if self.overlay_service_active else 'inactive')},
                'overlayMounts': mounts,
                'heroicOverride': override_lines,
                'prefixSaves': saves,
            }
        if action == 'heroic-sandbox':
            expected_prefix = self._prefix_dir()
            if (not self.override_allowed or self.defect == 'sandbox-fails'
                    or kwargs.get('game_dir') != self._game_folder()
                    or kwargs.get('prefix_dir') != expected_prefix
                    or kwargs.get('save_rel') != SAVE_REL
                    or kwargs.get('marker_rel') != MARKER_REL
                    or kwargs.get('marker_text') != MARKER_TEXT):
                return {'returncode': 1, 'stdout': '',
                        'stderr': f"unreadable: {kwargs.get('prefix_dir')}/{kwargs.get('save_rel')}"}
            self.has_marker = True
            return {'returncode': 0,
                    'stdout': f'GAME_READ=ok\nSAVE_READ={SAVE_TEXT.strip()}\nMARKER_WRITE={MARKER_TEXT}\n',
                    'stderr': ''}
        if action == 'windows-save':
            # The Windows profile lives under the account the seed recorded.
            # Any other name finds no profile, as on a real guest.
            found = kwargs.get('windows_user') == self.windows_user
            return {'savePresent': found and self.defect != 'windows-save-missing',
                    'saveText': SAVE_TEXT if found else '',
                    'markerPresent': self.defect == 'windows-mutated'}
        if action == 'go-native-check':
            reworded = self.defect in ('reworded-ui', 'gonative-blocks-reworded', 'gonative-zero-with-game-id')
            if not self.prepared or not self.native_copied or self.defect in ('gonative-blocks', 'gonative-blocks-reworded'):
                msg = (f'[reworded-block] pending migration ({GAME_ID})\n'
                       if reworded else
                       f'[block] adopted games not verified native — wootc: Wootc Quest ({GAME_ID})\n')
                return {'returncode': 1, 'stdout': msg, 'stderr': ''}
            if self.defect == 'gonative-zero-with-game-id':
                return {'returncode': 0, 'stdout': f'[reworded-ok] pending migration ({GAME_ID})\n', 'stderr': ''}
            return {'returncode': 0, 'stdout': '[reworded-ok] running from root.disk\n' if reworded else '[ok] running from root.disk\n', 'stderr': ''}
        if action == 'heroic-probe':
            self.heroic_probes += 1
            return {'started': self.heroic_running, 'processes': [{'pid': 555}] if self.heroic_running else []}
        if action == 'heroic-stop':
            self.heroic_running = False
            return {'stopped': True}
        raise AssertionError(f'Unknown action {action}')

    def keys(self, keys):
        self.events.append(('keys', keys))
        if keys == ['alt-f4']:
            if self.dialog is not None:
                self.dialog = None
            else:
                self.gui_open = False
            return
        if self.polkit is not None:
            if keys == ['esc']:
                self.polkit = None
                return
            self.typed.extend(keys)
            if keys[-1] == 'ret':
                if self.polkit == 'prepare':
                    self.prepared = True
                    self.overlay_mounted = True
                elif self.polkit == 'copy':
                    self.native_copied = True
                    self.overlay_mounted = False
                    self.dialog = 'copied-ok'
                self.polkit = None

    def screenshot(self, stage):
        self.events.append(('screenshot', stage))


class GateTests(unittest.TestCase):
    def run_phase(self, desktop, phase='first-boot', password=PASSWORD, windows_user='wootc'):
        mod = load_module('gui_games_proof', PROOF_SOURCE)
        with tempfile.TemporaryDirectory() as directory:
            now = [0]
            def pause(seconds):
                now[0] += 15
            proof = mod.Proof(desktop, RUN_ID, password, Path(directory) / 'observations.jsonl', pause, lambda: now[0],
                              windows_user=windows_user)
            result = proof.run(phase)
            evidence = (Path(directory) / 'observations.jsonl').read_text()
            return result, evidence

    def test_first_boot_and_second_boot_copy_pass(self):
        desktop = FakeGamesDesktop()
        first, first_ev = self.run_phase(desktop, 'first-boot')
        self.assertEqual(first['phase'], 'first-boot')
        self.assertEqual(first['gameId'], GAME_ID)
        self.assertTrue(first['heroicProbe']['started'])
        self.assertFalse(desktop.gui_open)
        self.assertFalse(desktop.heroic_running)
        self.assertTrue(desktop.prepared)
        self.assertTrue(desktop.override_allowed)
        self.assertTrue(desktop.has_marker)
        self.assertNotIn('heroic-error-ok-click', first_ev)
        self.assertNotIn(PASSWORD, first_ev)

        # Simulate real reboot: overlay remounted by wootc-games-overlay.service,
        # native not copied yet, save marker survived.
        desktop.overlay_mounted = True
        desktop.overlay_service_active = True
        second, second_ev = self.run_phase(desktop, 'copy')
        self.assertEqual(second['phase'], 'copy')
        self.assertTrue(second['goNativePassed'])
        self.assertTrue(second['markerIntact'])
        self.assertFalse(desktop.gui_open)
        self.assertIn('copied-dialog', second_ev)
        self.assertNotIn(PASSWORD, second_ev)

    def test_missing_heroic_is_installed_then_held_to_every_observation(self):
        desktop = FakeGamesDesktop('install')
        mod = load_module('gui_games_proof', PROOF_SOURCE)
        with tempfile.TemporaryDirectory() as directory:
            proof = mod.Proof(desktop, RUN_ID, PASSWORD, Path(directory) / 'obs.jsonl', lambda s: None, lambda: 0)
            res = proof.run('first-boot')
        self.assertEqual(res['heroicSource'], 'fixture-flatpak')
        self.assertEqual(desktop.installs, 1)

    def test_launch_waits_for_install_unit_not_listing(self):
        desktop = FakeGamesDesktop('install-running')
        mod = load_module('gui_games_proof', PROOF_SOURCE)
        with tempfile.TemporaryDirectory() as directory:
            proof = mod.Proof(desktop, RUN_ID, PASSWORD, Path(directory) / 'obs.jsonl', lambda s: None, lambda: 0)
            proof.run('first-boot')
        self.assertEqual(desktop.polls, 3)

    def test_failed_or_unconfirmed_install_fails_the_gate(self):
        for defect in ('install-fails', 'install-fails-listed', 'install-lies'):
            with self.subTest(defect=defect), self.assertRaisesRegex(RuntimeError, 'Heroic'):
                self.run_phase(FakeGamesDesktop(defect), 'first-boot')

    def test_second_boot_never_reinstalls_lost_heroic(self):
        desktop = FakeGamesDesktop('install')
        desktop.prepared = True
        desktop.override_allowed = True
        desktop.overlay_mounted = True
        desktop.has_marker = True
        with self.assertRaisesRegex(RuntimeError, 'Heroic'):
            self.run_phase(desktop, 'copy')
        self.assertEqual(desktop.installs, 0)

    def test_defects_in_first_boot_fail_honestly(self):
        for defect in ('tooling-gui', 'tooling-accessibility', 'tooling-gdm', 'tooling-bridge',
                       'desktop', 'accessibility', 'root', 'prepare-cancel-leaks', 'no-polkit',
                       'no-overlay', 'missing-save', 'allow-cancel-grants', 'allow-does-not-grant',
                       'sandbox-fails', 'windows-mutated', 'windows-save-missing'):
            with self.subTest(defect=defect), self.assertRaises(RuntimeError):
                self.run_phase(FakeGamesDesktop(defect), 'first-boot')

    def test_windows_account_name_reaches_the_windows_save_check(self):
        # Enterprise and LTSC guests log on as docker, not wootc.
        for phase in ('first-boot', 'copy'):
            with self.subTest(phase=phase):
                desktop = FakeGamesDesktop(windows_user='docker')
                if phase == 'copy':
                    desktop.prepared = True
                    desktop.override_allowed = True
                    desktop.overlay_mounted = True
                    desktop.has_marker = True
                self.run_phase(desktop, phase, windows_user='docker')
                sent = [e[1].get('windows_user') for e in desktop.events if e[0] == 'windows-save']
                self.assertTrue(sent)
                self.assertEqual(set(sent), {'docker'})

    def test_wrong_windows_account_name_fails_the_gate(self):
        with self.assertRaises(RuntimeError):
            self.run_phase(FakeGamesDesktop(windows_user='docker'), 'first-boot')

    def test_heroic_crash_is_recorded_without_faking_game_start(self):
        desktop = FakeGamesDesktop('heroic-crashes')
        first, ev = self.run_phase(desktop, 'first-boot')
        self.assertFalse(first['heroicProbe']['started'])
        self.assertFalse(desktop.gui_open)
        self.assertIn('heroic-probe', ev)
        self.assertIn('heroic-post-probe', ev)
        self.assertIn('Could Not Open Heroic', ev)
        self.assertIn('heroic-error-ok-click', ev)
        self.assertIn('heroic-error-dismissed', ev)

    def test_proof_does_not_pin_app_sentence_wording(self):
        desktop = FakeGamesDesktop('reworded-ui')
        first, _ = self.run_phase(desktop, 'first-boot')
        self.assertEqual(first['phase'], 'first-boot')
        self.assertTrue(desktop.prepared)
        self.assertTrue(desktop.override_allowed)
        self.assertFalse(desktop.gui_open)

        desktop.overlay_mounted = True
        desktop.overlay_service_active = True
        second, second_ev = self.run_phase(desktop, 'copy')
        self.assertEqual(second['phase'], 'copy')
        self.assertTrue(desktop.native_copied)
        self.assertTrue(second['goNativePassed'])
        self.assertFalse(desktop.gui_open)
        self.assertIn('[reworded-block]', second_ev)
        self.assertIn('[reworded-ok]', second_ev)

    def test_wait_retries_subprocess_timeout_expired_until_deadline(self):
        mod = load_module('gui_games_proof', PROOF_SOURCE)
        attempts = [0]
        now = [0]

        class TimeoutTransport:
            def observe(self, action, **kwargs):
                attempts[0] += 1
                if attempts[0] < 3:
                    raise subprocess.TimeoutExpired(['podman', 'exec'], 45)
                return {'ready': True}

        with tempfile.TemporaryDirectory() as directory:
            proof = mod.Proof(TimeoutTransport(), RUN_ID, PASSWORD, Path(directory) / 'obs.jsonl',
                              lambda s: now.__setitem__(0, now[0] + s), lambda: now[0])
            observed = proof.wait('slow-call', 'probe', lambda v: v.get('ready'), seconds=10)
        self.assertEqual(observed, {'ready': True})
        self.assertEqual(attempts[0], 3)

        attempts[0] = 0
        now[0] = 0

        class AlwaysTimeoutTransport:
            def observe(self, action, **kwargs):
                attempts[0] += 1
                raise subprocess.TimeoutExpired(['podman', 'exec'], 45)

        with tempfile.TemporaryDirectory() as directory:
            evidence = Path(directory) / 'obs.jsonl'
            proof = mod.Proof(AlwaysTimeoutTransport(), RUN_ID, PASSWORD, evidence,
                              lambda s: now.__setitem__(0, now[0] + s), lambda: now[0])
            with self.assertRaisesRegex(RuntimeError, 'slow-call: required observation absent'):
                proof.wait('slow-call', 'probe', lambda v: v.get('ready'), seconds=3)
            self.assertEqual(attempts[0], 3)
            self.assertIn('slow-call-failed', evidence.read_text())

    def test_defects_in_second_boot_copy_fail_honestly(self):
        for defect in ('service-failed', 'no-overlay', 'lost-marker', 'gonative-blocks',
                       'gonative-blocks-reworded', 'gonative-zero-with-game-id',
                       'no-native-dir', 'no-native-state', 'sideload-still-merged',
                       'windows-mutated'):
            with self.subTest(defect=defect):
                desktop = FakeGamesDesktop(defect)
                desktop.prepared = True
                desktop.override_allowed = True
                desktop.overlay_mounted = True
                desktop.has_marker = True
                with self.assertRaises(RuntimeError):
                    self.run_phase(desktop, 'copy')


    def test_missing_save_failure_names_what_prepare_recorded(self):
        mod = load_module('gui_games_proof', PROOF_SOURCE)
        proof = mod.Proof(None, RUN_ID, PASSWORD, Path('unused'))
        folder = r'C:\Users\wootc\Documents\My Games\Wootc Quest'
        with self.assertRaises(RuntimeError) as raised:
            proof._check_saves({'prefixSaves': {}, 'saveFolders': [folder],
                                'inventoryUnreadable': [{'path': 'saveFolders', 'error': 'bad-listing'}],
                                'stateJson': {'saves': [], 'savesSkipped': [
                                    {'path': folder, 'reason': 'OSError: copy-broke'}]}},
                               expect_marker=False)
        message = str(raised.exception)
        for part in ('Wootc Quest', 'copy-broke', 'bad-listing'):
            self.assertIn(part, message)

    def test_guest_state_reports_the_recorded_save_folders(self):
        guest = load_module('gui_games_guest', GUEST_SOURCE)
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / '.config/wootc'
            config.mkdir(parents=True)
            (config / 'bridge-games.json').write_text(json.dumps({
                'saveFolders': [{'path': '/x', 'windowsPath': 'C:\\Users\\a\\Saved Games\\Q'}],
                'unreadable': [{'path': 'saveFolders', 'error': 'no'}]}))
            user = types.SimpleNamespace(pw_dir=directory, pw_uid=1000)
            with patch.object(guest.pwd, 'getpwnam', lambda name: user), \
                    patch.object(guest, 'run', lambda *a, **k: ''), \
                    patch.object(guest, 'run_result', lambda *a, **k: {'returncode': 0, 'stdout': '', 'stderr': ''}), \
                    patch.object(guest.shutil, 'which', lambda name: None):
                seen = guest.state()
        self.assertEqual(seen['saveFolders'], ['C:\\Users\\a\\Saved Games\\Q'])
        self.assertEqual(seen['inventoryUnreadable'], [{'path': 'saveFolders', 'error': 'no'}])


class TransportTests(unittest.TestCase):
    def test_hmp_key_input_ends_in_newline_and_monitor_error_is_fatal(self):
        mod = load_module('gui_games_proof', PROOF_SOURCE)
        class Monitor:
            def __init__(self, response):
                self.response, self.sent, self.reads = response, [], 0
            def settimeout(self, seconds): pass
            def connect(self, path): self.path = path
            def recv(self, count):
                self.reads += 1
                return b'(qemu)' if self.reads == 1 else self.response
            def sendall(self, data): self.sent.append(data)
            def close(self): pass
        transport = mod.Transport('podman', 'wootc-e2e-windows', RUN_ID, Path('/tmp'))
        for failed in (False, True):
            monitor = Monitor(b'Error: unsupported command' if failed else b'(qemu)')
            def command(args, seconds=45):
                with patch('socket.socket', return_value=monitor), patch('time.sleep'), patch('sys.argv', ['hmp', args[6]]):
                    exec(compile(args[5], 'hmp-proof', 'exec'), {})
            transport.command = command
            if failed:
                with self.assertRaisesRegex(RuntimeError, 'unsupported'):
                    transport.keys(['esc'])
            else:
                transport.keys(['esc'])
            self.assertEqual(monitor.sent, [b'sendkey esc 40\n'])

    def test_positive_linux_identity_is_required(self):
        mod = load_module('gui_games_proof', PROOF_SOURCE)
        transport = mod.Transport('podman', 'wootc-e2e-windows', RUN_ID, Path('/tmp'))
        transport.command = lambda args, seconds=45: ''
        transport.qga = lambda *args: 'Windows_NT' if '/usr/bin/uname' in args else ''
        with self.assertRaisesRegex(RuntimeError, 'positive Linux'):
            transport.stage()

    def test_password_keys_mapping(self):
        mod = load_module('gui_games_proof', PROOF_SOURCE)
        self.assertEqual(mod.password_keys('wootc-e2e-pass'),
                         ['w', 'o', 'o', 't', 'c', 'minus', 'e', '2', 'e', 'minus', 'p', 'a', 's', 's'])
        self.assertEqual(mod.password_keys('Ab!_1.'),
                         ['shift-a', 'b', 'shift-1', 'shift-minus', '1', 'dot'])
        with self.assertRaises(RuntimeError):
            mod.password_keys('bad pass')

    def test_qga_passes_exec_timeout_for_long_guest_actions(self):
        mod = load_module('gui_games_proof', PROOF_SOURCE)
        transport = mod.Transport('podman', 'wootc-e2e-windows', RUN_ID, Path('/tmp'))
        calls = []

        def fake_command(args, seconds=45):
            calls.append((args, seconds))
            return '{"returncode": 0, "stdout": "", "stderr": ""}'

        transport.command = fake_command
        transport.observe('heroic-sandbox', game_dir='g', prefix_dir='p',
                          save_rel=SAVE_REL, marker_rel=MARKER_REL, marker_text=MARKER_TEXT)
        transport.observe('go-native-check')
        self.assertEqual(calls[0][1], 180)
        self.assertIn('--exec-timeout', calls[0][0])
        self.assertEqual(calls[0][0][calls[0][0].index('--exec-timeout') + 1], '150')
        self.assertEqual(calls[1][1], 360)
        self.assertEqual(calls[1][0][calls[1][0].index('--exec-timeout') + 1], '330')

    def test_wait_retries_transport_command_timeout_expired(self):
        mod = load_module('gui_games_proof', PROOF_SOURCE)
        transport = mod.Transport('podman', 'wootc-e2e-windows', RUN_ID, Path('/tmp'))
        calls = [0]
        now = [0]

        def fake_run(args, text=True, capture_output=True, timeout=45):
            calls[0] += 1
            if calls[0] == 1:
                raise subprocess.TimeoutExpired(args, timeout)
            return type('Proc', (), {'returncode': 0, 'stdout': '{"ready": true}', 'stderr': ''})()

        with tempfile.TemporaryDirectory() as directory, patch.object(mod.subprocess, 'run', side_effect=fake_run):
            proof = mod.Proof(transport, RUN_ID, PASSWORD, Path(directory) / 'obs.jsonl',
                              lambda s: now.__setitem__(0, now[0] + s), lambda: now[0])
            observed = proof.wait('slow-qga', 'tooling', lambda v: v.get('ready'), seconds=10)
        self.assertEqual(observed, {'ready': True})
        self.assertEqual(calls[0], 2)


class GuestIdentityTests(unittest.TestCase):
    def test_every_observed_action_is_accepted_by_the_guest(self):
        proof = PROOF_SOURCE.read_text()
        guest = GUEST_SOURCE.read_text()
        observed = set(re.findall(r'observe\("([a-z-]+)"', proof)) | set(re.findall(r'self\.wait\("[^"]+", "([a-z-]+)"', proof))
        choices = set(re.findall(r'"([a-z-]+)"', re.search(r'add_argument\("action", choices=\[([^\]]+)\]', guest).group(1)))
        self.assertTrue(observed)
        self.assertLessEqual(observed, choices, f'guest rejects {sorted(observed - choices)}')

    def test_games_gui_and_gnome_shell_identity(self):
        guest = load_module('gui_games_guest', GUEST_SOURCE)
        gui_proc = {'pid': 50, 'startTicks': '50', 'uid': 1000, 'exe': '/usr/bin/python3.12',
                    'command': '/usr/bin/python3 /var/usrlocal/bin/wootc-games-gui'}
        other_py = {'pid': 51, 'startTicks': '51', 'uid': 1000, 'exe': '/usr/bin/python3.12',
                    'command': '/usr/bin/python3 /tmp/other.py'}
        shell_proc = {'pid': 60, 'startTicks': '60', 'uid': 1000, 'exe': '/usr/bin/gnome-shell',
                      'command': '/usr/bin/gnome-shell'}
        with patch.object(guest, 'process', return_value=gui_proc):
            self.assertEqual(guest.games_gui_identity(50, 1000)['pid'], 50)
            self.assertIsNone(guest.games_gui_identity(50, 0))
        with patch.object(guest, 'process', return_value=other_py):
            self.assertIsNone(guest.games_gui_identity(51, 1000))
        with patch.object(guest, 'process', side_effect=[gui_proc, {**gui_proc, 'startTicks': 'reused'}]):
            with self.assertRaisesRegex(RuntimeError, 'changed during'):
                guest.games_gui_identity(50, 1000)
        with patch.object(guest, 'process', return_value=shell_proc):
            self.assertEqual(guest.gnome_shell_identity(60, 1000)['pid'], 60)
            self.assertIsNone(guest.gnome_shell_identity(60, 0))

    def test_has_games_override_parser(self):
        mod = load_module('gui_games_proof', PROOF_SOURCE)
        self.assertTrue(mod.has_games_override('[Context]\nfilesystems=~/.local/share/wootc/games;\n'))
        self.assertTrue(mod.has_games_override('[Context]\nfilesystems=/home/wootc/.local/share/wootc/games:rw;\n'))
        self.assertFalse(mod.has_games_override('[Context]\nfilesystems=~/.local/share/wootc/games:ro;\n'))
        self.assertFalse(mod.has_games_override('[Context]\nfilesystems=!~/.local/share/wootc/games;\n'))
        self.assertFalse(mod.has_games_override('[Context]\nfilesystems=home;\n'))

    def test_heroic_sandbox_exits_on_unreadable_save_and_state_handles_no_overlay(self):
        guest = load_module('gui_games_guest', GUEST_SOURCE)
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / 'home' / 'wootc'
            game = home / '.local/share/wootc/games' / GAME_ID
            (game / 'merged').mkdir(parents=True)
            (game / 'prefix/drive_c/users/wootc').mkdir(parents=True)
            acct = type('Acct', (), {'pw_name': 'wootc', 'pw_uid': 1000, 'pw_dir': str(home)})()
            seen_cmds = []

            def fake_run_result(args, timeout=60):
                seen_cmds.append(args)
                if args[0] == 'findmnt':
                    return {'returncode': 0, 'stdout': '/ overlay\n', 'stderr': ''}
                return {'returncode': 1, 'stdout': '', 'stderr': 'unreadable'}

            with patch.object(guest.pwd, 'getpwnam', return_value=acct), \
                 patch.object(guest, 'run_result', side_effect=fake_run_result):
                res = guest.heroic_sandbox(
                    str(game / 'merged'),
                    str(game / 'prefix/drive_c/users/wootc'),
                    SAVE_REL, MARKER_REL, MARKER_TEXT)
                self.assertEqual(res['returncode'], 1)
                shell_script = seen_cmds[0][seen_cmds[0].index('-c') + 1]
                self.assertIn('test -r "$2/$3" || {', shell_script)
                self.assertIn('exit 1', shell_script)

                with patch.object(guest, 'run', return_value='ActiveState=inactive\n'):
                    st = guest.state()
                self.assertEqual(st['overlayMounts'], {})
            self.assertNotIn('-t', seen_cmds[1])


# A button as run 52633832246 reported it: usable, but without the ENABLED state.
OBSERVED_FLAGS = {'editable': False, 'enabled': False, 'focused': False,
                  'sensitive': True, 'showing': True, 'visible': True}


class DiagnosticTests(unittest.TestCase):
    def test_observed_gtk4_button_matches_only_while_sensitive_and_visible(self):
        mod = load_module('gui_games_proof', PROOF_SOURCE)
        guest = load_module('gui_games_guest', GUEST_SOURCE)
        for change, usable in (({}, True), ({'sensitive': False}, False), ({'visible': False}, False)):
            with self.subTest(change=change):
                flags = {**OBSERVED_FLAGS, **change}
                probe = {'gui': {'buttons': [{'name': 'Prepare Wootc Quest', **flags}]}}
                self.assertEqual(mod.has_button(probe, 'Prepare Wootc Quest'), usable)

                acc = guest.Accessibility.__new__(guest.Accessibility)
                acc._desktop_apps = lambda: (1000, ['app'])
                acc._walk = lambda root, limit, deadline: ['node']
                acc._flags = lambda node: flags
                acc.call = lambda name, *args: 1
                acc.string = lambda name, *args: {
                    'atspi_accessible_get_role_name': 'button',
                    'atspi_accessible_get_name': 'Prepare Wootc Quest',
                    'atspi_action_get_action_name': 'click'}[name]
                acc.lib = type('Lib', (), {
                    'atspi_accessible_get_component_iface': staticmethod(lambda node: None),
                    'atspi_accessible_get_action_iface': staticmethod(lambda node: 'action')})()
                with patch.object(guest, 'games_gui_identity', lambda pid, uid: {'pid': pid}), \
                        patch.object(guest, 'verify_process', lambda snapshot: None):
                    if usable:
                        self.assertEqual(acc.click('Prepare Wootc Quest')['action'], 'click')
                    else:
                        with self.assertRaisesRegex(RuntimeError, 'found 0'):
                            acc.click('Prepare Wootc Quest')

    def test_failed_probe_wait_reports_button_flags_and_takes_a_screenshot(self):
        mod = load_module('gui_games_proof', PROOF_SOURCE)
        probe = {'gui': {'windows': [], 'buttons': [{'name': 'Prepare Wootc Quest', **OBSERVED_FLAGS,
                                                     'sensitive': False}]},
                 'polkit': {'showing': False}, 'rejected': []}

        for broken in (False, True):
            shots = []

            class Desktop:
                def observe(self, action, **kwargs):
                    return probe

                def screenshot(self, stage):
                    shots.append(stage)
                    if broken:
                        raise OSError('monitor gone')

            now = [0]
            with self.subTest(broken=broken), tempfile.TemporaryDirectory() as directory:
                evidence = Path(directory) / 'obs.jsonl'
                proof = mod.Proof(Desktop(), RUN_ID, PASSWORD, evidence,
                                  lambda s: now.__setitem__(0, now[0] + s), lambda: now[0])
                with self.assertRaisesRegex(RuntimeError, 'initial: required observation absent') as raised:
                    proof.wait('initial', 'probe', lambda v: False, 2)
                self.assertIn("'enabled': False, 'sensitive': False", str(raised.exception))
                self.assertEqual(shots, ['initial-failed'])
                self.assertEqual('monitor gone' in evidence.read_text(), broken)

    def test_both_button_role_names_are_probed_and_clicked(self):
        guest = load_module('gui_games_guest', GUEST_SOURCE)
        for reported in ('push button', 'button'):
            with self.subTest(role=reported):
                acc = guest.Accessibility.__new__(guest.Accessibility)
                acc._desktop_apps = lambda: (1000, ['app'])
                acc._walk = lambda root, limit, deadline: ['node']
                acc._flags = lambda node: dict.fromkeys(
                    ('editable', 'enabled', 'focused', 'sensitive', 'showing', 'visible'), True)
                acc.string = lambda name, *args, reported=reported: (
                    reported if name.endswith('role_name') else 'OK' if name == 'atspi_accessible_get_name' else '')
                acc.call = lambda name, *args: 1
                acc.lib = type('Lib', (), {
                    'atspi_accessible_get_component_iface': lambda self, node: None,
                    'atspi_accessible_get_action_iface': lambda self, node: 'action'})()
                proc = {'pid': 1}
                with patch.object(guest, 'games_gui_identity', return_value=proc), \
                     patch.object(guest, 'verify_process'), \
                     patch.object(guest, 'pkexec_running', return_value=False):
                    self.assertEqual([b['name'] for b in acc.probe()['gui']['buttons']], ['OK'])
                    self.assertEqual(acc.click('OK')['clicked'], 'OK')
                    self.assertEqual(acc.click('OK', 'button')['clicked'], 'OK')
                    with self.assertRaises(RuntimeError):
                        acc.click('OK', 'toggle button')

    def _timeout_error(self, observed):
        mod = load_module('gui_games_proof', PROOF_SOURCE)

        class Stuck:
            def observe(self, action, **kwargs):
                if isinstance(observed, Exception):
                    raise observed
                return observed

        now = [0]
        with tempfile.TemporaryDirectory() as directory:
            evidence = Path(directory) / 'obs.jsonl'
            proof = mod.Proof(Stuck(), RUN_ID, PASSWORD, evidence,
                              lambda s: now.__setitem__(0, now[0] + s), lambda: now[0])
            with self.assertRaises(RuntimeError) as caught:
                proof.wait('stage', 'probe', lambda v: False, seconds=2)
            return str(caught.exception), evidence.read_text()

    def test_probe_timeout_error_leads_with_the_diagnosis_and_is_bounded(self):
        button = {'name': 'Prepare Wootc Quest', 'visible': True}
        hidden = {'name': 'Hidden', 'visible': False}
        observed = {'gui': {'process': {}, 'texts': [{'text': 'x' * 9000}], 'windows': ['Your Games'],
                            'buttons': [button, hidden]},
                    'polkit': {'showing': False}, 'rejected': [{'app': 'other-app', 'why': ['y' * 9000]}]}
        message, evidence = self._timeout_error(observed)
        self.assertLess(len(message), 1400)
        for wanted in ('Prepare Wootc Quest', 'Your Games', 'showing', 'other-app'):
            self.assertIn(wanted, message)
        self.assertNotIn('Hidden', message)
        self.assertIn('x' * 9000, evidence)

    def test_transport_timeout_error_keeps_the_end_of_a_long_traceback(self):
        message, _ = self._timeout_error(RuntimeError('frame\n' * 2000 + 'RuntimeError: the cause'))
        self.assertLess(len(message), 1400)
        self.assertNotIn('\n', message)
        self.assertTrue(message.endswith('RuntimeError: the cause'))

    def test_screenshot_becomes_png_and_failed_conversion_keeps_the_ppm(self):
        mod = load_module('gui_games_proof', PROOF_SOURCE)
        for outcome in ('ok', 'fails', 'raises', 'absent'):
            with self.subTest(outcome=outcome), tempfile.TemporaryDirectory() as directory:
                output = Path(directory)
                transport = mod.Transport('podman', 'c', RUN_ID, output)
                transport.hmp = lambda commands: None

                def command(args, seconds=45, output=output):
                    if args[1] == 'cp':
                        (output / 'shot.ppm').write_bytes(b'P6')

                def ffmpeg(args, outcome=outcome, **kwargs):
                    if outcome == 'raises':
                        raise subprocess.TimeoutExpired(args, 1)
                    Path(args[-1]).write_bytes(b'png')
                    return subprocess.CompletedProcess(args, 0 if outcome == 'ok' else 1)

                transport.command = command
                found = None if outcome == 'absent' else '/usr/bin/ffmpeg'
                with patch.object(mod.shutil, 'which', return_value=found), \
                     patch.object(mod.subprocess, 'run', side_effect=ffmpeg):
                    transport.screenshot('shot')
                self.assertEqual(sorted(p.name for p in output.iterdir()),
                                 ['shot.png'] if outcome == 'ok' else ['shot.ppm'])


class SeedAndHarnessTests(unittest.TestCase):
    def test_seed_profile_has_no_bom_and_creates_save_under_my_games(self):
        raw = SEED_SOURCE.read_bytes()
        self.assertFalse(raw.startswith(b'\xef\xbb\xbf'), 'seed-profile.ps1 must not carry a UTF-8 BOM; migration_seed prepends it')
        self.assertNotIn(b'\r', raw)
        seed = raw.decode('utf-8')
        self.assertIn(r'My Games\Wootc Quest', seed)
        self.assertIn('$corpusFiles.Add($gogSaveFile)', seed)
        self.assertNotIn('#gogSave=', seed)
        games = load_module('wootc_games', ROOT / 'payload' / 'migration' / 'lib' / 'wootc_games.py')
        overlay = load_module('wootc_games_overlay', ROOT / 'payload' / 'migration' / 'lib' / 'wootc_games_overlay.py')
        safety = load_module('wootc_import_safety', ROOT / 'payload' / 'migration' / 'lib' / 'wootc_import_safety.py')
        with tempfile.TemporaryDirectory() as tmp:
            host = Path(tmp) / 'host'
            home = Path(tmp) / 'home'
            home.mkdir()
            profile = host / 'Users' / 'wootc'
            save_dir = profile / 'Documents' / 'My Games' / 'Wootc Quest'
            save_dir.mkdir(parents=True)
            (save_dir / 'save01.sav').write_text(SAVE_TEXT, encoding='utf-8')
            game_dir = host / 'GOG Games' / 'Wootc Quest'
            (game_dir / 'DOSBOX').mkdir(parents=True)
            (game_dir / 'DOSBOX' / 'dosbox.exe').write_text('MOCK', encoding='utf-8')
            found_saves = games.save_folders(host, profile, self.fail)
            self.assertEqual(len(found_saves), 1)
            self.assertEqual(found_saves[0]['windowsPath'], r'C:\Users\wootc\Documents\My Games\Wootc Quest')
            with safety.target_home(overlay.account_for(home, None)) as safe_home:
                copied = overlay.copy_saves(
                    {'title': 'Wootc Quest', 'path': str(game_dir)},
                    found_saves, safe_home, 'prefix/drive_c/users/wootc', host)
            self.assertEqual(copied, ['prefix/drive_c/users/wootc/Documents/My Games/Wootc Quest'])
            self.assertEqual((home / copied[0] / 'save01.sav').read_text(encoding='utf-8'), SAVE_TEXT)

    def test_drop_adopted_games_removes_empty_store_when_before_was_empty(self):
        check = load_module('migration_check', ROOT / 'tests' / 'e2e' / 'migration-check.py')
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            store = home / '.local/share/wootc/games'
            game = store / GAME_ID
            game.mkdir(parents=True)
            (home / '.config/wootc').mkdir(parents=True)
            (home / '.config/wootc/heroic-sideload.json').write_text('{}')
            acct = type('Acct', (), {'pw_name': 'wootc', 'pw_dir': str(home)})()
            with patch.object(check, 'run', return_value=type('R', (), {'returncode': 0, 'stdout': '', 'stderr': ''})()):
                problems = check.drop_adopted_games(acct, str(store), set())
            self.assertEqual(problems, [])
            self.assertFalse(store.exists())

    def _run_bash(self, script, **env_overrides):
        env = dict(os.environ)
        env.update(env_overrides)
        return subprocess.run(['bash', '-c', script], text=True, capture_output=True, env=env)

    def test_gui_games_options_valid_refuses_incompatible_and_allows_bitlocker_and_gui_install(self):
        gui_games_sh = ROOT / 'tests' / 'e2e' / 'lib' / 'gui-games.sh'
        script = f'set -euo pipefail; source "{gui_games_sh}"; gui_games_options_valid'
        refused = [
            {'LUKS_INSTALL': 'true'},
            {'MOK_MISS_FIRST': 'true'},
            {'MSIX_PACKAGE': 'true'},
            {'MSIX_UPDATE': 'true'},
            {'MSIX_USB_WRITE': 'true'},
            {'WOOTC_E2E_NATIVE_INSTALLER': 'msix'},
            {'RUN_PHASE3': 'true'},
            {'OFFLINE': 'true'},
            {'REPLACE_WINDOWS': 'true'},
            {'REMOVE_WINDOWS': 'true'},
            {'ENGINE_INSTALL': 'true'},
            {'SMALL_ESP_REFUSAL': 'true'},
            {'OWN_KERNEL': 'true'},
            {'STAGE1': 'true'},
            {'FAULT_INJECT': 'pre-reboot'},
            {'RECOVERY_CHECK': 'true'},
            {'FIRMWARE_DB': 'none'},
            {'WOOTC_E2E_SNAPSHOT_OUT': '/tmp/snapshot'},
        ]
        for combo in refused:
            with self.subTest(refused=combo):
                res = self._run_bash(script, GUI_GAMES='true', **combo)
                self.assertEqual(res.returncode, 1, f'{combo} unexpectedly passed: stdout={res.stdout!r} stderr={res.stderr!r}')
                self.assertIn('[FAIL] WOOTC_E2E_GUI_GAMES=1', res.stderr)

        allowed = [
            {'GUI_GAMES': 'true'},
            {'GUI_GAMES': 'true', 'WOOTC_E2E_BITLOCKER': 'on'},
            {'GUI_GAMES': 'true', 'GUI_INSTALL': 'true'},
            {'GUI_GAMES': 'true', 'WOOTC_E2E_BITLOCKER': 'on', 'GUI_INSTALL': 'true'},
            {'GUI_GAMES': 'true', 'FIRMWARE_DB': '2023'},
            {'GUI_GAMES': 'false', 'LUKS_INSTALL': 'true', 'MOK_MISS_FIRST': 'true', 'MSIX_PACKAGE': 'true'},
        ]
        for combo in allowed:
            with self.subTest(allowed=combo):
                res = self._run_bash(script, **combo)
                self.assertEqual(res.returncode, 0, f'{combo} unexpectedly failed: stderr={res.stderr!r}')
                self.assertEqual(res.stderr, '')

    def test_run_e2e_result_required_adds_gui_games_assertions_only_when_enabled(self):
        run_e2e = (ROOT / 'tests' / 'e2e' / 'run-e2e.sh').read_text()
        parse_match = re.search(
            r'case "\$\{WOOTC_E2E_GUI_GAMES:-0\}" in.*?esac',
            run_e2e,
            re.S,
        )
        req_match = re.search(
            r'if \[ "\$\{GUI_GAMES:-false\}" = true \]; then\n(?:    .*\n)+?fi',
            run_e2e,
        )
        self.assertIsNotNone(parse_match)
        self.assertIsNotNone(req_match)
        snippet = f'set -euo pipefail\n{parse_match.group(0)}\n{req_match.group(0)}\nprintf "%s" "$RESULT_REQUIRED"\n'
        expected = ['gui-games-prepare', 'gui-games-heroic-access', 'gui-games-remount', 'gui-games-copy']

        for initial in ('', 'gui-install,user-data-second-boot'):
            res_on = self._run_bash(snippet, WOOTC_E2E_GUI_GAMES='1', RESULT_REQUIRED=initial)
            self.assertEqual(res_on.returncode, 0, res_on.stderr)
            got_on = [x for x in res_on.stdout.split(',') if x]
            prefix = [x for x in initial.split(',') if x]
            self.assertEqual(got_on, prefix + expected)

            res_off = self._run_bash(snippet, WOOTC_E2E_GUI_GAMES='0', RESULT_REQUIRED=initial)
            self.assertEqual(res_off.returncode, 0, res_off.stderr)
            self.assertEqual(res_off.stdout, initial)

        with tempfile.TemporaryDirectory() as tmp:
            init = subprocess.run(
                ['python3', str(ROOT / 'tests' / 'e2e' / 'lib' / 'results.py'),
                 'init', str(Path(tmp) / 'ledger.jsonl'), RUN_ID,
                 '--scenario', 'full-cycle', '--required', ','.join(expected)],
                text=True, capture_output=True,
            )
            self.assertEqual(init.returncode, 0, init.stderr)

        res_bad = self._run_bash(snippet, WOOTC_E2E_GUI_GAMES='2', RESULT_REQUIRED='')
        self.assertEqual(res_bad.returncode, 2)

    def test_bitlocker_documents_second_boot_invokes_gui_games_second_boot_and_propagates_failure(self):
        run_e2e = (ROOT / 'tests' / 'e2e' / 'run-e2e.sh').read_text()
        fn_match = re.search(
            r'bitlocker_documents_second_boot\(\) \{\n.*?\n\}',
            run_e2e,
            re.S,
        )
        self.assertIsNotNone(fn_match)
        fn_def = fn_match.group(0)

        def invoke(gui_games, second_boot_rc):
            script = f'''set -euo pipefail
{fn_def}
RUN_ID="run-1"
EDIT_MARKER="marker-1"
USERDATA_PATH="/home/wootc/Documents/f"
WOOTC_E2E_GUI_DOCUMENTS=0
GUI_GAMES="{gui_games}"
CALLS="$1"
: > "$CALLS"
pass() {{ echo "pass $*" >> "$CALLS"; }}
fail() {{ echo "fail $*" >> "$CALLS"; }}
info() {{ :; }}
qga_call() {{
    if [[ "$*" == *"runuser"* ]]; then
        echo "$EDIT_MARKER"
    else
        echo "wootc-e2e-userdata $RUN_ID"
    fi
}}
gui_games_second_boot() {{
    echo "gui_games_second_boot" >> "$CALLS"
    return {second_boot_rc}
}}
bitlocker_documents_second_boot
'''
            with tempfile.TemporaryDirectory() as tmp:
                calls = Path(tmp) / 'calls'
                res = subprocess.run(['bash', '-c', script, '_', str(calls)], text=True, capture_output=True)
                return res.returncode, calls.read_text()

        rc_ok, calls_ok = invoke('true', 0)
        self.assertEqual(rc_ok, 0)
        self.assertIn('gui_games_second_boot', calls_ok)

        rc_fail, calls_fail = invoke('true', 1)
        self.assertEqual(rc_fail, 1)
        self.assertIn('gui_games_second_boot', calls_fail)

        rc_off, calls_off = invoke('false', 1)
        self.assertEqual(rc_off, 0)
        self.assertNotIn('gui_games_second_boot', calls_off)


if __name__ == '__main__':
    unittest.main()
