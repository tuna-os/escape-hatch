#!/usr/bin/env python3
"""Heroic sideload entries (stage 4, first part, of issue #79).

    wootc_games_adopt.py <linux-user> [<game-id>]

With a game id, only that game is prepared; the games that were adopted before
stay in the manifest, and a game that was never adopted is not named there. An
id that cannot be adopted is refused before anything is written. Without an id,
every game below is prepared.

An Epic or Amazon game is prepared only by its id. It is listed under "epic" or
"amazon", with the "appName" that `legendary import` or `nile import` takes, and
never among the sideload entries. Its id stays in "epicRequested" or
"amazonRequested", so that a run that had to skip the game does not forget that
the person asked for it.

Reads ~/.config/wootc/bridge-games.json. For each game whose target is
`heroic-sideload` (itch.io and standalone games) or `heroic-gog` (GOG games are
DRM-free, so they need no sign-in here; the window also shows optional steps
for Heroic's Import Game) and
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
   "epic": [{...an entry..., "appName": "<the launcherId of the inventory>"}],
   "epicRequested": ["<id of each Epic game that the person asked for>"],
   "amazon": [{...as in "epic"...}],
   "amazonRequested": ["<id of each Amazon game that the person asked for>"],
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


# Linux target of a game that needs a store sign-in -> its key in the manifest.
STORES = {'heroic-epic': 'epic', 'heroic-amazon': 'amazon'}


def store_of(game):
    """'epic' or 'amazon' for a game that a store imports, else None."""
    return STORES.get(game.get('linuxTarget'))


def can_add(game):
    """True when the game can be adopted by its id: it can move, and it is a
    sideload, GOG, Epic or Amazon game."""
    return (game.get('linuxTarget') in TARGETS or store_of(game) is not None) and bool(overlay.adoptable(game))


def requested_ids(home, store):
    """Ids of the games of this store that the person asked for in an earlier run."""
    requested = (overlay.read_json(home, MANIFEST) or {}).get(store + 'Requested')
    return {i for i in (requested if isinstance(requested, list) else []) if isinstance(i, str)}


def check_request(home, host, only):
    """Refuse an id that is not a game of the inventory that can be adopted."""
    if not overlay.IDENTIFIER.fullmatch(only):
        raise ValueError('not a game id: ' + only)
    games = (overlay.read_json(home, overlay.RECORD) or {}).get('games') or []
    game = next((g for g in games if overlay.game_id(g) == only), None)
    if game is None:
        raise ValueError('the game is not in the list of Windows games: ' + only)
    if not overlay.adoptable(game):
        raise ValueError(overlay.game_lower(host, game)[1])
    if not can_add(game):
        raise ValueError('this game needs its store or launcher; it cannot be prepared here yet')


def changed(user, identifier):
    return f'the game changed on Windows: set the old Linux layer aside with {overlay.reset_commands(user, identifier)}'


def has_state(home, identifier):
    try:
        return overlay.read_state(home, identifier) is not None
    except overlay.Refusal:
        return True  # it is there, but it cannot be used


def windows_changed(lower, saved):
    try:
        return overlay.fingerprint(lower) != saved.get('version')
    except OSError:
        return False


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


def adopt(home_path, host, user, account=None, mounter=overlay.system_mount, mounted=overlay.is_mounted,
          only=None, locked=False):
    """Write the manifest for the games of one user. Refused while another command
    holds the lock of the user's games; `locked`: the caller holds it."""
    host = Path(host)
    home = safety.Home(overlay.account_for(home_path, account))
    try:
        if only is not None:
            check_request(home, host, only)  # before the lock: a refused id writes nothing
        with overlay.games_lock(home, locked):
            return _adopt(home_path, host, user, account, mounter, mounted, only)
    finally:
        home.close()


