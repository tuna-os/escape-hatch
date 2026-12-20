#!/usr/bin/env python3
"""Per-game overlay and prefix (stage 3 of issue #79).

    wootc_games_overlay.py prepare|mount|umount <linux-user>
    wootc_games_overlay.py fresh <linux-user> <game-id>

Reads ~/.config/wootc/bridge-games.json. For each adoptable game it makes
~/.local/share/wootc/games/<id>/ with upper/ and work/ for an overlayfs, and a
Wine/Proton prefix that holds a copy of the game's save folders. The lower layer
is the read-only game folder under /run/wootc/host. Nothing is written there:
Linux writes go to upper/. The game version (a fingerprint of the lower layer) is
recorded at adoption. When Windows changes it later, the old upper layer is not
mounted until `fresh` sets it aside. No network, no registry, no launcher files.
"""
import hashlib
import json
import os
from pathlib import Path, PureWindowsPath
import pwd
import re
import shutil
import subprocess
import sys
import time

RECORD = '.config/wootc/bridge-games.json'
GAMES = '.local/share/wootc/games'
FINGERPRINT_FILES = 50000
# Characters that would split or escape the mount option string.
BAD_OPTION = re.compile(r'[,:\\\n\x00]')


def fingerprint(lower):
    """sha256 of the relative path, size and mtime of the files of the lower layer."""
    digest = hashlib.sha256()
    count = 0
    stack = [Path(lower)]
    while stack:
        folder = stack.pop()
        with os.scandir(folder) as scan:
            items = sorted(scan, key=lambda e: e.name)
        for entry in items:
            info = entry.stat(follow_symlinks=False)
            relative = str(Path(entry.path).relative_to(lower))
            digest.update(f'{relative}\0{info.st_size}\0{info.st_mtime_ns}\0'.encode('utf-8', 'surrogateescape'))
            count += 1
            if entry.is_dir(follow_symlinks=False):
                stack.append(Path(entry.path))
            if count >= FINGERPRINT_FILES:
                digest.update(b'truncated')
                return digest.hexdigest()
    return digest.hexdigest()


def game_id(game):
    key = '\0'.join(str(game.get(k) or '') for k in ('launcher', 'launcherId', 'title', 'path'))
    slug = re.sub(r'[^a-z0-9]+', '-', str(game.get('title') or 'game').casefold()).strip('-')[:32] or 'game'
    return f'{slug}-{hashlib.sha256(key.encode()).hexdigest()[:10]}'


def inside(host, path):
    try:
        Path(os.path.realpath(path)).relative_to(os.path.realpath(host))
    except ValueError:
        return False
    return True


def adoptable(game):
    return (game.get('state') == 'found' and game.get('path')
            and not any(a.get('linux') == 'blocked' for a in game.get('antiCheat') or []))


def copy_saves(game, saves, prefix_user, host):
    """Copy matching save folders into the prefix. Never overwrites a Linux save."""
    names = {str(game.get('title') or '').casefold(), Path(game['path']).name.casefold()}
    copied = []
    for save in saves:
        source = Path(save.get('path') or '')
        windows = PureWindowsPath(save.get('windowsPath') or '')
        parts = windows.parts
        if source.name.casefold() not in names or len(parts) < 4 or parts[1].casefold() != 'users':
            continue
        if not inside(host, source) or not source.is_dir() or source.is_symlink():
            continue
        destination = prefix_user.joinpath(*parts[3:])
        if destination.exists():
            copied.append(str(destination))
            continue
        destination.parent.mkdir(parents=True, exist_ok=True)

        def ignore(folder, listing):
            return [n for n in listing if (Path(folder) / n).is_symlink()]
        shutil.copytree(source, destination, ignore=ignore, copy_function=shutil.copyfile)
        copied.append(str(destination))
    return copied


def read_json(path):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return None


def write_json(path, value):
    temporary = Path(str(path) + '.tmp')
    temporary.write_text(json.dumps(value, indent=2))
    os.replace(temporary, path)


