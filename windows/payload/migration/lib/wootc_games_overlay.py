#!/usr/bin/env python3
"""Per-game overlay and prefix (stage 3 of issue #79).

    wootc_games_overlay.py prepare <linux-user> [<game-id>]
    wootc_games_overlay.py mount|umount <linux-user>
    wootc_games_overlay.py fresh <linux-user> <game-id>
    wootc_games_overlay.py native|copy <linux-user>
    wootc_games_overlay.py mount-all|umount-all

`mount-all` and `umount-all` do `mount` and `umount` for every user. The unit
wootc-games-overlay.service runs them at boot and at shutdown. They adopt nothing:
only a game that `prepare` made ready before is mounted.

`native` (stage 5, first slice) copies the merged view of each ready game (lower
folder plus upper layer, upper wins) to games/<id>/native/, so that the game
survives the removal of Windows. It reads the lower layer and never writes it. It
needs root: only root can see which folders the overlay marked as replaced.

`copy` is the whole job of the "Copy to Linux" button of Your Games, as root:
`umount`, `native`, a new launcher manifest entry for each game with a copy, then
`mount` for the games that have none.

`prepare`, `mount`, `fresh`, `native`, `copy` and wootc-games-adopt share a
per-user lock: while one of them runs for a user, the others change nothing.

Reads ~/.config/wootc/bridge-games.json. For each adoptable game it makes
~/.local/share/wootc/games/<id>/ with upper/ and work/ for an overlayfs, and a
Wine/Proton prefix that holds a copy of the game's save folders. The lower layer
is the read-only game folder under /run/wootc/host. Nothing is written there:
Linux writes go to upper/. The game version (a fingerprint of the lower layer) is
recorded at adoption. When Windows changes it later, the old upper layer is not
mounted until `fresh` sets it aside. `fresh` keeps a state.json with status "fresh":
wootc-go-native and wootc-graduate take a missing state.json to mean "not adopted"
and would let Windows go. No network, no registry, no launcher files.
"""
import contextlib
import ctypes
import hashlib
import importlib.util
import json
import os
from pathlib import Path, PureWindowsPath
import pwd
import re
import shutil
import stat
import sys
import time
import types

_spec = importlib.util.spec_from_file_location(
    'wootc_import_safety', Path(__file__).resolve().parent / 'wootc_import_safety.py')
safety = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(safety)
Refusal = safety.Refusal

RECORD = '.config/wootc/bridge-games.json'
GAMES = '.local/share/wootc/games'
# wootc-mount-user-dirs mounts an unlocked BitLocker C: here, read-only. The
# inventory then records paths below it: the host view is another volume.
BITLOCKER_VIEW = '/run/wootc/bitlk-tmp'
IDENTIFIER = re.compile(r'[a-z0-9][a-z0-9-]*')
MS_NOSUID, MS_NODEV = 2, 4
UMOUNT_NOFOLLOW = 8
# Characters that would split or escape the mount option string.
BAD_OPTION = re.compile(r'[,:\\\n\x00]')
# Free space kept back when a game is copied to Linux: the game needs 110%.
NATIVE_MARGIN = 0.10
NATIVE_LOCK = '.games-native.lock'
FIRST_USER_UID = 1000  # below it are system accounts
# Bounds of the reasons in state.json for save folders that were not copied.
SKIP_LIMIT, SKIP_TEXT = 10, 200
BUSY = 'another task is working on your games; try again when it has ended'
# Why native() could not copy a game -> what copy() says. The button exists so that
# no terminal is needed: none of these names a command.
PLAIN = {
    'in-use': 'the game is in use. Close the game and its launcher, then press Copy to Linux again',
    'not-root': 'Linux could not check which folders of this game were replaced, so it was not copied',
    'changed': 'Windows changed this game after it was prepared. It was not copied, and Your Games '
               'cannot reset it yet',
    'set-aside': 'this game was reset. Prepare it again, then press Copy to Linux again',
    'bad-state': 'the Linux record of this game is damaged. It was not copied, and Your Games '
                 'cannot repair it yet',
}


class BadState(Refusal):
    """A state.json that no command can use."""


class InUse(Refusal):
    """A game that was mounted while it was copied."""


@contextlib.contextmanager
def games_lock(home, held=False):
    """The lock of the commands that change the games of one user. `held`: the
    caller has it already."""
    with contextlib.ExitStack() as stack:
        if not held:
            try:
                stack.enter_context(home.lock(NATIVE_LOCK))
            except BlockingIOError:
                raise Refusal(BUSY) from None
        yield


