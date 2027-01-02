#!/usr/bin/env python3
"""Verdicts of the Phase 2 ESP power-loss lane (run-e2e.sh --esp-power-loss, #1134).

Reads the snapshots that lib/esp-power-loss.sh takes in the guest and says
whether the EFI system partition and the firmware boot order are what a person
needs after the power was cut while the deployer staged Phase 2.

  interrupted <snapshot>                    after the cut, Windows running
  restored <interrupted> <after try-again> <try-again output> <rc>
  repaired <after try-again> <after repair> <repair output> <rc>

The first line printed says what held or what did not. Exit 0 when the check
holds, 3 when the product is wrong, 4 when the evidence is not usable.
"""
import re
import sys

DEPLOYER_PAIR = ('efi/wootc/deployer-vmlinuz', 'efi/wootc/deployer-initramfs.img')
MENUS = ('efi/fedora/grub.cfg', 'efi/wootc/grub.cfg')
GUID = re.compile(r'\{[0-9a-fA-F-]{36}\}|\{[a-z]+\}')
# Refusals that a healthy ESP must not produce (free space, ownership).
FALSE_REFUSAL = re.compile(r'not enough (free )?space|no space left|belongs to another|not owned|ownership|refus', re.I)


class Unusable(Exception):
    pass


def parse(path):
    try:
        with open(path, encoding='utf-8', errors='replace') as f:
            lines = [l.rstrip('\r\n') for l in f]
    except OSError as e:
        raise Unusable(f'cannot read {path}: {e}')
    if 'snapshot-begin' not in lines or 'snapshot-end' not in lines:
        raise Unusable(f'{path} is not a complete snapshot')
    snap = {'verdict': '', 'state': '', 'guid': '', 'armed': {}, 'now': {}, 'canonical': {},
            'leftovers': [], 'firmware': [], 'fwbootmgr': []}
    block = None
    for line in lines:
        if line.endswith('-begin') and line[:-6] in ('firmware', 'fwbootmgr'):
            block = line[:-6]
        elif line.endswith('-end') and line[:-4] in ('firmware', 'fwbootmgr'):
            block = None
        elif block:
            snap[block].append(line)
        elif line.startswith('verdict='):
            snap['verdict'] = line[8:].strip()
        elif line.startswith('state='):
            snap['state'] = line[6:].strip()
        elif line.startswith('armed-guid='):
            snap['guid'] = line[11:].strip().lower()
        elif line.startswith('armed-hash '):
            _, rel, digest = line.split(' ', 2)
            snap['armed'][rel.lower()] = digest.strip().lower()
        elif line.startswith('esp '):
            _, rel, digest = line.split(' ', 2)
            snap['now'][rel.lower()] = digest.strip().lower()
        elif line.startswith('canonical '):
            _, name, digest = line.split(' ', 2)
            snap['canonical'][name.lower()] = digest.strip().lower()
        elif line.startswith('leftover '):
            snap['leftovers'].append(line[9:].strip().lower())
    return snap


def values(lines, key):
    """The GUIDs of a bcdedit element; it continues on indented lines."""
    out, on = [], False
    for line in lines:
        m = re.match(r'^(\S+)\s+(.*\S)\s*$', line)
        if m:
            on = m.group(1).lower() == key
            if on:
                out += [g.lower() for g in GUID.findall(m.group(2))]
        elif on and line.startswith((' ', '\t')):
            out += [g.lower() for g in GUID.findall(line)]
        else:
            on = False
    return out


def windows_identifier(snap):
    ident = None
    for line in snap['firmware']:
        m = re.match(r'^identifier\s+(\{.*\})\s*$', line, re.I)
        if m:
            ident = m.group(1).lower()
        elif ident and re.match(r'^description\s+Windows Boot Manager\s*$', line, re.I):
            return ident
    return None


def windows_first(snap):
    order = values(snap['fwbootmgr'], 'displayorder')
    win = windows_identifier(snap)
    if not order:
        return False, 'the firmware display order could not be read'
    if win is None:
        return False, 'no firmware entry is named Windows Boot Manager'
    if order[0] != win:
        return False, f'Windows Boot Manager is not first in displayorder (first is {order[0]})'
    return True, 'Windows Boot Manager is first in displayorder'


def armed_in_sequence(snap):
    return bool(snap['guid']) and snap['guid'] in values(snap['fwbootmgr'], 'bootsequence')


