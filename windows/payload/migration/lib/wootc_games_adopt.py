#!/usr/bin/env python3
"""Heroic sideload entries (stage 4, first slice of issue #79).

    wootc_games_adopt.py <linux-user>

Reads ~/.config/wootc/bridge-games.json. For each game whose target is
`heroic-sideload` (itch.io and standalone games; GOG games have target
`heroic-gog` and are a later slice) and that can move,
it makes sure the stage 3 overlay and prefix exist and are mounted, and writes
~/.config/wootc/heroic-sideload.json. Heroic's own config files are never
touched: the manifest is a plain file for the guided "Add to Heroic" step.

Manifest, version 1:
  {"version": 1, "entries": [{
      "id": "<overlay game id>", "title": "...",
      "executable": "<path inside the overlay merged view>" | null,
      "gameFolder": "<overlay merged view>",
      "winePrefix": "<per-game prefix>",
      "check": ["<anti-cheat that needs a look>", ...],   # empty when none
      "needsExecutable": true|false}],                   # true: the user picks the .exe
   "skipped": [{"title": "...", "reason": "..."}]}

The executable is always under the merged view, never under /run/wootc/host,
so a game that writes next to its .exe writes to the Linux upper layer.
No network, no registry, nothing is written to the Windows drive.
"""
import importlib.util
import json
import os
from pathlib import Path, PureWindowsPath
import pwd
import sys

_spec = importlib.util.spec_from_file_location(
    'wootc_games_overlay', Path(__file__).resolve().parent / 'wootc_games_overlay.py')
overlay = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(overlay)
safety = overlay.safety

MANIFEST = '.config/wootc/heroic-sideload.json'
TARGET = 'heroic-sideload'


def relative_executable(game, lower):
    """Path parts of the game's .exe inside the game folder, or None."""
    raw = game.get('executable')
    if not raw or not isinstance(raw, str):
        return None
    windows = PureWindowsPath(raw.replace('/', '\\'))
    if windows.drive or windows.root:
        base = game.get('windowsPath')
        try:
            windows = windows.relative_to(PureWindowsPath(base)) if base else None
        except ValueError:
            windows = None
        if windows is None:
            return None
    parts = [p for p in windows.parts if p not in ('', '.')]
    if not parts or '..' in parts or not parts[-1].casefold().endswith('.exe'):
        return None
    # The file must exist in the (read-only) lower layer; compare case-insensitively.
    folder = Path(lower)
    resolved = []
    for index, part in enumerate(parts):
        try:
            names = os.listdir(folder)
        except OSError:
            return None
        match = part if part in names else next((n for n in sorted(names) if n.casefold() == part.casefold()), None)
        if match is None or (folder / match).is_symlink():
            return None
        folder = folder / match
        resolved.append(match)
    return resolved if folder.is_file() else None


def adopt(home_path, host, user, account=None, mounter=overlay.system_mount, mounted=overlay.is_mounted):
    host = Path(host)
    prepared = overlay.prepare(home_path, host, user, account)
    by_id = {entry['id']: entry for entry in prepared['games']}
    overlay.mount(home_path, host, account, mounter=mounter, mounted=mounted)
    home = safety.Home(overlay.account_for(home_path, account))
    try:
        record = overlay.read_json(home, overlay.RECORD) or {}
        result = {'version': 1, 'entries': [], 'skipped': []}
        for game in record.get('games') or []:
            title = game.get('title')
            if game.get('linuxTarget') != TARGET:
                continue
            identifier = overlay.game_id(game)
            state = by_id.get(identifier)
            root = Path(home.path) / overlay.GAMES / identifier
            if not (state is not None and state.get('nativeAt')):
                try:
                    direct = overlay.read_json(home, f'{overlay.GAMES}/{identifier}/state.json')
                except (OSError, overlay.Refusal):
                    direct = None
                native_dir = root / 'native'
                if isinstance(direct, dict) and direct.get('nativeAt') and native_dir.is_dir():
                    parts = relative_executable(game, native_dir)
                    result['entries'].append({
                        'id': identifier, 'title': title,
                        'executable': str(native_dir.joinpath(*parts)) if parts else None,
                        'gameFolder': str(native_dir), 'winePrefix': str(root / 'prefix'),
                        'check': [a.get('name') for a in game.get('antiCheat') or [] if a.get('linux') == 'check'],
                        'needsExecutable': parts is None})
                    continue
            lower, reason = overlay.game_lower(host, game)
            if state is not None and state.get('nativeAt'):
                # Native copy made: the launcher uses it and the overlay is no longer mounted.
                native = root / 'native'
                parts = relative_executable(game, lower) if lower is not None else None
                result['entries'].append({
                    'id': identifier, 'title': title,
                    'executable': str(native.joinpath(*parts)) if parts else None,
                    'gameFolder': str(native), 'winePrefix': str(root / 'prefix'),
                    'check': [a.get('name') for a in game.get('antiCheat') or [] if a.get('linux') == 'check'],
                    'needsExecutable': parts is None})
                continue
            if lower is None:
                result['skipped'].append({'title': title, 'reason': reason})
                continue
            if state is None or state['status'] != 'ready':
                result['skipped'].append({'title': title, 'reason': 'the game changed on Windows: '
                                          'set the old Linux layer aside with `wootc-games-overlay fresh`'})
                continue
            merged = root / 'merged'
            try:
                with home.directory(f'{overlay.GAMES}/{identifier}', create=False) as base, \
                        home.directory(f'{overlay.GAMES}/{identifier}/merged', create=False) as view:
                    up = mounted(base, view)
            except (OSError, overlay.Refusal):
                up = False
            if not up:
                result['skipped'].append({'title': title, 'reason': 'the Linux layer for this game '
                                          'could not be mounted (needs root and overlayfs on /run/wootc/host)'})
                continue
            parts = relative_executable(game, lower)
            result['entries'].append({
                'id': identifier, 'title': title,
                'executable': str(merged.joinpath(*parts)) if parts else None,
                'gameFolder': str(merged), 'winePrefix': str(root / 'prefix'),
                'check': [a.get('name') for a in game.get('antiCheat') or [] if a.get('linux') == 'check'],
                'needsExecutable': parts is None})
        home.record(MANIFEST, result)
        return result
    finally:
        home.close()


def main(argv):
    if len(argv) != 1:
        print('usage: wootc-games-adopt <linux-user>', file=sys.stderr)
        return 2
    account = pwd.getpwnam(argv[0])
    host = Path(os.environ.get('WOOTC_HOST', '/run/wootc/host'))
    print(json.dumps(adopt(account.pw_dir, host, argv[0], account)))
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main(sys.argv[1:]))
    except (OSError, ValueError, KeyError) as error:
        print(json.dumps({'status': 'failed', 'failed': [{'error': str(error)}]}))
        sys.exit(1)
