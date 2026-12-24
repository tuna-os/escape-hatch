#!/usr/bin/env python3
"""Boot a second, disposable VM from the written virtual USB disk.

usage: usb-boot-check.py <disk file> <evidence directory> <seconds>

Item 6 of the MSIX checklist (lib/msix.sh, --msix-usb-write) runs this in the
Windows container after the disk left the Windows VM. The second VM has that
disk only, as removable USB storage with snapshot=on, so the file does not
change. It has no network and no Secure Boot.

The sign that the installer started comes from inside the booted system. QEMU
gives systemd a small probe unit as SMBIOS credentials (systemd 256 or later),
so nothing on the disk is edited. The probe waits for the os-installer process
of the live session (the Arkane Linux installer) and reports on the serial port
with the nonce of this run. Firmware and boot menu output never counts.

Prints "usb-boot: " lines: vm-started or vm-failed, then installer-running,
installer-absent, no-evidence or (the second VM broke) vm-failed.
msix_usb_boot_verdict reads them.
"""
import base64
import ctypes
import os
import re
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

QEMU = os.environ.get('WOOTC_USB_BOOT_QEMU', 'qemu-system-x86_64')
CODE = os.environ.get('WOOTC_USB_BOOT_CODE', '/usr/share/OVMF/OVMF_CODE_4M.fd')
VARS = os.environ.get('WOOTC_USB_BOOT_VARS', '/usr/share/OVMF/OVMF_VARS_4M.fd')

# The probe gives up 480 s after it started, inside the budget of the caller. The
# limit is a time, not a count of rounds: an installer that keeps crashing makes
# each round longer. The installer must still run 20 s after it appeared.
PROBE = '''#!/bin/sh
say() { echo "wootc-usb-boot: @NONCE@ $*" > /dev/ttyS0; }
now() { read -r up _ < /proc/uptime; echo "${up%.*}"; }
say probe-started
end=$(($(now) + 480))
while [ "$(now)" -lt "$end" ]; do
    pid=$(pgrep -o -u arkane -f '^([^ ]*python[0-9.]* )?/usr/bin/os-installer( |$)')
    if [ -n "$pid" ]; then
        sleep 20
        if [ -d "/proc/$pid" ]; then
            while :; do say "installer-running pid=$pid"; sleep 10; done
        fi
    fi
    sleep 5
done
say installer-absent
'''

UNIT = '''[Unit]
Description=wootc USB boot probe
[Service]
ImportCredential=wootc.probe
ExecStart=/bin/sh %d/wootc.probe
'''

DROPIN = '''[Unit]
Wants=wootc-boot-probe.service
'''


def credential(name, text):
    value = base64.b64encode(text.encode()).decode()
    return ['-smbios', f'type=11,value=io.systemd.credential.binary:{name}={value}']


def command(disk, work, evidence, nonce):
    return [QEMU, '-nodefaults', '-machine', 'q35,accel=kvm', '-cpu', 'host', '-smp', '2', '-m', '4G',
            '-drive', f'if=pflash,format=raw,readonly=on,file={CODE}',
            '-drive', f'if=pflash,format=raw,file={work / "vars.fd"}',
            '-drive', f'if=none,id=stick,format=raw,snapshot=on,file={disk}',
            '-device', 'qemu-xhci',
            '-device', 'usb-storage,drive=stick,removable=on,bootindex=1',
            '-device', 'virtio-vga', '-display', 'none', '-nic', 'none', '-no-reboot',
            '-serial', f'file:{evidence / "serial.log"}',
            '-monitor', f'unix:{work / "monitor.sock"},server,nowait',
            *credential('wootc.probe', PROBE.replace('@NONCE@', nonce)),
            *credential('systemd.extra-unit.wootc-boot-probe.service', UNIT),
            *credential('systemd.unit-dropin.multi-user.target~wootc', DROPIN)]


def report(serial, nonce):
    """The probe's verdict in the serial output, or None while it has none."""
    try:
        text = serial.read_bytes().decode('ascii', 'replace')
    except FileNotFoundError:
        return None
    found = re.search(rf'wootc-usb-boot: {nonce} (installer-running pid=[0-9]+|installer-absent)\r?\n', text)
    return found.group(1) if found else None


def screendump(work, evidence):
    """The screen of the second VM, for a person to look at. Never a verdict."""
    path = work / 'monitor.sock'
    if not path.exists():
        return
    try:
        with socket.socket(socket.AF_UNIX) as monitor:
            monitor.settimeout(10)
            monitor.connect(str(path))
            monitor.recv(4096)
            monitor.sendall(f'screendump {evidence / "screen.ppm"}\n'.encode())
            time.sleep(2)
    except OSError as error:
        print(f'no screendump: {error}', file=sys.stderr)


def broke(vm, evidence):
    """True when the QEMU that ended did not end because of its guest."""
    # QEMU exits 0 on SIGTERM too; only its log tells that from a guest reboot.
    return vm.returncode != 0 or b'terminating on signal' in (evidence / 'qemu.log').read_bytes()


def die_with_parent():
    # PR_SET_PDEATHSIG: no second VM stays when this process is killed.
    ctypes.CDLL(None).prctl(1, signal.SIGKILL)


def boot(disk, evidence, budget, work):
    shutil.copyfile(VARS, work / 'vars.fd')
    nonce = secrets.token_hex(8)
    deadline = time.monotonic() + budget
    with (evidence / 'qemu.log').open('wb') as log:
        vm = subprocess.Popen(command(disk, work, evidence, nonce), stdin=subprocess.DEVNULL,
                              stdout=log, stderr=log, preexec_fn=die_with_parent,
                              # snapshot=on keeps the guest's writes here.
                              env=dict(os.environ, TMPDIR=str(work)))
        try:
            try:
                vm.wait(3)
                print(f'usb-boot: vm-failed qemu exited {vm.returncode}')
                return
            except subprocess.TimeoutExpired:
                print('usb-boot: vm-started', flush=True)
            while True:
                found = report(evidence / 'serial.log', nonce)
                if found or vm.poll() is not None or time.monotonic() >= deadline:
                    break
                time.sleep(2)
            if found and (work / 'monitor.sock').exists():
                time.sleep(15)  # The window draws after the process starts.
            screendump(work, evidence)
            exited = vm.poll() is not None
            # The report can arrive just before QEMU ends.
            found = found or report(evidence / 'serial.log', nonce)
            if found:
                print(f'usb-boot: {found}')
            elif exited:
                kind = 'vm-failed' if broke(vm, evidence) else 'no-evidence'
                print(f'usb-boot: {kind} qemu exited {vm.returncode} without a report')
            else:
                print(f'usb-boot: no-evidence no report in {budget} s')
        finally:
            vm.kill()
            vm.wait()


def main(args):
    if len(args) != 3 or not args[2].isdigit():
        print(__doc__, file=sys.stderr)
        return 2
    disk, evidence = Path(args[0]), Path(args[1])
    # An outer timeout must still remove the VM and its files.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(1))
    try:
        shutil.rmtree(evidence, ignore_errors=True)
        evidence.mkdir(parents=True)
        with tempfile.TemporaryDirectory(prefix='wootc-usb-boot-work-') as work:
            boot(disk, evidence, int(args[2]), Path(work))
    except OSError as error:
        print(f'usb-boot: vm-failed {error}')
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
