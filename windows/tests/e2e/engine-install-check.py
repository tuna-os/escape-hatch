#!/usr/bin/env python3
"""Verdicts of the engine-install lane (lib/engine-install.sh, #212) and of the
200 MiB ESP lane (lib/small-esp-refusal.sh, #715).

usage: engine-install-check.py refusal <reason> <engine-rc> <helper-rc> <helper-out> <state.json>
       engine-install-check.py unchanged <before> <after>
       engine-install-check.py bundle <bundle.json> <image> <signer>
       engine-install-check.py cmdline <grub.cfg> <image>
       engine-install-check.py one-shot <boot entries>
       engine-install-check.py failure-reason <state.json> <stderr>
       engine-install-check.py esp-size <esp reading> <MiB>
       engine-install-check.py esp-refusal <image> <engine-rc> <state.json> <bundle.json> <esp reading>
       engine-install-check.py unchanged-but-bundle <before> <after>

Prints what it saw. Exit status: 0 the claim holds, 3 the product did
something else, 4 the evidence cannot decide (network, no answer), 2 usage.
failure-reason gives no verdict: it prints one line and exits 0.
"""
from collections import Counter
import json
from pathlib import Path
import re
import sys

PROVEN, WRONG, UNKNOWN = 0, 3, 4
ENGINE_FAILED = '1'  # headless.go: 2 is usage or the channel gate, 10 a policy
SECTIONS = ('esp', 'firmware', 'bootmgr')
MIB = 1 << 20
# The step that downloads and checks the image: its id in payload/steps.tsv.
IMAGE_STEP = 'Downloading your Linux system'
# Windows can write a little on the ESP when it is mounted, and the engine
# rounds its figure down.
ESP_TOLERANCE_MIB = 2


def read(path):
    try:
        return Path(path).read_text(encoding='utf-8-sig', errors='replace')
    except OSError:
        return ''


def read_object(path):
    try:
        value = json.loads(read(path))
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def helper_answer(path):
    """The last `error` or `signature` event of check-image (JSON Lines)."""
    found = {}
    for line in read(path).splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict) and event.get('event') in ('error', 'signature'):
            found = event
    return found


def refusal(reason, engine_rc, helper_rc, helper_out, state_path):
    """The engine refused the image, and for its signature.

    The engine's exit code says only that it stopped. The helper's structured
    answer for the same image and signer gives the reason. The engine's own
    state.json must carry that answer's message: the engine then stopped on
    this answer and not on something else.
    """
    answer = helper_answer(helper_out)
    kind, got = answer.get('kind'), answer.get('reason')
    if not engine_rc:
        return UNKNOWN, 'no-answer: the engine gave no exit code'
    if engine_rc == '0':
        return WRONG, 'accepted: the engine installed the image'
    if engine_rc != ENGINE_FAILED:
        return WRONG, f'usage: the engine stopped before the check (exit {engine_rc})'
    if answer.get('event') == 'signature':
        return WRONG, 'accepted: the helper accepts this signer'
    if not helper_rc or helper_rc == '0' or not kind:
        return UNKNOWN, f'no-answer: the helper named no error (exit {helper_rc or "none"})'
    if kind == 'network':
        return UNKNOWN, 'network: the signature could not be checked'
    if kind != 'signature':
        return WRONG, f'usage: the helper answered {kind}'
    if got != reason:
        return WRONG, f'other-reason: {got}, not {reason}'
    state, message = read_object(state_path), answer.get('message')
    if state.get('state') != 'failed' or not message or message not in str(state.get('error', '')):
        return UNKNOWN, 'engine-unattributed: state.json does not carry the answer of the check'
    return PROVEN, f'refused: signature, {got}'


def snapshot(path):
    """The lines of a complete snapshot, or None."""
    lines = [line.rstrip() for line in read(path).splitlines()]
    if 'snapshot-begin' not in lines or 'snapshot-complete' not in lines:
        return None
    body = [l for l in lines[lines.index('snapshot-begin') + 1:lines.index('snapshot-complete')] if l]
    if not all(any(l.startswith(name + ' ') for l in body) for name in SECTIONS):
        return None
    return Counter(body)


def unchanged(before_path, after_path, ignored=None):
    before, after = snapshot(before_path), snapshot(after_path)
    if before is None or after is None:
        return UNKNOWN, 'a snapshot is incomplete'
    if ignored:
        before, after = (Counter({l: n for l, n in s.items() if not l.startswith(ignored)}) for s in (before, after))
    changes = ['+ ' + l for l in (after - before).elements()] + ['- ' + l for l in (before - after).elements()]
    return (WRONG, '\n'.join(changes)) if changes else (PROVEN, f'{sum(before.values())} items unchanged')


