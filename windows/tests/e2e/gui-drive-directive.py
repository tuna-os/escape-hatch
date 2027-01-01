#!/usr/bin/env python3
"""Build this run's GUI install directive for the frontend being driven.

usage: gui-drive-directive.py <wails|native> <run-id> <directive-id> <image>
       gui-drive-directive.py --manifest <wails|native|engine>
       gui-drive-directive.py --disk-gb [<image>]
       gui-drive-directive.py --luks-passphrase
Prints the directive as base64 so the guest write can verify it byte for byte;
--manifest prints the migration-manifest header lines (tests/e2e/lib/
migration.sh) that record what this frontend's directive chose.

The legacy Wails frontend gets exactly the directive it always got. The native
shell refuses an install directive that names no target volume
(shell/Wootc.Shell.Core/E2EDrive.cs), so its directive names C:, the system
volume of every harness guest. It also names the Linux disk size: the shell's
35 GB default plus the ~23 GB an image needs to unpack fills the 80 GB guest's
~58 GB free exactly, and the engine's check at install time refused it by 1 GB
(run 44720556894). An image whose catalog minDiskGiB is larger gets that
size instead (image_disk.py): aurora-dx:stable ran out of room in 30 GB
(run 49731242313).

The native directive also sets the rest of the form the way a person
migrating would: Windows-Style Mode on (the shell's default is off, and only
that mode collects the time zone, keyboard and wallpaper), and of the Windows
apps the engine detects from tests/e2e/oem/seed-profile.ps1 it keeps Audacity
and Inkscape and unchecks GIMP, so the installed system must carry exactly
the kept apps. The shared golden tests/unit/fixtures/e2e-drive/
directive-install.json is these bytes.

With WOOTC_E2E_WINDOWS_STYLE=off the native directive leaves Windows-Style
Mode off, as the shell's default does. The engine then writes no slurp.json,
so the installed system gets its language, keyboard and time zone from
locale.json and clock.json, which every install writes.

With WOOTC_E2E_REPLACE_WINDOWS=1 (run-e2e.sh --replace-windows) the native
directive also sets replaceWindows: the "Replace Windows" proof of
media-writer#35. The engine then makes the room through the same plan check
as a person's choice. --disk-gb prints the Linux disk size for <image> (the
default image when none is named), which is also the size of the root
partition that the proof asserts.

With WOOTC_E2E_SWITCH_KEEP=1 the native directive also sets switchKeep
("switch and keep", #948): the app sends the choice, not setup-wootc.ps1. The
shell refuses the directive where it does not offer the choice.

With WOOTC_E2E_LUKS_PASSPHRASE_INSTALL=1 (run-e2e.sh --luks-passphrase) the
native directive also asks for passphrase encryption (#604).
--luks-passphrase prints the passphrase, which the harness types at the unlock
prompt of the installed system.

On the BitLocker axis C: is encrypted and is the only drive, so the shell
offers a new volume made from free space on C:, under the drive letter C:.
WOOTC_E2E_NATIVE_STORAGE can still name another drive letter for the
native directive.
"""
import base64
import json
import os
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import image_disk  # noqa: E402

FRONTENDS = ('wails', 'native')
NATIVE_TARGET = 'C:'
NATIVE_DISK_GB = 30
WINDOWS_STYLE_OFF = os.environ.get('WOOTC_E2E_WINDOWS_STYLE') == 'off'
# A standard account's install runs as the administrator, who cannot
# read that account's look: the shell does not offer it, and neither does the
# directive.
NATIVE_WINDOWS_LOOK = os.environ.get('WOOTC_E2E_NATIVE_STANDARD_USER') != '1' and not WINDOWS_STYLE_OFF
NATIVE_FLATPAKS = ('org.audacityteam.Audacity', 'org.inkscape.Inkscape')
# Detected on Windows (seed-profile.ps1 registers GIMP) and left unchecked.
NATIVE_DESELECTED = ('org.gimp.GIMP',)

# A synthetic value for a disposable VM. Lowercase letters and digits, without
# y and z: a German keyboard types these the same as a US one.
LUKS_PASSPHRASE = 'wootc2disk604'