def fingerprint(lower):
    """sha256 of the relative path, size and mtime of the files of the lower layer."""
    digest = hashlib.sha256()
    stack = [Path(lower)]
    while stack:
        folder = stack.pop()
        with os.scandir(folder) as scan:
            items = sorted(scan, key=lambda e: e.name)
        for entry in items:
            info = entry.stat(follow_symlinks=False)
            relative = str(Path(entry.path).relative_to(lower))
            digest.update(f'{relative}\0{info.st_size}\0{info.st_mtime_ns}\0'.encode('utf-8', 'surrogateescape'))
            if entry.is_dir(follow_symlinks=False):
                stack.append(Path(entry.path))
    return digest.hexdigest()


def game_id(game):
    key = '\0'.join(str(game.get(k) or '') for k in ('launcher', 'launcherId', 'title', 'path'))
    slug = re.sub(r'[^a-z0-9]+', '-', str(game.get('title') or 'game').casefold()).strip('-')[:32] or 'game'
    return f'{slug}-{hashlib.sha256(key.encode()).hexdigest()[:10]}'


def inside(host, path):
    """True when path is on the Windows drive: the host view or the unlocked BitLocker C:."""
    roots = [host] + ([BITLOCKER_VIEW] if os.path.ismount(BITLOCKER_VIEW) else [])
    return any(Path(os.path.realpath(path)).is_relative_to(os.path.realpath(root)) for root in roots)


def adoptable(game):
    return (game.get('state') == 'found' and game.get('path')
            and not any(a.get('linux') == 'blocked' for a in game.get('antiCheat') or []))


def account_for(home, account):
    """The target user. Tests pass none: then the owner of the home stands in."""
    if account is not None:
        return account
    info = os.stat(home)
    return types.SimpleNamespace(pw_name=Path(home).name, pw_uid=info.st_uid, pw_gid=info.st_gid,
                                 pw_dir=str(home))


def emit(text, stream):
    """Print a line, also when nothing reads it: the window that ran this command
    may be closed, and the work must still be done."""
    with contextlib.suppress(OSError):
        print(text, file=stream, flush=True)


def say(message):
    """Tell the person or the journal. stdout is JSON only."""
    emit(f'[wootc-games-overlay] {message}', sys.stderr)


def unmount_first(user):
    return f'unmount the game first: sudo wootc-games-overlay umount {user}'


def prepare_command(user, identifier):
    """The command that prepares this game only: without the id, `prepare` adopts
    every game, and each of those then blocks the removal of Windows."""
    return f'wootc-games-overlay prepare {user} {identifier}'


def reset_commands(user, identifier):
    return f'wootc-games-overlay fresh {user} {identifier}, then {prepare_command(user, identifier)}'


def read_json(home, relative):
    """Read a user-side JSON object through the no-symlink, owner-checked path.

    None when the file is missing, or holds anything but a JSON object."""
    raw = home.read(relative)
    try:
        value = json.loads(raw) if raw is not None else None
    except (ValueError, RecursionError):
        return None
    return value if isinstance(value, dict) else None


def read_state(home, identifier):
    """The state.json of a game, or None when it has none: the game is not adopted.

    A state.json that cannot be used raises Refusal. It must never read as "not
    adopted": the game may have an old upper layer and still need Windows."""
    relative = f'{GAMES}/{identifier}/state.json'
    try:
        state = read_json(home, relative)
        if state is not None or home.read(relative) is None:
            return state
        problem = 'not a JSON object'
    except (OSError, Refusal) as error:
        problem = str(error)
    raise BadState(f'state.json cannot be used ({problem}); if Windows still has this game and it can run on '
                   f'Linux, run {reset_commands(home.user, identifier)}; if not, delete its folder to give it up')


def native_ready(home, root, state):
    """True when state records a native copy and native/ is really there.

    The user can delete native/ to free space, so nativeAt alone proves nothing.
    A link in its place is refused: it could point at the Windows drive.
    wootc-go-native and removewin_games.go accept the same nativeAt: a time."""
    copied = state.get('nativeAt') if isinstance(state, dict) else None
    if type(copied) is not int or copied <= 0:
        return False
    try:
        with home.directory(f'{root}/native', create=False):
            return True
    except (OSError, Refusal):
        return False


def game_lower(host, game):
    """The validated lower layer of an inventory game, or (None, reason)."""
    if not adoptable(game):
        reason = str(game.get('state'))
        if reason == 'found' and game.get('path'):
            reason = 'its anti-cheat does not run on Linux'
        return None, 'not adoptable: ' + reason
    lower = Path(game['path'])
    if not inside(host, lower) or not lower.is_dir() or lower.is_symlink():
        return None, 'not a folder on the Windows drive'
    if BAD_OPTION.search(str(lower)):
        return None, 'path cannot be used in a mount option'
    return lower, None