def unchanged_but_bundle(before_path, after_path):
    """unchanged, for a refusal that needs the downloaded image first."""
    return unchanged(before_path, after_path, ignored='bundle ')


def esp_reading(path, key):
    """A number of bytes that the guest measured, or None."""
    found = re.search(rf'^{key}=(\d+)\s*$', read(path), re.M)
    return int(found[1]) if found else None


def esp_size(path, mib):
    size = esp_reading(path, 'esp-size')
    if size is None:
        return UNKNOWN, 'the guest gave no size of its ESP'
    return PROVEN if size == int(mib) * MIB else UNKNOWN, f'{size} bytes'


def esp_refusal(image, engine_rc, state_path, bundle_path, esp_path):
    """The engine refused the image, and for the space on the ESP.

    The error is a sentence for a person, so only its facts count: the image,
    and the two sizes. The smaller one must be the free space that the harness
    measured. bundle.json is written when the download is complete: without it
    the engine never had the image, and the run says nothing about the check.
    """
    if not engine_rc:
        return UNKNOWN, 'no-answer: the engine gave no exit code'
    if engine_rc == '0':
        return WRONG, 'accepted: the engine installed the image'
    if engine_rc != ENGINE_FAILED:
        return WRONG, f'usage: the engine stopped before the check (exit {engine_rc})'
    state = read_object(state_path)
    if state.get('state') != 'failed':
        return UNKNOWN, 'no-answer: state.json records no failure'
    step, error = state.get('phaseId'), ' '.join(str(state.get('error') or '').split())
    if step != IMAGE_STEP:
        return WRONG, f'other-step: the engine stopped in {step!r}: {error}'
    if read_object(bundle_path).get('image') != image:
        return UNKNOWN, f'no-image: the download did not finish: {error}'
    figures = sorted(int(n) for n in re.findall(r'\b(\d+) MB\b', error))
    if image not in error or len(figures) != 2:
        return WRONG, f'other-reason: {error}'
    free = esp_reading(esp_path, 'esp-free')
    if free is None:
        return UNKNOWN, 'no-measurement: the guest gave no free space of its ESP'
    available, need = figures
    measured = f'{need} MB needed, {available} MB available, {free // MIB} MB measured'
    if need == available or abs(available - free // MIB) > ESP_TOLERANCE_MIB:
        return WRONG, f'figures: {measured}'
    return PROVEN, f'refused: {measured}'


def bundle(path, image, signer):
    value = read_object(path)
    seen = {key: value.get(key) for key in ('image', 'digest', 'signedBy')}
    good = (seen['image'] == image and seen['signedBy'] == signer
            and re.fullmatch(r'sha256:[0-9a-f]{64}', str(seen['digest'])))
    return PROVEN if good else WRONG, json.dumps(seen)


def cmdline(path, image):
    entries = [l.split() for l in read(path).splitlines() if l.split()[:1] == ['linux']]
    good = [e for e in entries if 'wootc.require_bundle=1' in e and f'wootc.image={image}' in e]
    ok = entries and len(good) == len(entries)
    return PROVEN if ok else WRONG, f'{len(good)} of {len(entries)} deployer entries require the bundle of this image'


def one_shot(path):
    text = read(path)
    entry = re.search(r'^entry=(\{[0-9A-Fa-f-]+\})\s*$', text, re.M)
    armed = re.search(r'^bootsequence\s+(\{[^}]*\})', text, re.M)
    ok = entry and armed and entry.group(1).lower() == armed.group(1).lower()
    return PROVEN if ok else WRONG, (f'recorded entry {entry.group(1) if entry else "none"}, '
                                     f'one-shot {armed.group(1) if armed else "none"}')


def failure_reason(state_path, stderr_path):
    """Why the engine stopped, on one line: its own record, or its last words."""
    state = read_object(state_path)
    if state.get('state') == 'failed':
        parts = [' '.join(str(state.get(key) or '').split()) for key in ('phase', 'error')]
        if any(parts):
            return PROVEN, ': '.join(p for p in parts if p)
    lines = [' '.join(line.split()) for line in read(stderr_path).splitlines() if line.strip()]
    return PROVEN, lines[-1] if lines else 'the engine gave no reason'


COMMANDS = {'refusal': (refusal, 5), 'unchanged': (unchanged, 2), 'bundle': (bundle, 3),
            'cmdline': (cmdline, 2), 'one-shot': (one_shot, 1),
            'failure-reason': (failure_reason, 2), 'esp-size': (esp_size, 2),
            'esp-refusal': (esp_refusal, 5), 'unchanged-but-bundle': (unchanged_but_bundle, 2)}


def main(argv):
    command, count = COMMANDS.get(argv[0] if argv else '', (None, 0))
    if command is None or len(argv) != count + 1:
        print(__doc__, file=sys.stderr)
        return 2
    code, text = command(*argv[1:])
    print(text)
    return code


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