def native_target():
    """The volume of the native directive: C:, or the drive letter in
    WOOTC_E2E_NATIVE_STORAGE."""
    target = os.environ.get('WOOTC_E2E_NATIVE_STORAGE') or NATIVE_TARGET
    if not re.fullmatch(r'[A-Za-z]:', target):
        raise ValueError('WOOTC_E2E_NATIVE_STORAGE must be a drive letter such as E:')
    return target.upper()


def native_disk_gb(image):
    """The native directive's Linux disk: 30 GB, or the image's catalog
    minimum when that is larger."""
    return image_disk.linux_disk_gib(image, NATIVE_DISK_GB)


def install_directive(frontend, run_id, directive_id, image):
    if frontend not in FRONTENDS:
        raise ValueError('unknown GUI frontend')
    if not run_id or not re.fullmatch(r'[0-9a-f]{32}', directive_id) or not image:
        raise ValueError('invalid GUI directive identity')
    # The native parser bounds the run identity; the Wails loop never did.
    if frontend == 'native' and len(run_id) > 128:
        raise ValueError('run identity too long for the native shell')
    value = dict(schemaVersion=1, runId=run_id, directiveId=directive_id,
                 action='install', image=image, username='wootc',
                 password='wootc-e2e-pass', hostname='wootc-test')
    if frontend == 'native':
        value['storageId'] = native_target()
        value['diskSizeGb'] = native_disk_gb(image)
        value['windowsLook'] = NATIVE_WINDOWS_LOOK
        value['flatpaks'] = list(NATIVE_FLATPAKS)
        if os.environ.get('WOOTC_E2E_REPLACE_WINDOWS') == '1':
            value['replaceWindows'] = True
        if os.environ.get('WOOTC_E2E_SWITCH_KEEP') == '1':
            value['switchKeep'] = True
        if os.environ.get('WOOTC_E2E_LUKS_PASSPHRASE_INSTALL') == '1':
            value['encryption'] = 'luks-passphrase'
            value['luksPassphrase'] = LUKS_PASSPHRASE
    return json.dumps(value, separators=(',', ':'))


def manifest_headers(frontend):
    """What the directive chose, as migration-manifest headers. The Wails
    directive sets neither key, so it records nothing. `engine` is the
    engine's install command (lib/engine-install.sh): it has no look option and
    is given no apps, so none of the detected apps may be installed."""
    if frontend == 'engine':
        return ['#windowsLook=0', '#flatpaksSelected=',
                '#flatpaksDeselected=' + ','.join(NATIVE_FLATPAKS + NATIVE_DESELECTED)]
    if frontend not in FRONTENDS:
        raise ValueError('unknown GUI frontend')
    if frontend != 'native':
        return []
    # settingsPath makes migration-check.py hold the system to locale.json.
    path = ['#settingsPath=handoff'] if WINDOWS_STYLE_OFF else []
    return [f'#windowsLook={1 if NATIVE_WINDOWS_LOOK else 0}', *path,
            '#flatpaksSelected=' + ','.join(NATIVE_FLATPAKS),
            '#flatpaksDeselected=' + ','.join(NATIVE_DESELECTED)]


if __name__ == '__main__':
    try:
        if len(sys.argv) in (2, 3) and sys.argv[1] == '--disk-gb':
            print(native_disk_gb(sys.argv[2]) if len(sys.argv) == 3 else NATIVE_DISK_GB)
            sys.exit(0)
        if sys.argv[1:] == ['--luks-passphrase']:
            print(LUKS_PASSPHRASE)
            sys.exit(0)
        if len(sys.argv) == 3 and sys.argv[1] == '--manifest':
            headers = manifest_headers(sys.argv[2])
            if headers:
                print('\n'.join(headers))
            sys.exit(0)
        if len(sys.argv) != 5:
            raise ValueError('usage: gui-drive-directive.py <wails|native> <run-id> <directive-id> <image>')
        raw = install_directive(*sys.argv[1:])
    except ValueError as error:
        print(error, file=sys.stderr)
        sys.exit(2)
    print(base64.b64encode(raw.encode()).decode())
