#!/usr/bin/env python3
"""Say where the written virtual USB disk differs from its image.

usage: usb-image-diff.py <disk file> <image bytes> <chunk digests>

Item 6 of the MSIX checklist (lib/msix.sh, --msix-usb-write) runs this in the
Windows container while the disk is still attached. The digest file holds the
SHA-256 of each 1 MiB chunk of the image, one per line (msix-usb-watch.ps1).
The output is evidence only: the verdict comes from the whole-image hash.

  usb-diff: chunks=<total> differ=<n> first=<byte> last=<byte>
  usb-diff-range: <start>-<end> overlaps <regions>; content=<all-zero|data>
  usb-diff-ranges-omitted: <n>

Offsets are inclusive. A chunk can overlap more than one region, and the
digests do not show in which of them the change is.
"""
import hashlib
import os
import re
import stat
import struct
import sys
import uuid
import zlib

CHUNK = 1024 * 1024
SECTOR = 512
MAX_RANGES = 8
MAX_REGIONS = 6
TABLE = 'partition table area'
GPT_TYPES = {
    'c12a7328-f81f-11d2-ba4b-00a0c93ec93b': 'EFI system',
    'ebd0a0a2-b9e5-4433-87c0-68b6b72699c7': 'Microsoft basic data',
    'e3c9e316-0b5c-4db8-817d-f92df00215ae': 'Microsoft reserved',
    '0fc63daf-8483-4772-8e79-3d69d8477de4': 'Linux filesystem',
    '21686148-6449-6e6f-744e-656564454649': 'BIOS boot',
}


class Unavailable(Exception):
    """The comparison cannot be made; the text is the reason."""


def read_at(disk, offset, length):
    disk.seek(offset)
    data = disk.read(length)
    if len(data) != length:
        raise ValueError('short read')
    return data


def gpt_regions(disk):
    """The (start, end, name) regions of a GPT, end exclusive."""
    header = read_at(disk, SECTOR, SECTOR)
    size, crc = struct.unpack_from('<II', header, 12)
    if header[:8] != b'EFI PART' or not 92 <= size <= SECTOR:
        raise ValueError('no GPT header')
    if zlib.crc32(header[:16] + bytes(4) + header[20:size]) != crc:
        raise ValueError('bad GPT header')
    backup, = struct.unpack_from('<Q', header, 32)
    table, count, entry_size, entries_crc = struct.unpack_from('<QIII', header, 72)
    if entry_size < 128 or not 0 < count * entry_size <= CHUNK:
        raise ValueError('bad GPT entry sizes')
    entries = read_at(disk, table * SECTOR, count * entry_size)
    if zlib.crc32(entries) != entries_crc:
        raise ValueError('bad GPT entries')
    # The MBR, the header and the entries, then the copy that ends the image.
    regions = [(0, 2 * SECTOR, TABLE), (table * SECTOR, table * SECTOR + len(entries), TABLE),
               (backup * SECTOR - len(entries), (backup + 1) * SECTOR, TABLE)]
    for number in range(count):
        kind, _, first, last = struct.unpack_from('<16s16sQQ', entries, number * entry_size)
        if kind == bytes(16):
            continue
        if last < first:
            raise ValueError('bad GPT entry')
        kind = str(uuid.UUID(bytes_le=kind))
        regions.append((first * SECTOR, (last + 1) * SECTOR, f'partition {number + 1} ({GPT_TYPES.get(kind, kind)})'))
    return regions


def mbr_regions(disk):
    sector = read_at(disk, 0, SECTOR)
    if sector[510:] != b'\x55\xaa':
        raise ValueError('no MBR')
    regions = [(0, SECTOR, TABLE)]
    for number in range(4):
        status, kind, first, count = struct.unpack_from('<B3xB3xII', sector, 446 + 16 * number)
        if status not in (0, 0x80):
            raise ValueError('bad MBR entry')
        if kind == 0xEE:
            raise ValueError('the MBR only protects a GPT')
        if kind and count:
            regions.append((first * SECTOR, (first + count) * SECTOR, f'partition {number + 1} (0x{kind:02x})'))
    if len(regions) == 1:
        raise ValueError('empty MBR')
    return regions


def disk_regions(disk):
    """The regions of the disk's own table, or None when it has no good one."""
    for parse in gpt_regions, mbr_regions:
        try:
            return parse(disk)
        except (ValueError, OverflowError, OSError, struct.error):
            continue
    return None


def where(regions, start, end):
    """Every region that the bytes start..end (exclusive) overlap."""
    if regions is None:
        return 'unknown'
    names, covered, gap = [], start, False
    for first, last, name in sorted(regions):
        if first >= end or last <= start:
            continue
        gap = gap or first > covered
        covered = max(covered, last)
        if name not in names:
            names.append(name)
    if len(names) > MAX_REGIONS:
        names[MAX_REGIONS:] = [f'{len(names) - MAX_REGIONS} more']
    if gap or covered < end:
        names.append('outside any partition')
    return ', '.join(names)


def read_digests(path, size):
    with open(path, encoding='ascii') as source:
        digests = source.read(64 * CHUNK).split()
    total = (size + CHUNK - 1) // CHUNK
    if len(digests) != total:
        raise Unavailable(f'{len(digests)} chunk digests, not {total}')
    if not all(re.fullmatch('[0-9a-f]{64}', digest) for digest in digests):
        raise Unavailable('a chunk digest is not a SHA-256')
    return digests


def compare(disk, size, digests):
    """The merged [start, end, chunks, zero chunks] runs that differ."""
    runs = []
    disk.seek(0)
    for number, digest in enumerate(digests):
        start = number * CHUNK
        length = min(CHUNK, size - start)
        data = disk.read(length)
        if len(data) != length:
            raise Unavailable(f'short read of the disk file at {start}')
        if hashlib.sha256(data).hexdigest() == digest:
            continue
        if not runs or runs[-1][1] != start:
            runs.append([start, start, 0, 0])
        runs[-1][1] = start + length
        runs[-1][2] += 1
        runs[-1][3] += not any(data)
    return runs


def report(path, size, digest_path):
    if not re.fullmatch('[1-9][0-9]{0,15}', size):
        raise Unavailable('the image size is not a byte count')
    size = int(size)
    digests = read_digests(digest_path, size)
    with open(path, 'rb') as disk:
        info = os.fstat(disk.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size < size:
            raise Unavailable('the disk file is not a file that can hold the image')
        runs = compare(disk, size, digests)
        regions = disk_regions(disk) if runs else None
    first, last = (runs[0][0], runs[-1][1] - 1) if runs else ('none', 'none')
    lines = [f'usb-diff: chunks={len(digests)} differ={sum(run[2] for run in runs)} first={first} last={last}']
    for start, end, chunks, zero in runs[:MAX_RANGES]:
        content = 'all-zero' if zero == chunks else 'data'
        if 0 < zero < chunks:
            content += f' ({zero} of {chunks} chunks all-zero)'
        lines.append(f'usb-diff-range: {start}-{end - 1} overlaps {where(regions, start, end)}; content={content}')
    if len(runs) > MAX_RANGES:
        lines.append(f'usb-diff-ranges-omitted: {len(runs) - MAX_RANGES}')
    return lines


def main(args):
    if len(args) != 3:
        print(__doc__, file=sys.stderr)
        return 2
    try:
        lines = report(*args)
    except Unavailable as error:
        lines = [f'usb-diff: unavailable ({error})']
    except (OSError, ValueError) as error:
        lines = [f'usb-diff: unavailable ({type(error).__name__})']
    print('\n'.join(lines))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
