#!/usr/bin/env python3
"""Say where the written virtual USB disk differs from its image.

usage: usb-image-diff.py <disk file> <image bytes> <chunk digests> [<image head>]

Item 6 of the MSIX checklist (lib/msix.sh, --msix-usb-write) runs this in the
Windows container while the disk is still attached. The digest file holds the
SHA-256 of each 1 MiB chunk of the image, one per line (msix-usb-watch.ps1).
The head file holds the first MiB of the image as base64. With it, a changed
first chunk is also compared byte by byte.
The usb-diff lines are evidence only. msix_usb_failures reads the
usb-gpt-relocated line for its verdict, when the whole-image hash differs.

  usb-diff: chunks=<total> differ=<n> first=<byte> last=<byte>
  usb-diff-range: <start>-<end> overlaps <regions>; content=<all-zero|data>
  usb-diff-ranges-omitted: <n>
  usb-diff-bytes: compared=<bytes> differ=<bytes> runs=<n>
  usb-diff-bytes-run: <start>-<end> <field or region>; image=<hex> disk=<hex>
  usb-diff-bytes-omitted: <n>
  usb-gpt-relocated: bytes=<image bytes> sha256=<hash>
  usb-gpt-relocated: no (<reason>)

Offsets are inclusive. A chunk can overlap more than one region, and the
digests do not show in which of them the change is. A run of changed bytes
stops at the end of its field, and the names come from the tables of the image.

A system can move the backup GPT to the end of a disk that is larger than the
image. That Windows does this after the write is an inference (run 51453832544).
The change is in three fields of the primary header: the CRC, the backup LBA
and the last usable LBA. The usb-gpt-relocated line comes only when the first
chunk differs and the image head is good. Its hash is there only when the disk
has a whole, valid relocation. It is the hash of the image range of the disk,
with only those three fields set back to the values in the image.
"""
import base64
import hashlib
import io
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
MAX_BYTE_RUNS = 16
MAX_HEX = 32
TABLE = 'partition table area'
# Offset, length and name; the GPT header is at LBA 1.
MBR_FIELDS = [(0, 440, 'MBR boot code'), (440, 4, 'MBR disk signature'), (444, 2, 'MBR reserved'),
              *((446 + 16 * number, 16, f'MBR partition entry {number + 1}') for number in range(4)),
              (510, 2, 'MBR boot signature')]
GPT_FIELDS = [(0, 8, 'GPT signature'), (8, 4, 'GPT revision'), (12, 4, 'GPT header size'), (16, 4, 'GPT header CRC'),
              (20, 4, 'GPT header reserved'), (24, 8, 'GPT current LBA'), (32, 8, 'GPT backup LBA'),
              (40, 8, 'GPT first usable LBA'), (48, 8, 'GPT last usable LBA'), (56, 16, 'GPT disk GUID'),
              (72, 8, 'GPT entries LBA'), (80, 4, 'GPT entry count'), (84, 4, 'GPT entry size'),
              (88, 4, 'GPT entries CRC'), (92, SECTOR - 92, 'GPT header reserved')]
# The fields of the primary header that a relocation of the backup GPT changes.
MOVED_FIELDS = [(16, 4), (32, 8), (48, 8)]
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


def read_head(path, digest):
    """The first chunk of the image, proven by its digest."""
    try:
        with open(path, encoding='ascii') as source:
            head = base64.b64decode(source.read(2 * CHUNK).strip(), validate=True)
    except OSError:
        raise Unavailable('the image head could not be read') from None
    except ValueError:
        raise Unavailable('the image head is not base64') from None
    if hashlib.sha256(head).hexdigest() != digest:
        raise Unavailable('the image head does not match the first chunk digest')
    return head


