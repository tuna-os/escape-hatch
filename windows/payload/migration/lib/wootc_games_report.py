#!/usr/bin/env python3
"""Readable report of the game inventory (stage 2 of issue #79).

    wootc_games_report.py [--json] [--record PATH] [--free-bytes N]

Reads ~/.config/wootc/bridge-games.json (written by wootc-games-bridge) and
sorts each game into a group with a plain reason. It shows each game's size and
the free space on Linux. It reads one file and writes nothing: no install, no
copy, no network, and no write to the Windows drive or to the home.

In the JSON, `id` and `canAdd` belong to `wootc-games-adopt <user> <id>`: canAdd
is true for a game that the command accepts.
"""
import importlib.util
import json
import os
from pathlib import Path
import shutil
import sys

_spec = importlib.util.spec_from_file_location(
    'wootc_games_adopt', Path(__file__).resolve().parent / 'wootc_games_adopt.py')
adopt = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(adopt)

RECORD = '.config/wootc/bridge-games.json'

LAUNCHER_NAMES = {
    'epic': 'Epic Games Store', 'gog': 'GOG', 'amazon': 'Amazon Games',
    'ea': 'EA app', 'ubisoft': 'Ubisoft Connect', 'battlenet': 'Battle.net',
    'rockstar': 'Rockstar Games Launcher', 'riot': 'Riot Client', 'itch': 'itch.io',
    'xbox': 'Xbox app', 'standalone': 'Standalone',
}
# Order shown to the person: what can move comes first.
GROUPS = ('ready', 'sign-in', 'guided', 'check', 'confirm', 'blocked', 'not-movable', 'other')
GROUP_TITLES = {
    'ready': 'Can move now',
    'sign-in': 'Can move after you sign in',
    'guided': 'Can move with a guided setup',
    'check': 'Might not run: check first',
    'confirm': 'Found by a guess: confirm each game',
    'blocked': 'Cannot move',
    'not-movable': 'Cannot move: Xbox app and Microsoft Store',
    'other': 'Not on the Windows drive that was read',
}
# Launchers that Heroic imports with their own command; the others need a guided list.
IMPORTABLE = {'epic', 'gog', 'amazon'}
# Launchers with a guided list, and the name of their own locate function, if known.
# No path that uses the files on the Windows drive is proven for any of them.
GUIDED_LOCATE = {'ea': None, 'ubisoft': 'Locate installed game', 'battlenet': 'Locate the game',
                 'rockstar': None}
STATE_REASONS = {
    'other-drive': 'The game is on another drive. Only the Windows drive is read.',
    'missing': 'The launcher lists this game, but its folder is not on the drive.',
}
# Wording that the text output and the screens share.
EMPTY_NOTE = 'No games were found outside Steam.'
SAVES_NOTE = ('Windows and Linux keep separate saves. A game played on both has two save sets.'
              ' Cloud saves of a store keep them in sync where the store has them.')


def anti_cheat_text(game):
    names = ', '.join(sorted({a.get('name', '?') for a in game.get('antiCheat') or []}))
    return names


def classify(game):
    """Return (group, reason) for one inventory record."""
    state = game.get('state')
    launcher = game.get('launcher')
    marks = game.get('antiCheat') or []
    blocked = [a for a in marks if a.get('linux') == 'blocked']
    if state == 'not-movable':
        return 'not-movable', ('This game needs Gaming Services and a Windows licence. '
                               'Its files are not moved. Look for the same game on Steam or GOG.')
    if state in STATE_REASONS:
        return 'other', STATE_REASONS[state]
    if state == 'blocked' or blocked:
        why = anti_cheat_text({'antiCheat': blocked}) or 'this launcher'
        return 'blocked', 'Its protection (' + why + ') does not run on Linux.'
    if marks:
        return 'check', ('Uses ' + anti_cheat_text(game) + '. It runs on Linux only if the '
                         'developer turned Linux support on.')
    if game.get('evidence') == 'guess' or launcher == 'standalone':
        return 'confirm', 'Found from a shortcut or from engine files. Say if this is a game.'
    if game.get('needsSignIn') and launcher in IMPORTABLE:
        if launcher == 'gog':
            return 'sign-in', ('It can be added from its existing folder without a sign-in. '
                               'Sign in to GOG on Linux only for updates and cloud saves.')
        return 'sign-in', 'Sign in to ' + LAUNCHER_NAMES.get(launcher, launcher) + ' on Linux, then import it.'
    if game.get('needsSignIn'):
        return 'guided', ('The launcher must be set up in a Linux prefix, and sign-in is needed. '
                          'Use of the files on the Windows drive is not proven.')
    return 'ready', 'Needs no store sign-in. It can be added from its existing folder.'


def guided_steps(launcher, group):
    """The ordered steps for a game of a launcher without an import command, else []."""
    if launcher not in GUIDED_LOCATE or group not in ('guided', 'check'):
        return []
    name = LAUNCHER_NAMES[launcher]
    unproven = (f'Use of the files that are already on the Windows drive by {name} is not proven yet, '
                'and this app cannot prepare this game yet. If you do not want to download it '
                'again, you can wait.')
    locate = GUIDED_LOCATE[launcher]
    if locate:
        unproven += f' “{locate}” in {name} may be part of a later path, after it is proven.'
    return [
        f'Set up {name} in Lutris on Linux, in its own prefix, and sign in there.',
        unproven,
        f'Never point {name} at the Windows drive (/run/wootc/host, or /run/wootc/bitlk-tmp for '
        'BitLocker). That view is read-only and Windows must not change.',
    ]