def prepare(home, host, user):
    home, host = Path(home), Path(host)
    record = read_json(home / RECORD) or {}
    result = {'games': [], 'skipped': []}
    for game in record.get('games') or []:
        title = game.get('title')
        if not adoptable(game):
            result['skipped'].append({'title': title, 'reason': 'not adoptable: ' + str(game.get('state'))})
            continue
        lower = Path(game['path'])
        if not inside(host, lower) or not lower.is_dir() or lower.is_symlink():
            result['skipped'].append({'title': title, 'reason': 'not a folder on the Windows drive'})
            continue
        if BAD_OPTION.search(str(lower)):
            result['skipped'].append({'title': title, 'reason': 'path cannot be used in a mount option'})
            continue
        identifier = game_id(game)
        root = home / GAMES / identifier
        for name in ('upper', 'work', 'merged'):
            (root / name).mkdir(parents=True, exist_ok=True)
        version = fingerprint(lower)
        state = read_json(root / 'state.json') or {}
        status = 'ready'
        if state.get('version') and state['version'] != version:
            status = 'stale'
        entry = {'id': identifier, 'title': title, 'lower': str(lower), 'version': state.get('version') or version,
                 'currentVersion': version, 'status': status}
        if status == 'ready':
            prefix_user = root / 'prefix/drive_c/users' / user
            prefix_user.mkdir(parents=True, exist_ok=True)
            entry['saves'] = copy_saves(game, record.get('saveFolders') or [], prefix_user, host)
        entry['adoptedAt'] = state.get('adoptedAt') or int(time.time())
        write_json(root / 'state.json', entry)
        result['games'].append(entry)
    return result


def adopted(home):
    base = Path(home) / GAMES
    if base.is_dir():
        for state in sorted(base.glob('*/state.json')):
            entry = read_json(state)
            if entry:
                yield state.parent, entry


def run(command):
    subprocess.run(command, check=True)


def mount(home, host, runner=run, mounted=os.path.ismount):
    mounts = []
    for root, entry in adopted(home):
        lower = Path(entry.get('lower') or '')
        if entry.get('status') != 'ready' or not inside(host, lower) or BAD_OPTION.search(str(lower)):
            continue
        if not lower.is_dir() or fingerprint(lower) != entry.get('version') or mounted(root / 'merged'):
            continue
        options = f'lowerdir={lower},upperdir={root / "upper"},workdir={root / "work"}'
        runner(['mount', '-t', 'overlay', 'overlay', '-o', options, str(root / 'merged')])
        mounts.append(entry['id'])
    return mounts


def umount(home, runner=run, mounted=os.path.ismount):
    done = []
    for root, entry in adopted(home):
        if mounted(root / 'merged'):
            runner(['umount', str(root / 'merged')])
            done.append(entry['id'])
    return done


def fresh(home, host, identifier):
    """Set the old upper layer aside and adopt the current version of the game."""
    root = Path(home) / GAMES / identifier
    entry = read_json(root / 'state.json')
    if not entry or '/' in identifier:
        raise ValueError('unknown game: ' + identifier)
    if os.path.ismount(root / 'merged'):
        raise ValueError('unmount the game first')
    stamp = time.strftime('%Y%m%dT%H%M%S')
    for name in ('upper', 'work'):
        if (root / name).exists():
            (root / name).rename(root / f'{name}.old-{stamp}')
        (root / name).mkdir()
    (root / 'state.json').unlink()
    return entry


def main(argv):
    if len(argv) < 2 or argv[0] not in ('prepare', 'mount', 'umount', 'fresh') or \
            (argv[0] == 'fresh') != (len(argv) == 3) or len(argv) > 3:
        print('usage: wootc-games-overlay prepare|mount|umount <linux-user> | fresh <linux-user> <game-id>',
              file=sys.stderr)
        return 2
    account = pwd.getpwnam(argv[1])
    home = Path(account.pw_dir).resolve()
    host = Path(os.environ.get('WOOTC_HOST', '/run/wootc/host'))
    if argv[0] == 'prepare':
        out = prepare(home, host, argv[1])
    elif argv[0] == 'mount':
        out = {'mounted': mount(home, host)}
    elif argv[0] == 'umount':
        out = {'unmounted': umount(home)}
    else:
        fresh(home, host, argv[2])
        out = {'fresh': argv[2], 'note': 'Run prepare to adopt the current version.'}
    print(json.dumps(out))
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main(sys.argv[1:]))
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as error:
        print(json.dumps({'status': 'failed', 'failed': [{'error': str(error)}]}))
        sys.exit(1)
