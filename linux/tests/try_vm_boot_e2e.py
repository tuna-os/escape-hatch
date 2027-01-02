#!/usr/bin/env python3
"""Boot the "Try first" launch plan (try_vm.py) and check its shared folders.

try_vm's own create_disk, add_share and launch_plan make the disk and the
command lines. A Fedora Cloud image is the test guest; it is not the image the
product will use. The guest reports on the serial console and powers off.

Needs /dev/kvm, qemu-system-x86_64, qemu-img, virtiofsd, OVMF and genisoimage.
Nothing is skipped: a missing part fails the run. HOME and XDG_DATA_HOME are
temporary folders. virtiofsd run as root also needs CAP_DAC_READ_SEARCH, which a
container does not have by default.

The programs, the firmware, the display and the folder for the temporary files
can be chosen. linux-try-vm.yml runs this inside the Flatpak sandbox with its
own QEMU and virtiofsd, `--display gtk` and a genisoimage that runs outside it.

    python3 tests/try_vm_boot_e2e.py [--image FILE]
"""

import argparse
import hashlib
import http.client
import os
import re
import secrets
import shlex
import subprocess
import sys
import tempfile
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.append(os.path.dirname(HERE))

from tunaos_media_writer import try_vm  # noqa: E402

# Fedora keeps this path until the release is end of life, then moves it to
# archives.fedoraproject.org. The checksum is from the signed CHECKSUM file
# next to the image.
IMAGE_URL = ("https://dl.fedoraproject.org/pub/fedora/linux/releases/44/Cloud/x86_64/images/"
             "Fedora-Cloud-Base-Generic-44-1.7.x86_64.qcow2")
IMAGE_SHA256 = "28680fe5b371a5a82ebf43a31926e086a168e59949d03969c5093e7071f90b7f"
DISK_BYTES = 8 << 30
DOWNLOAD_SECONDS = 600
DOWNLOAD_ATTEMPTS = 3
RETRY_SECONDS = 10
READY_SECONDS = 30
# virtiofsd logs this after it has dropped its capabilities and opened the
# folder. Its socket exists before that.
READY_LINE = "Waiting for vhost-user socket connection"
GUEST_SECONDS = 600

CHECKS = ("mount", "read-host-file", "write-file", "read-only-read", "read-only-write",
          "remounted-read-write", "read-only-write-after-remount", "outside-links-seen", "outside-unreachable")

GUEST_SCRIPT = r"""#!/bin/bash
say() { echo "TRYVM $1 $2" > /dev/ttyS0; }
check() { name=$1; shift; if "$@"; then say "$name" ok; else say "$name" FAIL; fi; }
# Succeeds only when every way to change the read-only share fails.
refused() {
  ! touch /mnt/ro/new && ! mkdir /mnt/ro/dir && ! sh -c 'echo no >> /mnt/ro/host.txt' &&
    ! rm -f /mnt/ro/host.txt && ! mv /mnt/ro/host.txt /mnt/ro/moved
}
mounted_read_write() { awk '$2 == "/mnt/ro" { print $4 }' /proc/mounts | grep -q '^rw'; }
links_seen() { test -L /mnt/rw/absolute && test -L /mnt/rw/relative; }
unreachable() {
  ! cat /mnt/rw/absolute && ! cat /mnt/rw/relative && ! cat /mnt/rw/../outside.txt &&
    ! grep -r '@OUTSIDE@' /mnt/rw /mnt/ro
}

mkdir -p /mnt/rw /mnt/ro
check mount eval 'mount -t virtiofs @RW_TAG@ /mnt/rw && mount -t virtiofs -o ro @RO_TAG@ /mnt/ro'
check read-host-file grep -qx '@HOST@' /mnt/rw/host.txt
check write-file eval 'echo "@GUEST@" > /mnt/rw/guest.txt && sync'
check read-only-read grep -qx '@HOST@' /mnt/ro/host.txt
check read-only-write refused
mount -o remount,rw /mnt/ro
check remounted-read-write mounted_read_write
check read-only-write-after-remount refused
check outside-links-seen links_seen
check outside-unreachable unreachable
sync
say done ok
poweroff
"""


