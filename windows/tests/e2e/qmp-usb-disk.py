#!/usr/bin/env python3
"""Attach a blank file to the running VM as a removable USB disk, or detach it.

usage: qmp-usb-disk.py attach <file> | detach

Item 6 of the MSIX checklist (lib/msix.sh, --msix-usb-write) runs this in the
Windows container, beside qmp-optical-media.py, whose QMP client it uses. The
disk is hot-plugged for that item only, so no boot of the run sees it. Only
the run's own file name is accepted: a wrong path here would hand the guest a
disk of the host.
"""
import importlib.util
from pathlib import Path
import re
import sys
import time

SOCKET = '/run/shm/wootc-control/qmp.sock'
DISK = 'msix-usb'

spec = importlib.util.spec_from_file_location('qmp_optical_media', Path(__file__).resolve().parent / 'qmp-optical-media.py')
optical = importlib.util.module_from_spec(spec)
spec.loader.exec_module(optical)
Refusal = optical.Refusal


def attach(qmp, path):
    if not re.fullmatch(r'/storage/msix-usb\.img', path):
        raise Refusal('Not the file of the virtual USB disk')
    qmp.command('blockdev-add', {'driver': 'raw', 'node-name': DISK,
                                 'file': {'driver': 'file', 'filename': path}})
    try:
        qmp.command('device_add', {'driver': 'usb-storage', 'id': DISK, 'drive': DISK,
                                   'removable': True, 'serial': 'WOOTCUSB1'})
    except Refusal:
        qmp.command('blockdev-del', {'node-name': DISK})
        raise


def detach(qmp, tries=10, pause=1):
    qmp.command('device_del', {'id': DISK})
    # The device lets go of its node after the guest noticed the unplug.
    for left in range(tries - 1, -1, -1):
        try:
            qmp.command('blockdev-del', {'node-name': DISK})
            return
        except Refusal:
            if not left:
                raise
            time.sleep(pause)


def main(args):
    if not (len(args) == 2 and args[0] == 'attach' or args == ['detach']):
        print(__doc__, file=sys.stderr)
        return 2
    qmp = None
    try:
        qmp = optical.QMP(SOCKET, 15)
        if args[0] == 'attach':
            attach(qmp, args[1])
        else:
            detach(qmp)
    except (Refusal, OSError, ValueError) as error:
        print(f'USB disk {args[0]} refused: {error}', file=sys.stderr)
        return 1
    finally:
        if qmp:
            qmp.close()
    print(f'usb-disk-{args[0]}ed')
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