def copy_saves(game, saves, home, prefix_user, host, skipped=None, incomplete=None):
    """Copy matching save folders into the prefix. Never overwrites a Linux save.

    Returns the folders in the prefix. A matching folder that is not copied adds
    its reason to the list `skipped`. A folder that was copied only in part is also
    kept in `incomplete` (folder -> reason): pass the same dict again, and the
    folder is not reported as copied while it is there.
    prefix_user is relative to the home; every write goes through the home's
    no-symlink directory fds and creates user-owned files."""
    names = {str(game.get('title') or '').casefold(), Path(game['path']).name.casefold()}
    copied = []
    skipped = [] if skipped is None else skipped
    incomplete = {} if incomplete is None else incomplete

    def skip(save, reason):
        if len(skipped) < SKIP_LIMIT:
            skipped.append({'path': str(save.get('windowsPath') or save.get('path'))[:SKIP_TEXT],
                            'reason': reason[:SKIP_TEXT]})
    for save in saves:
        source = Path(save.get('path') or '')
        parts = PureWindowsPath(save.get('windowsPath') or '').parts
        if source.name.casefold() not in names:
            continue
        if len(parts) < 4 or parts[1].casefold() != 'users':
            skip(save, 'not below a Users folder of Windows')
            continue
        if not inside(host, source) or not source.is_dir() or source.is_symlink():
            skip(save, 'not a folder on the Windows drive')
            continue
        destination = str(Path(prefix_user).joinpath(*parts[3:]))
        try:
            with home.directory(destination, create=False):
                if destination in incomplete:
                    skip(save, str(incomplete[destination]))
                else:
                    copied.append(destination)
                continue
        except FileNotFoundError:
            incomplete.pop(destination, None)  # deleted since: copy it again
        except Refusal as error:
            skip(save, f'destination refused: {error}')
            continue
        created, unlisted_folders = False, []
        try:
            with home.directory(destination):
                created = True
            # os.walk drops a folder it cannot list: collect it and copy the rest.
            for folder, directories, files in os.walk(source, onerror=unlisted_folders.append):
                relative = Path(folder).relative_to(source)
                directories[:] = sorted(d for d in directories if not (Path(folder) / d).is_symlink())
                for name in sorted(directories):
                    with home.directory(str(Path(destination) / relative / name)):
                        pass
                for name in sorted(files):
                    path = Path(folder) / name
                    if not path.is_symlink():
                        home.publish(str(Path(destination) / relative / name), source=path)
            if unlisted_folders:
                raise unlisted_folders[0]
        except (Refusal, OSError) as error:
            reason = f'copy failed: {type(error).__name__}: {error}'[:SKIP_TEXT]
            skip(save, reason)
            if created:
                incomplete[destination] = reason
            continue
        copied.append(destination)
    return copied


def prepare(home_path, host, user, account=None, only=None, locked=False):
    """Make the layers and the prefix of each game that can move, or of the game with the id `only`."""
    host = Path(host)
    home = safety.Home(account_for(home_path, account))
    stack = contextlib.ExitStack()
    stack.callback(home.close)
    try:
        stack.enter_context(games_lock(home, locked))
        record = read_json(home, RECORD) or {}
        result = {'games': [], 'skipped': [], 'failed': []}
        with home.directory(GAMES):  # unusable for one game is unusable for all: stop here
            pass
        for game in record.get('games') or []:
            title = game.get('title')
            identifier = game_id(game)
            if only is not None and identifier != only:
                continue
            root = f'{GAMES}/{identifier}'
            try:
                lower, reason = game_lower(host, game)
                if lower is None:
                    result['skipped'].append({'title': title, 'reason': reason})
                    continue
                state = read_state(home, identifier) or {}
                for name in ('upper', 'work', 'merged'):
                    with home.directory(f'{root}/{name}'):
                        pass
                version = fingerprint(lower)
                status = 'ready'
                if state.get('version') and state['version'] != version:
                    status = 'stale'
                entry = {'id': identifier, 'title': title, 'lower': str(lower),
                         'version': state.get('version') or version, 'currentVersion': version, 'status': status}
                # Not bounded by SKIP_LIMIT: a folder left out here would count as copied.
                incomplete = state.get('savesIncomplete')  # the user can edit state.json
                incomplete = dict(incomplete) if isinstance(incomplete, dict) else {}
                if status == 'ready':
                    prefix_user = f'{root}/prefix/drive_c/users/{user}'
                    with home.directory(prefix_user):
                        pass
                    entry['savesSkipped'] = []
                    entry['saves'] = copy_saves(game, record.get('saveFolders') or [], home, prefix_user, host,
                                                entry['savesSkipped'], incomplete)
                elif 'savesSkipped' in state:
                    entry['savesSkipped'] = state['savesSkipped']
                if incomplete:
                    entry['savesIncomplete'] = incomplete
                entry['adoptedAt'] = state.get('adoptedAt') or int(time.time())
                if native_ready(home, root, state):
                    for key in ('nativeAt', 'nativePath'):
                        if state.get(key):
                            entry[key] = state[key]
                home.record(f'{root}/state.json', entry)
                result['games'].append(entry)
            except (OSError, Refusal) as error:
                result['failed'].append({'id': identifier, 'title': title, 'error': str(error)})
        return result
    finally:
        stack.close()