def fetch_image(path: str) -> None:
    deadline = time.monotonic() + DOWNLOAD_SECONDS
    for attempt in range(1, DOWNLOAD_ATTEMPTS + 1):
        print(f"+ download {IMAGE_URL} (attempt {attempt})", flush=True)
        try:
            with urllib.request.urlopen(IMAGE_URL, timeout=60) as response, open(path, "wb") as out:
                while chunk := response.read(1 << 20):
                    if time.monotonic() > deadline:
                        raise TimeoutError("the guest image download took too long")
                    out.write(chunk)
                # read() ends without an error when the connection drops.
                expected = int(response.headers["Content-Length"])
                if out.tell() != expected:
                    raise ConnectionError(f"got {out.tell()} of {expected} bytes")
            return
        except (OSError, http.client.HTTPException) as error:
            if attempt == DOWNLOAD_ATTEMPTS or time.monotonic() + RETRY_SECONDS >= deadline:
                raise
            print(f"download failed: {error}", flush=True)
            time.sleep(RETRY_SECONDS)


def sha256(path: str) -> str:
    with open(path, "rb") as fh:
        return hashlib.file_digest(fh, "sha256").hexdigest()


def write(path: str, text: str) -> None:
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


def contents(folder: str) -> dict[str, str]:
    found = {}
    for name in os.listdir(folder):
        with open(os.path.join(folder, name), encoding="utf-8") as fh:
            found[name] = fh.read()
    return found


def run(*argv: str) -> None:
    print("+", " ".join(argv), flush=True)
    subprocess.run(argv, check=True, timeout=300)


def start(argv: list[str], log: str, children: list[subprocess.Popen]) -> subprocess.Popen:
    print("+", " ".join(argv), flush=True)
    with open(log, "wb") as out:
        child = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT)
    children.append(child)
    return child


def check_running(daemon: subprocess.Popen) -> None:
    assert daemon.poll() is None, f"virtiofsd exited with {daemon.returncode}"


def wait_until_ready(socket: str, log: str, daemon: subprocess.Popen) -> None:
    """Does not connect to the socket: virtiofsd serves one connection only."""
    deadline = time.monotonic() + READY_SECONDS
    while True:
        check_running(daemon)
        with open(log, encoding="utf-8", errors="replace") as fh:
            if READY_LINE in fh.read() and os.path.exists(socket):
                break
        assert time.monotonic() < deadline, f"virtiofsd is not ready at {socket}"
        time.sleep(0.1)
    check_running(daemon)