def head_fields(head):
    """The (start, end, name) fields of the tables in the image head, end exclusive."""
    fields = [(start, start + length, name) for start, length, name in MBR_FIELDS]
    if head[SECTOR:SECTOR + 8] != b'EFI PART' or len(head) < 2 * SECTOR:
        return fields
    fields += [(SECTOR + start, SECTOR + start + length, name) for start, length, name in GPT_FIELDS]
    table, count, entry_size = struct.unpack_from('<QII', head, SECTOR + 72)
    if table >= 2 and entry_size >= 128 and count * entry_size <= CHUNK:
        for number in range(count):
            start = table * SECTOR + number * entry_size
            if start >= len(head):
                break
            fields.append((start, start + entry_size, f'GPT partition entry {number + 1}'))
    return fields


def byte_runs(head, data, fields, regions):
    """The [start, end, name] runs of changed bytes, end exclusive, one field each."""
    names = {start: (end, name) for start, end, name in fields}
    cuts = {0, len(head)}
    for start, end, _ in fields + (regions or []):
        cuts.update((start, end))
    cuts = sorted(cut for cut in cuts if 0 <= cut <= len(head))
    runs, field_end, field = [], 0, None
    for start, end in zip(cuts, cuts[1:]):
        if start in names:
            field_end, field = names[start]
        if head[start:end] == data[start:end]:
            continue
        name = field if start < field_end else where(regions, start, end)
        run = None
        for at in range(start, end):
            if head[at] == data[at]:
                run = None
            elif run:
                run[1] = at + 1
            else:
                run = [at, at + 1, name]
                runs.append(run)
    return runs


def hex_bytes(data):
    return data[:MAX_HEX].hex() + ('...' if len(data) > MAX_HEX else '')


def report_bytes(disk, digest, head_path, regions):
    """The changed bytes of the first chunk. Never an error: the chunk lines must stay."""
    try:
        head = read_head(head_path, digest)
        data = read_at(disk, 0, len(head))
        # The disk's own table can be the part that changed.
        runs = byte_runs(head, data, head_fields(head), disk_regions(io.BytesIO(head)) or regions)
    except Unavailable as error:
        return [f'usb-diff-bytes: unavailable ({error})']
    except (OSError, ValueError, struct.error) as error:
        return [f'usb-diff-bytes: unavailable ({type(error).__name__})']
    lines = [f'usb-diff-bytes: compared={len(head)} differ={sum(end - start for start, end, _ in runs)} runs={len(runs)}']
    for start, end, name in runs[:MAX_BYTE_RUNS]:
        lines.append(f'usb-diff-bytes-run: {start}-{end - 1} {name}; image={hex_bytes(head[start:end])} disk={hex_bytes(data[start:end])}')
    if len(runs) > MAX_BYTE_RUNS:
        lines.append(f'usb-diff-bytes-omitted: {len(runs) - MAX_BYTE_RUNS}')
    return lines


def gpt_header(sector, name):
    """The fields of a GPT header sector, by name."""
    if len(sector) != SECTOR or sector[:8] != b'EFI PART':
        raise Unavailable(f'{name}: no GPT signature')
    size, crc = struct.unpack_from('<II', sector, 12)
    if not 92 <= size <= SECTOR:
        raise Unavailable(f'{name}: bad size')
    if zlib.crc32(sector[:16] + bytes(4) + sector[20:size]) != crc:
        raise Unavailable(f'{name}: bad CRC')
    keys = 'current', 'alternate', 'first usable LBA', 'last usable LBA', 'disk GUID', 'table', 'entry count', 'entry size', 'entries CRC'
    return dict(zip(keys, struct.unpack_from('<QQQQ16sQIII', sector, 24)))


def restore_fields(data, head):
    """DATA with only the moved header fields set back to the values in HEAD."""
    data = bytearray(data)
    for start, length in MOVED_FIELDS:
        start += SECTOR
        data[start:start + length] = head[start:start + length]
    return bytes(data)