def libc():
    return ctypes.CDLL(None, use_errno=True)


def system_mount(options, target):
    if libc().mount(b'overlay', target.encode(), b'overlay', MS_NOSUID | MS_NODEV, options.encode()) != 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error), target)


def system_umount(target):
    if libc().umount2(target.encode(), UMOUNT_NOFOLLOW) != 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error), target)


def is_mounted(parent_fd, child_fd):
    return os.fstat(parent_fd).st_dev != os.fstat(child_fd).st_dev


def fd_path(fd):
    return f'/proc/self/fd/{fd}'


def mount(home_path, host, account=None, mounter=system_mount, mounted=is_mounted, locked=False):
    """Mount the overlays. Runs as root, so every user-side directory is opened
    through the no-symlink, owner-checked fd chain and handed to the kernel as
    /proc/self/fd/N. The lower layer is re-derived from the inventory, never
    taken from state.json.

    The launcher entries of an adopted game lead to merged/. When it stays empty,
    say() tells why. A game that was never adopted, or has a native copy, is skipped
    without a message. Nothing is mounted while another command holds the lock
    of the user's games."""
    host = Path(host)
    account = account_for(home_path, account)
    home = safety.Home(account)
    mounts = []
    seen = set()
    held = contextlib.ExitStack()
    held.callback(home.close)
    try:
        try:
            # No games folder: nothing to protect, and no lock file for this user.
            held.enter_context(games_lock(home, locked or not os.path.isdir(home.path / GAMES)))
        except Refusal as error:
            say(f'the games were not mounted: {error}')
            return mounts
        for game in (read_json(home, RECORD) or {}).get('games') or []:
            identifier = game_id(game)
            seen.add(identifier)
            root = f'{GAMES}/{identifier}'
            try:
                state = read_state(home, identifier)
                if state is None or native_ready(home, root, state):
                    continue  # not adopted, or the native copy is used
                lower, reason = game_lower(host, game)
                if lower is None:
                    say(f'{identifier} was not mounted: {reason}')
                    continue
                if state.get('status') not in ('ready', 'stale'):  # set aside with fresh
                    say(f'{identifier} was not mounted: it is not prepared. '
                        f'Run {prepare_command(account.pw_name, identifier)}')
                    continue
                if state['status'] == 'stale' or fingerprint(lower) != state.get('version'):
                    say(f'{identifier} was not mounted: Windows changed the game. '
                        f'Run {reset_commands(account.pw_name, identifier)}')
                    continue
                with contextlib.ExitStack() as stack:
                    base = stack.enter_context(home.directory(root, create=False))
                    fds = {n: stack.enter_context(home.directory(f'{root}/{n}', create=False))
                           for n in ('merged', 'upper', 'work')}
                    lower_fd = os.open(lower, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
                    stack.callback(os.close, lower_fd)
                    if mounted(base, fds['merged']):
                        continue
                    options = (f'lowerdir={fd_path(lower_fd)},upperdir={fd_path(fds["upper"])},'
                               f'workdir={fd_path(fds["work"])},redirect_dir=off,metacopy=off')
                    mounter(options, fd_path(fds['merged']))
                    mounts.append(identifier)
            except (OSError, Refusal) as error:
                say(f'{identifier} was not mounted: {error}')
        for identifier, _, problem in unlisted(home, seen):
            say(f'{identifier} was not mounted: '
                f'{problem or f"it is not in the list of Windows games, {home.path / RECORD}"}')
        return mounts
    finally:
        held.close()


def umount(home_path, account=None, unmounter=system_umount, mounted=is_mounted):
    home = safety.Home(account_for(home_path, account))
    done = []
    try:
        try:
            with home.directory(GAMES, create=False) as games:
                names = sorted(os.listdir(games))
        except FileNotFoundError:
            return done
        except (OSError, Refusal) as error:
            say(f'the games in {home.path / GAMES} were not unmounted: {error}')
            return done
        for name in names:
            if not IDENTIFIER.fullmatch(name):
                continue
            try:
                with home.directory(f'{GAMES}/{name}', create=False) as base:
                    with home.directory(f'{GAMES}/{name}/merged', create=False) as merged:
                        up = mounted(base, merged)
                    if up:  # only now: an open fd on the mount keeps it busy
                        unmounter(f'{fd_path(base)}/merged')
                        done.append(name)
            except (FileNotFoundError, NotADirectoryError):
                continue  # not the folder of a game: nothing is mounted there
            except (OSError, Refusal) as error:
                say(f'{home.path / GAMES / name}/merged was not unmounted: {error}')
        return done
    finally:
        home.close()


def user_accounts():
    """The accounts with a home below WOOTC_HOME_ROOT, as in wootc-mount-user-dirs."""
    for home in sorted(Path(os.environ.get('WOOTC_HOME_ROOT') or '/home').glob('*/')):
        try:
            account = pwd.getpwnam(home.name)
        except KeyError:
            continue
        if account.pw_uid >= FIRST_USER_UID:
            yield account


def for_all(key, action):
    """Call action(account) for each user: {key: {user: ids}, 'failed': [users]}."""
    result = {key: {}, 'failed': []}
    for account in user_accounts():
        try:
            result[key][account.pw_name] = action(account)
        except Exception as error:  # any: a user can write anything in the inventory
            say(f'the games of {account.pw_name} could not be processed: {type(error).__name__}: {error}')
            result['failed'].append(account.pw_name)
    return result


def mount_all(host, mounter=system_mount, mounted=is_mounted):
    return for_all('mounted', lambda account: mount(account.pw_dir, host, account, mounter, mounted))


def umount_all(unmounter=system_umount, mounted=is_mounted):
    return for_all('unmounted', lambda account: umount(account.pw_dir, account, unmounter, mounted))


def fresh(home_path, host, identifier, account=None):
    """Set the old layers aside, so that prepare adopts the current version of the game.

    The game keeps a state.json (status "fresh", no version): its base files are
    still only on Windows. An unusable state.json is set aside like the layers."""
    if not IDENTIFIER.fullmatch(identifier):
        raise ValueError('unknown game: ' + identifier)
    account = account_for(home_path, account)
    home = safety.Home(account)
    root = f'{GAMES}/{identifier}'
    stack = contextlib.ExitStack()
    stack.callback(home.close)
    try:
        stack.enter_context(games_lock(home))
        try:
            entry = read_state(home, identifier)
            usable = True
        except Refusal:
            entry, usable = {}, False
        if entry is None:
            raise ValueError('unknown game: ' + identifier)
        stamp = time.strftime('%Y%m%dT%H%M%S')
        with home.directory(root, create=False) as base:
            with home.directory(f'{root}/merged', create=False) as merged:
                if is_mounted(base, merged):
                    raise ValueError(unmount_first(account.pw_name))
            for name in ('upper', 'work', 'native'):
                try:
                    os.stat(name, dir_fd=base, follow_symlinks=False)
                    os.rename(name, f'{name}.old-{stamp}', src_dir_fd=base, dst_dir_fd=base)
                except FileNotFoundError:
                    pass
                if name != 'native':
                    with home.directory(f'{root}/{name}'):
                        pass
            # Last, and in one step: a run that stops earlier keeps the old state,
            # and at no moment is there no state.json.
            state = {'id': identifier, 'title': entry.get('title') or identifier, 'status': 'fresh'}
            # The prefix stays, and so does what is known about its saves.
            state.update({key: entry[key] for key in ('savesSkipped', 'savesIncomplete') if key in entry})
            if usable:
                home.record(f'{root}/state.json', state)
            else:
                home.record(f'{root}/state.json.old-{stamp}', state)
                safety.exchange(base, f'state.json.old-{stamp}', 'state.json')
        return entry
    finally:
        stack.close()


def is_whiteout(info):
    return stat.S_ISCHR(info.st_mode) and info.st_rdev == 0


def can_read_trusted(fd):
    """True when this process can see trusted.* attributes.

    The overlay marks a replaced folder with trusted.overlay.opaque. Without
    CAP_SYS_ADMIN a read fails with ENODATA, the same as "not set", so only a
    write shows the difference."""
    probe = 'trusted.wootc.probe'
    try:
        os.setxattr(fd, probe, b'y')
        os.removexattr(fd, probe)
        return True
    except OSError:
        return False


def discard_partial(home, root):
    """Delete native.partial: it only ever holds an unfinished copy by native()."""
    try:
        with home.directory(root, create=False) as base:
            info = os.stat('native.partial', dir_fd=base, follow_symlinks=False)
            if stat.S_ISDIR(info.st_mode):
                shutil.rmtree(f'{fd_path(base)}/native.partial')
            else:
                os.unlink('native.partial', dir_fd=base)
    except FileNotFoundError:
        pass


def unlisted(home, seen):
    """(id, state, problem) of each adopted game without a native copy that is not in
    `seen`, the ids of bridge-games.json. problem: why its state.json cannot be used."""
    try:
        with home.directory(GAMES, create=False) as games:
            names = sorted(os.listdir(games))
    except FileNotFoundError:
        return
    for name in names:
        if name in seen or not IDENTIFIER.fullmatch(name):
            continue
        try:
            state = read_state(home, name)
        except (OSError, Refusal) as problem:
            yield name, {}, problem
            continue
        if state is not None and not native_ready(home, f'{GAMES}/{name}', state):
            yield name, state, None


def left_inventory(home, seen):
    """The games of unlisted() as failures of native()."""
    for name, state, error in unlisted(home, seen):
        root = f'{GAMES}/{name}'
        code = {'code': 'bad-state'} if isinstance(error, BadState) else {}
        if error is None:
            try:
                discard_partial(home, root)
                error = ('the game is no longer in the list of Windows games; install it again in Windows, '
                         f'or delete {home.path / root} to give it up')
            except (OSError, Refusal) as problem:
                error = str(problem)
        yield {'id': name, 'title': state.get('title') or name, 'error': str(error), **code}


def is_opaque(path):
    for name in ('trusted.overlay.opaque', 'user.overlay.opaque'):
        try:
            if os.getxattr(path, name, follow_symlinks=False) == b'y':
                return True
        except OSError:
            continue
    return False


def merged_entries(lower, upper):
    """Yield (relative, kind, source, executable) of the overlay's merged view:
    the upper layer wins, whiteouts hide lower files, opaque folders hide the
    lower folder. Symlinks and special files are reported as kind 'skip';
    native() refuses a game that has one."""
    def walk(relative, lowers, uppers):
        names = {}
        for layer, folder in ((0, lowers), (1, uppers)):
            if folder is None:
                continue
            with os.scandir(folder) as scan:
                for entry in scan:
                    names.setdefault(entry.name, [None, None])[layer] = Path(entry.path)
        for name in sorted(names):
            low, up = names[name]
            path = relative / name
            up_info = os.lstat(up) if up else None
            if up_info is not None and is_whiteout(up_info):
                continue
            top = up if up is not None else low
            info = up_info if up is not None else os.lstat(low)
            if stat.S_ISDIR(info.st_mode):
                yield path, 'dir', top, False
                up_dir = up if up is not None else None
                lower_dir = None
                if low is not None and not (up is not None and is_opaque(up)) \
                        and stat.S_ISDIR(os.lstat(low).st_mode):
                    lower_dir = low
                yield from walk(path, lower_dir, up_dir)
            elif stat.S_ISREG(info.st_mode):
                yield path, 'file', top, bool(info.st_mode & 0o111)
            else:
                yield path, 'skip', top, False
    yield from walk(Path('.'), Path(lower), Path(upper))


def native(home_path, host, account=None, free=None, locked=False):
    """Copy the merged view of every ready game to games/<id>/native/.

    A game whose native copy is there is skipped; a deleted copy is made again.
    A game that does not fit with NATIVE_MARGIN to spare is reported as no-space
    and not copied. An adopted game that cannot be copied is reported as failed.
    So is a game with a link or special file in either layer: no link is followed
    or made again, and an incomplete copy must never let Windows be removed. A
    failure that copy() words differently has a "code" (see PLAIN)."""
    host = Path(host)
    account = account_for(home_path, account)
    home = safety.Home(account)
    result = {'copied': [], 'skipped': [], 'no-space': [], 'failed': []}
    seen = set()
    stack = contextlib.ExitStack()
    stack.callback(home.close)
    try:
        stack.enter_context(games_lock(home, locked))
        games = (read_json(home, RECORD) or {}).get('games') or []
        seen = {game_id(game) for game in games}
        # First, for every game: an interrupted copy must not take the space of any copy.
        stuck = {}
        for identifier in [*seen, *(name for name, _, _ in unlisted(home, seen))]:
            try:
                discard_partial(home, f'{GAMES}/{identifier}')
            except (OSError, Refusal) as error:
                stuck[identifier] = error  # left_inventory() reports one that is not in the list
        for game in games:
            title = game.get('title')
            identifier = game_id(game)
            root = f'{GAMES}/{identifier}'
            if identifier in stuck:
                result['failed'].append({'id': identifier, 'title': title, 'error':
                                         f'cannot delete {home.path / root}/native.partial: {stuck[identifier]}'})
                continue
            try:
                state = read_state(home, identifier)
                if native_ready(home, root, state):
                    result['skipped'].append({'id': identifier, 'title': title, 'reason': 'already native',
                                              'nativePath': state.get('nativePath')})
                    continue
                lower, reason = game_lower(host, game)
                if lower is None:
                    if state is not None:  # without a state the game was never adopted
                        result['failed'].append({'id': identifier, 'title': title, 'error': reason})
                    continue
                if state is None or state.get('status') != 'ready':
                    unprepared = state is None or state.get('status') == 'fresh'
                    result['failed'].append({'id': identifier, 'title': title,
                                             'code': 'never-prepared' if state is None
                                             else 'set-aside' if unprepared else 'changed',
                                             'error': 'the game is not prepared; run '
                                             f'{prepare_command(account.pw_name, identifier)} first' if unprepared
                                             else 'Windows changed the game; run '
                                             + reset_commands(account.pw_name, identifier)})
                    continue
                if fingerprint(lower) != state.get('version'):
                    result['failed'].append({'id': identifier, 'title': title, 'code': 'changed',
                                             'error': 'Windows changed the game; run '
                                             + reset_commands(account.pw_name, identifier)})
                    continue
                with home.directory(f'{root}/upper', create=False):
                    pass
                with home.directory(root, create=False) as base, \
                        home.directory(f'{root}/merged', create=False) as merged:
                    if is_mounted(base, merged):
                        result['failed'].append({'id': identifier, 'title': title, 'code': 'in-use',
                                                 'error': unmount_first(account.pw_name)})
                        continue
                    if not can_read_trusted(base):
                        result['failed'].append({'id': identifier, 'title': title, 'code': 'not-root',
                                                 'error': 'run this command as root (sudo): only root can see '
                                                 'which game folders were replaced on Linux'})
                        continue
                entries = list(merged_entries(lower, home.path / root / 'upper'))
                not_copied = [str(relative) for relative, kind, _, _ in entries if kind == 'skip']
                if not_copied:
                    names = ', '.join(not_copied[:3]) + (', ...' if len(not_copied) > 3 else '')
                    result['failed'].append({'id': identifier, 'title': title, 'notCopied': not_copied,
                                             'error': 'the game folder has links or special files that cannot '
                                             f'be copied ({len(not_copied)}): {names}'})
                    continue
                need = sum(os.lstat(src).st_size for _, kind, src, _ in entries if kind == 'file')
                available = shutil.disk_usage(home.path).free if free is None else free
                if need * (1 + NATIVE_MARGIN) > available:
                    result['no-space'].append({'id': identifier, 'title': title, 'bytesNeeded': need,
                                               'bytesFree': available})
                    continue
                stamp = time.strftime('%Y%m%dT%H%M%S')
                with home.directory(root, create=False) as base:
                    try:  # an old native/ is set aside, never merged
                        os.stat('native', dir_fd=base, follow_symlinks=False)
                        os.rename('native', f'native.old-{stamp}', src_dir_fd=base, dst_dir_fd=base)
                    except FileNotFoundError:
                        pass
                destination = f'{root}/native.partial'
                try:
                    with home.directory(destination):
                        pass
                    for relative, kind, source, executable in entries:
                        target = str(Path(destination) / relative)
                        if kind == 'dir':
                            with home.directory(target):
                                pass
                        elif kind == 'file':
                            if home.publish(target, source=source, mode=0o755 if executable else 0o644) == 'preserved':
                                raise Refusal('native copy already holds a different file: ' + str(relative))
                    with home.directory(root, create=False) as base, \
                            home.directory(f'{root}/merged', create=False) as merged:
                        if is_mounted(base, merged):  # the copy takes long; the game may have run since
                            raise InUse('the game was mounted during the copy; ' + unmount_first(account.pw_name))
                        os.rename('native.partial', 'native', src_dir_fd=base, dst_dir_fd=base)
                except BaseException:
                    with contextlib.suppress(OSError, Refusal):  # the next run tries again and reports it
                        discard_partial(home, root)
                    raise
                state['nativeAt'] = int(time.time())
                state['nativePath'] = str(home.path / root / 'native')
                home.record(f'{root}/state.json', state)
                result['copied'].append({'id': identifier, 'title': title, 'bytes': need,
                                         'nativePath': state['nativePath']})
            except (OSError, Refusal) as error:
                code = 'bad-state' if isinstance(error, BadState) else 'in-use' if isinstance(error, InUse) else None
                result['failed'].append({'id': identifier, 'title': title, 'error': str(error),
                                         **({'code': code} if code else {})})
        result['failed'].extend(left_inventory(home, seen))
        return result
    finally:
        stack.close()


def refresh_manifest(home_path, host, user, identifiers, account, mounter, mounted):
    """Adopt each of these games again, one by one, so that its launcher manifest
    entry leads to native/. A game that wootc-games-adopt cannot add has no entry.
    Returns the games whose entry could not be refreshed."""
    if not identifiers:
        return []
    # Loaded here: wootc_games_adopt loads this file.
    spec = importlib.util.spec_from_file_location(
        'wootc_games_adopt', Path(__file__).resolve().parent / 'wootc_games_adopt.py')
    adopter = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(adopter)
    home = safety.Home(account_for(home_path, account))
    try:
        record = read_json(home, RECORD) or {}
    finally:
        home.close()
    games = {game_id(game): game for game in record.get('games') or []}
    failed = []
    for identifier in identifiers:
        game = games.get(identifier)
        if game is None or not adopter.can_add(game):
            continue
        try:
            adopter.adopt(home_path, host, user, account, mounter=mounter, mounted=mounted, only=identifier,
                          locked=True)
        except Exception as error:  # noqa: BLE001 - the copy is made, and the person must still hear of it
            failed.append({'id': identifier, 'title': game.get('title'), 'error': str(error)})
    return failed


def copy(home_path, host, user, account=None, free=None, mounter=system_mount, unmounter=system_umount,
         mounted=is_mounted):
    """Copy every adopted game of one user to Linux: the result of native(), and
    "manifest-failed". A game in use stays mounted, so native() reports it as failed.
    The games without a copy are mounted again, also after a failure.

    The entry of a game that was "already native" is refreshed too: an earlier run
    may have stopped or failed before it did that. A game that was never prepared
    is skipped, not failed. When the lock is busy, nothing is touched."""
    home = safety.Home(account_for(home_path, account))
    stack = contextlib.ExitStack()
    stack.callback(home.close)
    try:
        stack.enter_context(games_lock(home))  # from before the umount until after the mount
        try:
            umount(home_path, account, unmounter, mounted)
            result = native(home_path, host, account, free, locked=True)
            result['manifest-failed'] = refresh_manifest(
                home_path, host, user, [game['id'] for game in result['copied'] + result['skipped']],
                account, mounter, mounted)
            failed, result['failed'] = result['failed'], []
            for game in failed:
                code = game.pop('code', None)
                if code == 'never-prepared':
                    result['skipped'].append({'id': game['id'], 'title': game['title'],
                                              'reason': 'not prepared in Linux'})
                else:
                    result['failed'].append({**game, 'error': PLAIN.get(code, game['error'])})
            return result
        finally:
            try:
                mount(home_path, host, account, mounter, mounted, locked=True)
            except Exception as error:  # noqa: BLE001 - it must not hide the result of the copy
                say(f'the games were not mounted again: {error}')
    finally:
        stack.close()


def main(argv):
    host = Path(os.environ.get('WOOTC_HOST', '/run/wootc/host'))
    if argv in (['mount-all'], ['umount-all']):
        out = mount_all(host) if argv == ['mount-all'] else umount_all()
        emit(json.dumps(out), sys.stdout)
        return 1 if out['failed'] else 0
    if len(argv) < 2 or argv[0] not in ('prepare', 'mount', 'umount', 'fresh', 'native', 'copy') or \
            len(argv) > 3 or \
            (argv[0] != 'prepare' and (argv[0] == 'fresh') != (len(argv) == 3)):
        print('usage: wootc-games-overlay mount|umount|native|copy <linux-user> | prepare <linux-user> [<game-id>]'
              ' | fresh <linux-user> <game-id> | mount-all | umount-all\n'
              '       mount, umount, native, copy, mount-all and umount-all need root',
              file=sys.stderr)
        return 2
    account = pwd.getpwnam(argv[1])
    home = account.pw_dir
    if argv[0] == 'prepare':
        only = argv[2] if len(argv) == 3 else None
        out = prepare(home, host, argv[1], account, only)
        if only is not None and not (out['games'] or out['skipped'] or out['failed']):
            out['failed'].append({'id': only, 'error': 'the game is not in the list of Windows games'})
    elif argv[0] == 'mount':
        out = {'mounted': mount(home, host, account)}
    elif argv[0] == 'native':
        out = native(home, host, account)
    elif argv[0] == 'copy':
        if os.geteuid() != 0:  # before umount, which a normal user cannot do
            emit(json.dumps({'status': 'failed', 'failed': [{'error': 'run this command as root (sudo)'}]}), sys.stdout)
            return 1
        out = copy(home, host, argv[1], account)
    elif argv[0] == 'umount':
        out = {'unmounted': umount(home, account)}
    else:
        fresh(home, host, argv[2], account)
        out = {'fresh': argv[2],
               'note': f'Run prepare {argv[1]} {argv[2]} to adopt the current version.'}
    emit(json.dumps(out), sys.stdout)
    # A caller must not read "some games have no copy" as success.
    return 1 if out.get('failed') or out.get('no-space') or out.get('manifest-failed') else 0


if __name__ == '__main__':
    try:
        sys.exit(main(sys.argv[1:]))
    except (OSError, ValueError, KeyError) as error:
        emit(json.dumps({'status': 'failed', 'failed': [{'error': str(error)}]}), sys.stdout)
        sys.exit(1)