def boot(work: str, options: argparse.Namespace, children: list[subprocess.Popen]) -> None:
    folders = {name: os.path.join(work, name) for name in ("rw", "ro", "home", "run", "seed")}
    for path in folders.values():
        os.mkdir(path)
    os.environ["HOME"] = folders["home"]
    os.environ["XDG_DATA_HOME"] = os.path.join(folders["home"], "data")

    image = options.image
    if not image:
        image = os.path.join(work, "guest.qcow2")
        fetch_image(image)
    assert sha256(image) == IMAGE_SHA256, "the guest image does not match the publisher's checksum"

    disk = try_vm.create_disk(DISK_BYTES)
    run(options.qemu_img, "convert", "-n", "-f", "qcow2", "-O", "raw", image, disk)

    host_token, guest_token, outside_token = (secrets.token_hex(16) for _ in range(3))
    for name in ("rw", "ro"):
        write(os.path.join(folders[name], "host.txt"), host_token + "\n")
    outside = os.path.join(work, "outside.txt")
    write(outside, outside_token + "\n")
    os.symlink(outside, os.path.join(folders["rw"], "absolute"))
    os.symlink("../outside.txt", os.path.join(folders["rw"], "relative"))
    writable = try_vm.add_share(folders["rw"])
    read_only = try_vm.add_share(folders["ro"], read_only=True)

    plan = try_vm.launch_plan(disk=disk, firmware=options.firmware, socket_dir=folders["run"],
                              qemu=options.qemu, virtiofsd=options.virtiofsd)
    assert isinstance(plan, try_vm.LaunchPlan), f"no KVM: {plan.reason}"

    script = GUEST_SCRIPT
    for key, value in {"RW_TAG": writable.tag, "RO_TAG": read_only.tag, "HOST": host_token,
                       "GUEST": guest_token, "OUTSIDE": outside_token}.items():
        script = script.replace(f"@{key}@", value)
    write(os.path.join(folders["seed"], "user-data"), script)
    write(os.path.join(folders["seed"], "meta-data"), f"instance-id: {secrets.token_hex(8)}\n")
    seed = os.path.join(work, "seed.iso")
    run(*shlex.split(options.genisoimage), "-quiet", "-output", seed, "-volid", "cidata", "-joliet", "-rock", folders["seed"])

    for share, daemon in zip((writable, read_only), plan.virtiofsd, strict=True):
        log = os.path.join(work, f"{share.tag}.log")
        child = start(daemon, log, children)
        wait_until_ready(os.path.join(folders["run"], f"{share.tag}.sock"), log, child)

    argv = list(plan.qemu)
    if options.display == "none":
        argv[argv.index("-display") + 1] = "none"
    serial = os.path.join(work, "serial.log")
    argv += ["-drive", f"file={seed},format=raw,if=virtio,readonly=on",
             "-serial", f"file:{serial}", "-monitor", "none", "-no-reboot"]
    for child in children:  # the first may have exited while the second started
        check_running(child)
    qemu = start(argv, os.path.join(work, "qemu.log"), children)
    code = qemu.wait(timeout=GUEST_SECONDS)
    assert code == 0, f"QEMU exited with {code}"

    with open(serial, encoding="utf-8", errors="replace") as fh:
        results = dict(re.findall(r"TRYVM (\S+) (ok|FAIL)\r?$", fh.read(), re.MULTILINE))
    print("guest results:", results, flush=True)
    failed = [name for name in (*CHECKS, "done") if results.get(name) != "ok"]
    assert not failed, f"guest checks failed or missing: {failed}"

    assert contents(folders["ro"]) == {"host.txt": host_token + "\n"}, "the read-only folder changed"
    with open(os.path.join(folders["rw"], "guest.txt"), encoding="utf-8") as fh:
        assert fh.read() == guest_token + "\n", "the host cannot read what the guest wrote"
    with open(outside, encoding="utf-8") as fh:
        assert fh.read() == outside_token + "\n", "the file outside the shares changed"

    for share in (writable, read_only):
        try_vm.remove_share(share.tag)
    assert try_vm.shares() == []
    for name in ("rw", "ro"):
        with open(os.path.join(folders[name], "host.txt"), encoding="utf-8") as fh:
            assert fh.read() == host_token + "\n", "remove_share touched a host file"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--qemu", default="/usr/bin/qemu-system-x86_64")
    parser.add_argument("--virtiofsd", default="/usr/libexec/virtiofsd")
    parser.add_argument("--firmware", default="/usr/share/edk2/ovmf/OVMF.stateless.fd")
    parser.add_argument("--qemu-img", default="qemu-img")
    parser.add_argument("--genisoimage", default="genisoimage",
                        help="a command line; it may start the tool outside a sandbox")
    parser.add_argument("--display", choices=("none", "gtk"), default="none",
                        help="gtk keeps the planned window and needs a display server")
    parser.add_argument("--work-dir", help="where the temporary files go; a sandbox and a host that "
                        "both see this path can pass files to each other")
    parser.add_argument("--image", help="an already downloaded copy of the guest image")
    options = parser.parse_args()
    children: list[subprocess.Popen] = []
    with tempfile.TemporaryDirectory(prefix="tryvm-", dir=options.work_dir) as work:
        passed = False
        try:
            boot(work, options, children)
            passed = True
        finally:
            for child in children:
                child.kill()
                child.wait(timeout=30)
            if not passed:
                for name in sorted(os.listdir(work)):
                    if name.endswith(".log"):
                        with open(os.path.join(work, name), encoding="utf-8", errors="replace") as fh:
                            print(f"----- {name} -----\n{fh.read()}", flush=True)
    print("PASS: the Try first plan booted and the shared folders behaved", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
