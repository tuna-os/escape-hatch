#!/usr/bin/env python3
"""Disk sizes an E2E run gives an image, from its catalog minDiskGiB.

usage: image_disk.py min <image>
       image_disk.py linux <image> <default-gib>
       image_disk.py guest <image> <linux-disk-gib>

Prints one integer, in GiB.

- min: the catalog's minDiskGiB for <image> (app/data/images.json, made from
  catalog/catalog.json), or 0 when the entry has none or is not listed.
- linux: the Linux disk (root.disk) the run asks for: <default-gib>, or the
  image's minimum when that is larger. aurora-dx:stable failed in the 30 GB
  directive disk (E2E run 49731242313, "min-free-space-perc '3%' would be
  exceeded").
- guest: the Windows VM disk (WOOTC_E2E_DISK_SIZE) the run needs for that
  Linux disk, or 0 when the image has no minimum and the run's own default
  stands. C: must hold Windows (about 22 GiB on the 80G base image, which
  had 58 GiB free), the Linux disk, and the deployer's working space (at most
  30 GiB: 29 for an image of 7 GiB compressed, plus slack; install_space.go).
  The sum gets 10 GiB of margin and is rounded up to 10 GiB. The guest disk
  is sparse, so the size costs host space only as it is used.

catalog/README.md, section "Disk size", gives the rule behind minDiskGiB.
"""
import json
from pathlib import Path
import sys

CATALOG = Path(__file__).resolve().parents[2] / 'app' / 'data' / 'images.json'
WINDOWS_GIB = 22
WORKING_SPACE_GIB = 30
MARGIN_GIB = 10


def min_disk_gib(image, catalog=CATALOG):
    """The catalog's minDiskGiB for image, or 0."""
    try:
        entries = json.loads(Path(catalog).read_text())
    except (OSError, ValueError):
        return 0
    for entry in entries if isinstance(entries, list) else []:
        if isinstance(entry, dict) and entry.get('imageRef') == image:
            value = entry.get('minDiskGiB')
            return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0
    return 0


def linux_disk_gib(image, default, catalog=CATALOG):
    return max(int(default), min_disk_gib(image, catalog))


def guest_disk_gib(image, linux_disk, catalog=CATALOG):
    if min_disk_gib(image, catalog) == 0:
        return 0
    need = WINDOWS_GIB + int(linux_disk) + WORKING_SPACE_GIB + MARGIN_GIB
    return -(-need // 10) * 10


def main(argv):
    try:
        if len(argv) == 3 and argv[1] == 'min':
            print(min_disk_gib(argv[2]))
        elif len(argv) == 4 and argv[1] == 'linux':
            print(linux_disk_gib(argv[2], argv[3]))
        elif len(argv) == 4 and argv[1] == 'guest':
            print(guest_disk_gib(argv[2], argv[3]))
        else:
            raise ValueError('usage: image_disk.py min <image> | linux <image> <default-gib> | guest <image> <linux-disk-gib>')
    except ValueError as error:
        print(error, file=sys.stderr)
        return 2
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