def chain_problems(snap, before):
    """What differs between the ESP and what the install wrote.

    armed.json records the files that wootc-owned.txt claims: the signed chain
    and the deployer pair. The menus (grub.cfg) are written without a claim, so
    their reference is the snapshot taken before the recover command.
    """
    problems = []
    armed = snap['armed']
    for rel in DEPLOYER_PAIR:
        if rel not in armed:
            problems.append(f'armed.json records no hash for {rel}')
    for rel in MENUS:
        have, was = snap['now'].get(rel, 'missing'), before['now'].get(rel, 'missing')
        if have == 'missing':
            problems.append(f'{rel} is missing')
        elif was != 'missing' and have != was:
            problems.append(f'{rel} is not what it was before')
    for rel, want in sorted(armed.items()):
        have = snap['now'].get(rel, 'missing')
        if have != want:
            problems.append(f'{rel} is {"missing" if have == "missing" else "not what the install wrote"}')
    for rel in DEPLOYER_PAIR:
        canon = snap['canonical'].get(rel.rsplit('/', 1)[1])
        if canon and snap['now'].get(rel) != canon:
            problems.append(f'{rel} differs from the copy in C:\\wootc\\install')
    return problems


def interrupted(path):
    snap = parse(path)
    if snap['verdict'] != 'interrupted':
        return 3, f'recovery-verdict.json says "{snap["verdict"] or "nothing"}", not interrupted'
    if snap['now'].get(DEPLOYER_PAIR[1], 'missing') != 'missing':
        return 3, 'EFI/wootc/deployer-initramfs.img is still on the ESP: the cut missed Phase 2 staging'
    if not snap['leftovers']:
        return 3, 'no Phase 2 leftover is on the ESP: the cut missed Phase 2 staging'
    if not snap['armed'] or not snap['guid']:
        return 4, 'armed.json has no entry GUID or no ESP hashes'
    ok, why = windows_first(snap)
    if not ok:
        return 3, why
    return 0, (f'interrupted; deployer-initramfs.img is missing, {len(snap["leftovers"])} Phase 2 leftover(s) '
               'on the ESP, Windows Boot Manager first')


def armed_checks(snap, before, what):
    problems = chain_problems(snap, before)
    if snap['leftovers']:
        problems.append('Phase 2 leftovers remain: ' + ', '.join(snap['leftovers']))
    if not armed_in_sequence(snap):
        problems.append('the entry is not armed in bootsequence')
    ok, why = windows_first(snap)
    if not ok:
        problems.append(why)
    if problems:
        return 3, f'{what}: ' + '; '.join(problems)
    return None


def output_problem(path, rc, what):
    try:
        with open(path, encoding='utf-8', errors='replace') as f:
            text = f.read()
    except OSError as e:
        raise Unusable(f'cannot read {path}: {e}')
    if rc != '0':
        return f'{what} exited {rc}: ' + (text.strip().splitlines() or [''])[-1]
    if FALSE_REFUSAL.search(text):
        return f'{what} reports a space or ownership refusal'
    return None


def restored(before, after, out, rc):
    was = parse(before)
    if not was['leftovers']:
        return 4, 'the interrupted snapshot has no leftovers to remove'
    snap = parse(after)
    bad = output_problem(out, rc, 'recover -try-again')
    if bad:
        return 3, bad
    verdict = armed_checks(snap, was, 'after Try again')
    if verdict:
        return verdict
    return 0, (f'Try again removed {len(was["leftovers"])} Phase 2 leftover(s), restored the deployer pair, '
               'chain and menus with matching hashes, armed bootsequence; Windows still first')


def repaired(before, after, out, rc):
    was = parse(before)
    snap = parse(after)
    bad = output_problem(out, rc, 'recover -repair-boot')
    if bad:
        return 3, bad
    verdict = armed_checks(snap, was, 'after Repair boot')
    if verdict:
        return verdict
    return 0, 'Repair boot kept the chain and menus at the recorded hashes, armed bootsequence; Windows still first'


def main(argv):
    try:
        if len(argv) == 3 and argv[1] == 'interrupted':
            code, msg = interrupted(argv[2])
        elif len(argv) == 6 and argv[1] in ('restored', 'repaired'):
            code, msg = {'restored': restored, 'repaired': repaired}[argv[1]](*argv[2:])
        else:
            print(__doc__, file=sys.stderr)
            return 2
    except Unusable as e:
        print(f'evidence: {e}')
        return 4
    print(msg)
    return code


if __name__ == '__main__':
    sys.exit(main(sys.argv))
