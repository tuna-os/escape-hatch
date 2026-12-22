#!/usr/bin/env python3
"""Heroic sideload entries (stage 4, first part, of issue #79).

    wootc_games_adopt.py <linux-user>

Reads ~/.config/wootc/bridge-games.json. For each game whose target is
`heroic-sideload` (itch.io and standalone games) or `heroic-gog` (GOG games are
DRM-free, so they need no sign-in here; the GOG import is a later stage) and
that can move, it makes sure the stage 3 overlay and prefix exist and are
mounted, and writes ~/.config/wootc/heroic-sideload.json. Heroic's own config files are never
touched: the manifest is a plain file for the guided "Add to Heroic" step.

Manifest, version 1:
  {"version": 1, "entries": [{
      "id": "<overlay game id>", "title": "...",
      "launcher": "<inventory launcher name>",
      "executable": "<path inside the overlay merged view>" | null,
      "arguments": "<start arguments>" | null,           # data only: never run here
      "workingFolder": "<folder inside gameFolder>" | null,
      "gameFolder": "<overlay merged view>",
      "winePrefix": "<per-game prefix>",
      "check": ["<anti-cheat that needs a look>", ...],   # empty when none
      "needsExecutable": true|false}],                   # true: the user picks the .exe
   "skipped": [{"title": "...", "reason": "..."}]}

After `wootc-games-overlay native` the paths are under the game's native/ copy
instead of the merged view. They are never under /run/wootc/host,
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
TARGETS = ('heroic-sideload', 'heroic-gog')


def relative_parts(game, raw, game_folder):
    """Real path parts of a Windows path inside the game folder, or None."""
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
    if '..' in parts:
        return None
    # The path must exist in the given game folder; compare case-insensitively.
    folder = Path(game_folder)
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
    return resolved


def relative_executable(game, game_folder):
    """Path parts of the game's .exe inside the game folder, or None."""
    parts = relative_parts(game, game.get('executable'), game_folder)
    if not parts or not parts[-1].casefold().endswith('.exe'):
        return None
    return parts if Path(game_folder, *parts).is_file() else None


def relative_folder(game, game_folder):
    """Path parts of the working folder inside the game folder ([]: the game folder), or None."""
    parts = relative_parts(game, game.get('workingDir'), game_folder)
    return parts if parts is not None and Path(game_folder, *parts).is_dir() else None


def manifest_entry(identifier, game, files, view, prefix):
    """One entry: paths are looked up in `files` and written as paths under `view`."""
    executable = relative_executable(game, files)
    working = relative_folder(game, files)
    arguments = game.get('arguments')
    return {
        'id': identifier, 'title': game.get('title'), 'launcher': game.get('launcher'),
        'executable': str(view.joinpath(*executable)) if executable else None,
        'arguments': arguments if isinstance(arguments, str) else None,
        'workingFolder': str(view.joinpath(*working)) if working is not None else None,
        'gameFolder': str(view), 'winePrefix': str(prefix),
        'check': [a.get('name') for a in game.get('antiCheat') or [] if a.get('linux') == 'check'],
        'needsExecutable': executable is None}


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
            if game.get('linuxTarget') not in TARGETS:
                continue
            identifier = overlay.game_id(game)
            state = by_id.get(identifier)
            root = Path(home.path) / overlay.GAMES / identifier
            # Read the saved state: prepare() leaves out a game whose Windows folder is gone.
            try:
                saved = overlay.read_json(home, f'{overlay.GAMES}/{identifier}/state.json')
            except (OSError, overlay.Refusal):
                saved = None
            if overlay.native_ready(home, f'{overlay.GAMES}/{identifier}', saved):
                # Native copy made: the launcher uses it and the overlay is no longer mounted.
                native = root / 'native'
                result['entries'].append(manifest_entry(identifier, game, native, native, root / 'prefix'))
                continue
            lower, reason = overlay.game_lower(host, game)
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
            result['entries'].append(manifest_entry(identifier, game, lower, merged, root / 'prefix'))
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
