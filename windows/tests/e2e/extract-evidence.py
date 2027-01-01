#!/usr/bin/env python3
"""Copy the small, readable part of a full E2E evidence artifact.

Usage: extract-evidence.py SOURCE OUTPUT

SOURCE is untrusted: nothing in it is executed and no symlink is followed.
OUTPUT must not exist. Exit status 1 means that nothing useful was found.
"""
import fnmatch
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

MAX_FILES = 400
MAX_BYTES = 100 * 1024 * 1024
MAX_FRAMES = 60
TOP_FILES = ('run-e2e-console.log', 'failure-ledger.txt', 'qemu-serial.log', 'run-e2e.current',
             'deployer.log', 'disk-filesystems.txt')
RUN_FILES = ('results.jsonl', 'container.log', 'qemu-status.txt', 'qga-info.json',
             'guest-processes.txt', 'oem-*.txt', 'oem-*.log', '*.png')
FRAME = re.compile(r'f(\d+)\.ppm')


def entries(directory):
    """The printable, unlinked entries of a real directory."""
    if directory.is_symlink() or not directory.is_dir():
        return []
    return sorted((p for p in directory.iterdir() if p.name.isprintable() and not p.is_symlink()),
                  key=lambda p: p.name)


def tree(directory):
    for path in entries(directory):
        if path.is_dir():
            yield from tree(path)
        elif path.is_file():
            yield path


def pick_frames(directory, limit):
    """The last frame, and the rest spread evenly over the last 30% of them."""
    frames = sorted((int(m[1]), p) for p in entries(directory)
                    if (m := FRAME.fullmatch(p.name)) and p.is_file())
    tail = [p for _, p in frames[len(frames) * 7 // 10:]]
    if len(tail) <= limit:
        return tail
    if limit < 2:
        return tail[len(tail) - limit:]
    return [tail[round(i * (len(tail) - 1) / (limit - 1))] for i in range(limit)]


def ffmpeg_convert(source, destination):
    if not shutil.which('ffmpeg'):
        return False
    # The input format is fixed: a frame cannot make ffmpeg read anything else.
    command = ['ffmpeg', '-nostdin', '-loglevel', 'error', '-protocol_whitelist', 'file',
               '-f', 'image2', '-pattern_type', 'none', '-c:v', 'ppm', '-i', str(source),
               '-frames:v', '1', str(destination)]
    try:
        return subprocess.run(command, timeout=60).returncode == 0 and destination.is_file()
    except subprocess.TimeoutExpired:
        return False


def extract(source, output, convert=ffmpeg_convert):
    """Fill OUTPUT and its index.txt; return the number of files kept."""
    source, output = Path(source), Path(output)
    output.mkdir(parents=True)
    kept, notes, total = [], [], 0

    def keep(path, frame=False):
        nonlocal total
        name = path.relative_to(source)
        if frame:
            name = name.with_suffix('.png')
        destination = output / name
        if destination.exists():
            notes.append(f'duplicate: {path.relative_to(source).as_posix()}')
            return
        # One file is left for the index.
        if len(kept) >= MAX_FILES - 1 or (not frame and total + path.stat().st_size > MAX_BYTES):
            notes.append(f'over the cap: {name.as_posix()}')
            return
        destination.parent.mkdir(parents=True, exist_ok=True)
        if frame:
            if not convert(path, destination):
                destination.unlink(missing_ok=True)
                notes.append(f'not converted: {path.relative_to(source).as_posix()}')
                return
        else:
            shutil.copyfile(path, destination, follow_symlinks=False)
        size = destination.stat().st_size
        if total + size > MAX_BYTES:
            destination.unlink()
            notes.append(f'over the cap: {name.as_posix()}')
            return
        total += size
        kept.append(f'{name.as_posix()}\t{size}\t{path.relative_to(source).as_posix()}')

    top = {p.name: p for p in entries(source)}
    for name in TOP_FILES:
        if name in top and top[name].is_file():
            keep(top[name])
        else:
            notes.append(f'missing: {name}')

    # The frames come first of each run directory's files: they must not lose
    # their place to a large recovery/ tree.
    frames_left = MAX_FRAMES
    runs = [p for p in top.values() if p.is_dir()]
    if not runs:
        notes.append('missing: <run id>/')
    for run in runs:
        files = {p.name: p for p in entries(run)}
        video = {p.name: p for p in entries(files.get('video', run / 'video'))}
        for name in ('markers.txt', 'frame-count.txt'):
            if name in video and video[name].is_file():
                keep(video[name])
            else:
                notes.append(f'missing: {run.name}/video/{name}')
        frames = pick_frames(run / 'video' / 'frames', frames_left) if video else []
        frames_left -= len(frames)
        if not frames:
            notes.append(f'missing: {run.name}/video/frames/f*.ppm')
        # Newest first, so that a cap drops the oldest.
        for path in reversed(frames):
            keep(path, frame=True)
        for pattern in RUN_FILES:
            matches = [p for n, p in files.items() if fnmatch.fnmatchcase(n, pattern) and p.is_file()]
            if not matches:
                notes.append(f'missing: {run.name}/{pattern}')
            for path in matches:
                keep(path)
        # A picture left as .ppm by a host without ffmpeg; a .png of the same name wins.
        for path in sorted(p for n, p in files.items() if n.endswith('.ppm') and p.is_file()):
            keep(path, frame=True)
        recovery = list(tree(run / 'recovery'))
        if not recovery:
            notes.append(f'missing: {run.name}/recovery/')
        for path in recovery:
            keep(path)

    (output / 'index.txt').write_text(
        '\n'.join(['# name\tsize\tsource', *kept, '', '# not kept', *notes]) + '\n',
        encoding='utf-8', errors='replace')
    return len(kept)


def main():
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    count = extract(sys.argv[1], sys.argv[2])
    print(count, 'files kept; see index.txt')
    sys.exit(0 if count else 1)


if __name__ == '__main__':
    main()