def relocated_sha(disk, size, disk_size, head):
    """The hash of the image range without the relocation. Unavailable when there is no whole one."""
    image = gpt_header(head[SECTOR:2 * SECTOR], 'image header')
    if image['current'] != 1:
        raise Unavailable('image header: not at LBA 1')
    if (image['alternate'] + 1) * SECTOR != size:
        raise Unavailable('image header: the backup LBA is not the end of the image')
    data = read_at(disk, 0, len(head))
    primary = gpt_header(data[SECTOR:2 * SECTOR], 'disk header')
    restored = restore_fields(data, head)
    if restored != head:
        at = next(at for at in range(len(head)) if restored[at] != head[at])
        raise Unavailable(f'byte {at} also differs')
    backup_lba = primary['alternate']
    if (backup_lba + 1) * SECTOR != disk_size:
        raise Unavailable('disk header: the backup LBA is not the end of the disk')
    moved = backup_lba - image['alternate']
    if moved <= 0:
        raise Unavailable('disk header: the backup LBA did not move up')
    if primary['last usable LBA'] - image['last usable LBA'] != moved:
        raise Unavailable('disk header: the last usable LBA moved by another distance')

    backup = gpt_header(read_at(disk, backup_lba * SECTOR, SECTOR), 'backup header')
    if backup['current'] != backup_lba or backup['alternate'] != 1:
        raise Unavailable('backup header: bad current or alternate LBA')
    for key in 'disk GUID', 'first usable LBA', 'last usable LBA', 'entry count', 'entry size', 'entries CRC':
        if backup[key] != primary[key]:
            raise Unavailable(f'backup header: another {key}')

    length = primary['entry count'] * primary['entry size']
    if primary['entry size'] < 128 or not 0 < length <= CHUNK:
        raise Unavailable('disk header: bad entry sizes')
    if primary['table'] < 2 or primary['table'] * SECTOR + length > size:
        raise Unavailable('disk header: the entry array is not in the image')
    if backup['table'] <= primary['last usable LBA'] or backup['table'] * SECTOR + length > backup_lba * SECTOR:
        raise Unavailable('backup header: the entry array is not between the last usable LBA and the header')
    entries = read_at(disk, primary['table'] * SECTOR, length)
    if zlib.crc32(entries) != primary['entries CRC']:
        raise Unavailable('disk header: bad CRC of the entry array')
    if read_at(disk, backup['table'] * SECTOR, length) != entries:
        raise Unavailable('the backup entry array is not the primary one')

    # From the disk, not from the image digests: a later change must show.
    digest = hashlib.sha256(restored)
    disk.seek(len(head))
    left = size - len(head)
    while left:
        data = disk.read(min(CHUNK, left))
        if not data:
            raise Unavailable('short read of the disk file')
        digest.update(data)
        left -= len(data)
    return digest.hexdigest()


def report_relocation(disk, size, disk_size, digest, head_path):
    """The usb-gpt-relocated line; none without a good image head. Never an error."""
    try:
        head = read_head(head_path, digest)
    except Unavailable:
        return []  # usb-diff-bytes gives the reason.
    try:
        return [f'usb-gpt-relocated: bytes={size} sha256={relocated_sha(disk, size, disk_size, head)}']
    except Unavailable as error:
        return [f'usb-gpt-relocated: no ({error})']
    except (OSError, ValueError, OverflowError, struct.error) as error:
        return [f'usb-gpt-relocated: no ({type(error).__name__})']


def report(path, size, digest_path, head_path=None):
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
        changed = []
        if head_path and runs and runs[0][0] == 0:
            changed = report_bytes(disk, digests[0], head_path, regions)
            changed += report_relocation(disk, size, info.st_size, digests[0], head_path)
    first, last = (runs[0][0], runs[-1][1] - 1) if runs else ('none', 'none')
    lines = [f'usb-diff: chunks={len(digests)} differ={sum(run[2] for run in runs)} first={first} last={last}']
    for start, end, chunks, zero in runs[:MAX_RANGES]:
        content = 'all-zero' if zero == chunks else 'data'
        if 0 < zero < chunks:
            content += f' ({zero} of {chunks} chunks all-zero)'
        lines.append(f'usb-diff-range: {start}-{end - 1} overlaps {where(regions, start, end)}; content={content}')
    if len(runs) > MAX_RANGES:
        lines.append(f'usb-diff-ranges-omitted: {len(runs) - MAX_RANGES}')
    return lines + changed


def main(args):
    if len(args) not in (3, 4):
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