def human_size(n):
    if not isinstance(n, int) or n <= 0:
        return 'size unknown'
    value = float(n)
    for unit in ('B', 'KB', 'MB', 'GB', 'TB'):
        if value < 1000 or unit == 'TB':
            return ('%d %s' % (value, unit)) if unit == 'B' else ('%.1f %s' % (value, unit))
        value /= 1000


def copy_size_text(size, known):
    return human_size(size) + ('' if known else ' or more (some sizes are unknown)')


def unreadable_note(count):
    return '%d place%s on the drive could not be read, so the list may be incomplete.' % (
        count, '' if count == 1 else 's')


def build_report(record, free_bytes=None):
    """Group the games of one inventory record. Pure: the same input gives the same output."""
    games = [g for g in (record.get('games') or []) if isinstance(g, dict)]
    groups = {name: [] for name in GROUPS}
    for item in games:
        group, reason = classify(item)
        groups[group].append({
            'id': adopt.overlay.game_id(item),
            'canAdd': adopt.can_add(item),
            'title': item.get('title') or '(unknown)',
            'launcher': item.get('launcher'),
            'launcherName': LAUNCHER_NAMES.get(item.get('launcher'), str(item.get('launcher'))),
            'sizeBytes': item.get('sizeBytes'),
            'sizeText': human_size(item.get('sizeBytes')),
            'windowsPath': item.get('windowsPath'),
            'reason': reason,
            'steps': guided_steps(item.get('launcher'), group),
        })
    for items in groups.values():
        items.sort(key=lambda g: (g['launcherName'], g['title'].casefold()))
    movable = [g for name in ('ready', 'sign-in', 'guided', 'check', 'confirm') for g in groups[name]]
    known = [g['sizeBytes'] for g in movable if isinstance(g['sizeBytes'], int)]
    copy_size, copy_known = sum(known), len(known) == len(movable)
    unreadable = len(record.get('unreadable') or [])
    # Ready-made wording for a screen. None means that there is nothing to say.
    free_text = copy_text = None
    if free_bytes is not None:
        free_text = human_size(free_bytes) if free_bytes > 0 else '0 B'
    if movable:
        copy_text = copy_size_text(copy_size, copy_known) if copy_size else human_size(None)
    return {
        'status': record.get('status'),
        'total': len(games),
        'groups': {name: items for name, items in groups.items() if items},
        'copySizeBytes': copy_size,
        'copySizeKnown': copy_known,
        'freeBytes': free_bytes,
        'saveFolders': len(record.get('saveFolders') or []),
        'unreadable': unreadable,
        'groupTitles': {name: GROUP_TITLES[name] for name, items in groups.items() if items},
        'freeText': free_text,
        'copySizeText': copy_text,
        'emptyNote': EMPTY_NOTE,
        'savesNote': SAVES_NOTE,
        'unreadableNote': unreadable_note(unreadable) if unreadable else None,
    }


def render(report):
    lines = []
    if report['total'] == 0:
        return EMPTY_NOTE + '\n'
    lines.append('%d game%s found outside Steam.' % (report['total'], '' if report['total'] == 1 else 's'))
    for name in GROUPS:
        items = report['groups'].get(name)
        if not items:
            continue
        lines += ['', '%s (%d)' % (GROUP_TITLES[name], len(items))]
        for g in items:
            lines.append('  %s [%s, %s]' % (g['title'], g['launcherName'], human_size(g['sizeBytes'])))
            lines.append('      ' + g['reason'])
            lines += [f'      {number}. {step}' for number, step in enumerate(g['steps'], 1)]
    lines += ['', 'Space']
    if report['freeBytes'] is not None:
        lines.append('  Free on Linux: ' + human_size(report['freeBytes']))
    lines.append('  A full copy of the games that can move needs %s. The default keeps only '
                 'the files that a game changes.' % copy_size_text(report['copySizeBytes'], report['copySizeKnown']))
    lines += ['', 'Saves', '  ' + SAVES_NOTE]
    if report['unreadable']:
        lines += ['', unreadable_note(report['unreadable'])]
    return '\n'.join(lines) + '\n'


def load(path):
    with open(path, encoding='utf-8') as handle:
        data = json.load(handle)
    if not isinstance(data, dict):
        raise ValueError('not a game inventory')
    return data


def main(argv):
    as_json = False
    record = Path(os.environ.get('HOME', '/')) / RECORD
    free = None
    args = list(argv)
    while args:
        arg = args.pop(0)
        if arg == '--json':
            as_json = True
        elif arg == '--record' and args:
            record = Path(args.pop(0))
        elif arg == '--free-bytes' and args:
            free = int(args.pop(0))
        else:
            print('usage: wootc-games-report [--json] [--record PATH] [--free-bytes N]', file=sys.stderr)
            return 2
    try:
        data = load(record)
    except (OSError, ValueError) as error:
        print('wootc-games-report: cannot read %s: %s' % (record, error), file=sys.stderr)
        return 1
    # The bridge first writes a placeholder (status partial, a note, no `launchers`) and
    # replaces it only when the scan finishes. A finished record always has `launchers`.
    if (data.get('status') == 'failed' or data.get('stage') != 'inventory'
            or not isinstance(data.get('launchers'), dict)):
        print('wootc-games-report: the game inventory did not finish', file=sys.stderr)
        return 1
    if free is None:
        try:
            free = shutil.disk_usage(record.parent).free
        except OSError:
            free = None
    report = build_report(data, free)
    sys.stdout.write(json.dumps(report, indent=2) + '\n' if as_json else render(report))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