def _adopt(home_path, host, user, account, mounter, mounted, only):
    prepared = overlay.prepare(home_path, host, user, account, only, locked=True)
    by_id = {entry['id']: entry for entry in prepared['games']}
    overlay.mount(home_path, host, account, mounter=mounter, mounted=mounted, locked=True)
    home = safety.Home(overlay.account_for(home_path, account))
    try:
        record = overlay.read_json(home, overlay.RECORD) or {}
        result = {'version': 1, 'entries': [], 'skipped': []}
        requested_before = set()
        for store in STORES.values():
            before = requested_ids(home, store)
            requested_before |= before
            asked = set(before)
            # A request counts only when it left a layer behind.
            if only is not None and has_state(home, only) and any(
                    store_of(g) == store and overlay.game_id(g) == only for g in record.get('games') or []):
                asked.add(only)
            result[store], result[store + 'Requested'] = [], sorted(asked)

        def add(identifier, game, files, view, prefix):
            entry = manifest_entry(identifier, game, files, view, prefix)
            store = store_of(game)
            if store:
                result[store].append({**entry, 'appName': game.get('launcherId')})
            else:
                result['entries'].append(entry)
        for game in record.get('games') or []:
            title = game.get('title')
            if game.get('linuxTarget') not in TARGETS and not store_of(game):
                continue
            identifier = overlay.game_id(game)
            if store_of(game) and identifier != only and identifier not in requested_before:
                continue
            state = by_id.get(identifier)
            root = Path(home.path) / overlay.GAMES / identifier
            # Read the saved state: prepare() leaves out a game whose Windows folder is gone.
            try:
                saved = overlay.read_json(home, f'{overlay.GAMES}/{identifier}/state.json')
            except (OSError, overlay.Refusal):
                saved = None
            if only is not None and identifier != only:
                try:
                    state = overlay.read_state(home, identifier)
                except overlay.Refusal as error:
                    result['skipped'].append({'id': identifier, 'title': title, 'reason': str(error)})
                    continue
                if state is None:  # never adopted, and not asked for
                    continue
            if overlay.native_ready(home, f'{overlay.GAMES}/{identifier}', saved):
                # Native copy made: the launcher uses it and the overlay is no longer mounted.
                native = root / 'native'
                add(identifier, game, native, native, root / 'prefix')
                continue
            lower, reason = overlay.game_lower(host, game)
            if lower is None:
                result['skipped'].append({'id': identifier, 'title': title, 'reason': reason})
                continue
            if state is not None and state.get('status') == 'fresh':
                result['skipped'].append({'id': identifier, 'title': title, 'reason':
                                          'its old Linux layer was set aside: prepare the game again'})
                continue
            if state is None or state.get('status') != 'ready':
                result['skipped'].append({'id': identifier, 'title': title, 'reason': changed(user, identifier)})
                continue
            merged = root / 'merged'
            try:
                with home.directory(f'{overlay.GAMES}/{identifier}', create=False) as base, \
                        home.directory(f'{overlay.GAMES}/{identifier}/merged', create=False) as view:
                    up = mounted(base, view)
            except (OSError, overlay.Refusal):
                up = False
            if not up and only is not None and windows_changed(lower, state):
                # prepare() looked only at the requested game.
                result['skipped'].append({'id': identifier, 'title': title, 'reason': changed(user, identifier)})
                continue
            if not up:
                result['skipped'].append({'id': identifier, 'title': title, 'reason': 'the Linux layer for this game '
                                          'could not be mounted (needs root and overlayfs on /run/wootc/host)'})
                continue
            add(identifier, game, lower, merged, root / 'prefix')
        reason = None
        requested = [s for s in result['skipped'] if s.pop('id') == only]
        listed = [entry for key in ('entries', *STORES.values()) for entry in result[key]]
        if only is not None and only not in {entry['id'] for entry in listed}:
            # The requested game is the only one that prepare() looked at.
            why = [p.get('error') or p.get('reason') for p in prepared['failed'] + prepared['skipped']]
            why += [s['reason'] for s in requested]
            reason = why[0] if why else 'the game could not be prepared'
            if not has_state(home, only):  # still not adopted: do not name it
                result['skipped'] = [s for s in result['skipped'] if s not in requested]
        home.record(MANIFEST, result)
        if reason:
            raise ValueError(reason)
        return result
    finally:
        home.close()


def main(argv):
    if len(argv) not in (1, 2):
        print('usage: wootc-games-adopt <linux-user> [<game-id>]', file=sys.stderr)
        return 2
    account = pwd.getpwnam(argv[0])
    host = Path(os.environ.get('WOOTC_HOST', '/run/wootc/host'))
    overlay.emit(json.dumps(adopt(account.pw_dir, host, argv[0], account,
                                  only=argv[1] if len(argv) == 2 else None)), sys.stdout)
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main(sys.argv[1:]))
    except (OSError, ValueError, KeyError) as error:
        overlay.emit(json.dumps({'status': 'failed', 'failed': [{'error': str(error)}]}), sys.stdout)
        sys.exit(1)
