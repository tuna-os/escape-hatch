"""The "Try first" VM (docs/adr/0004): its disk, its shared folders and the
command lines that would start it. Starts no process. No GTK."""

from __future__ import annotations

import enum
import json
import os
import re
import secrets
import tempfile
from dataclasses import asdict, dataclass
from typing import Callable

from . import APP_ID, kvm

TAG = re.compile(r"[A-Za-z0-9_-]{1,36}")  # 36 bytes is the virtiofs limit


class Refusal(enum.Enum):
    NOT_A_FOLDER = "not-a-folder"
    TOO_WIDE = "too-wide"  # /, the home folder, or a folder above it
    VM_DATA = "vm-data"  # holds the VM's own disk and list, or is inside them
    OVERLAP = "overlap"  # already shared, or would change what a read-only share allows


class ShareError(ValueError):
    def __init__(self, reason: Refusal, path: str):
        super().__init__(f"{reason.value}: {path}")
        self.reason = reason


@dataclass(frozen=True)
class Share:
    path: str  # with symlinks resolved
    tag: str
    read_only: bool


@dataclass(frozen=True)
class LaunchPlan:
    virtiofsd: list[list[str]]  # one per shared folder; start these first
    qemu: list[str]


def data_dir() -> str:
    # Inside the Flatpak XDG_DATA_HOME is ~/.var/app/<id>/data.
    base = os.environ.get("XDG_DATA_HOME") or os.path.expanduser(f"~/.var/app/{APP_ID}/data")
    return os.path.join(base, "try")


def disk_path() -> str:
    return os.path.join(data_dir(), "disk.raw")


def create_disk(size: int) -> str:
    """A new, empty, sparse raw disk. FileExistsError if there is one already."""
    os.makedirs(data_dir(), mode=0o700, exist_ok=True)
    path = disk_path()
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC, 0o600)
    try:
        os.ftruncate(fd, size)
    except BaseException:
        os.unlink(path)  # made just now, and still empty
        raise
    finally:
        os.close(fd)
    return path


def _list_path() -> str:
    return os.path.join(data_dir(), "shares.json")


def shares() -> list[Share]:
    """The shared folders. A list that cannot be read in full shares nothing."""
    try:
        with open(_list_path(), encoding="utf-8") as fh:
            found = [Share(**entry) for entry in json.load(fh)]
        valid = all(isinstance(s.path, str) and os.path.isabs(s.path) and isinstance(s.read_only, bool)
                    and TAG.fullmatch(s.tag) for s in found)
    except (OSError, ValueError, TypeError, RecursionError):
        return []
    return found if valid and len({s.tag for s in found}) == len(found) else []


def _save(found: list[Share]) -> None:
    os.makedirs(data_dir(), mode=0o700, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=data_dir(), delete=False) as fh:
        json.dump([asdict(share) for share in found], fh)
    os.replace(fh.name, _list_path())


def _within(path: str, parent: str) -> bool:
    return os.path.commonpath([path, parent]) == parent


def _check(path: str, read_only: bool, others: list[Share]) -> str:
    """The resolved folder, if it may be shared next to `others`."""
    real = os.path.realpath(path)
    data = os.path.realpath(data_dir())
    if not os.path.isdir(real):
        raise ShareError(Refusal.NOT_A_FOLDER, path)
    if _within(os.path.realpath(os.path.expanduser("~")), real):
        raise ShareError(Refusal.TOO_WIDE, path)
    if _within(real, data) or _within(data, real):
        raise ShareError(Refusal.VM_DATA, path)
    for other in others:
        overlaps = _within(real, other.path) or _within(other.path, real)
        if real == other.path or (overlaps and (read_only or other.read_only)):
            raise ShareError(Refusal.OVERLAP, path)
    return real


def add_share(path: str, read_only: bool = False) -> Share:
    found = shares()
    share = Share(_check(path, read_only, found), f"share-{secrets.token_hex(6)}", read_only)
    _save([*found, share])
    return share


def remove_share(tag: str) -> None:
    """Stops sharing. The folder and its files are not touched."""
    _save([share for share in shares() if share.tag != tag])


def _option(value: str) -> str:
    """A value inside a QEMU option string, where ",," means one comma."""
    return value.replace(",", ",,")


def launch_plan(*, disk: str, firmware: str, socket_dir: str, qemu: str, virtiofsd: str,
                machine: str = "q35", memory_mib: int = 4096, cpus: int = 2,
                preflight: Callable[[], kvm.Preflight] = kvm.preflight) -> LaunchPlan | kvm.Preflight:
    """The command lines, or the failed preflight with its reason and choices.

    `machine` is "q35" on x86_64 and "virt" on aarch64. ShareError when a
    stored folder no longer passes the rules: it may have become a link.
    """
    check = preflight()
    if not check.usable:
        return check
    daemons = []
    argv = [
        qemu,
        "-machine", f"{machine},accel=kvm,memory-backend=mem",
        "-cpu", "host",
        "-smp", str(cpus),
        "-m", f"{memory_mib}M",
        "-object", f"memory-backend-memfd,id=mem,size={memory_mib}M,share=on",
        "-bios", firmware,
        "-blockdev", f"driver=raw,node-name=disk,file.driver=file,file.filename={_option(disk)}",
        "-device", "virtio-blk-pci,drive=disk",
        "-vga", "none",
        "-device", "virtio-vga" if machine == "q35" else "virtio-gpu-pci",
        "-device", "virtio-keyboard-pci",
        "-device", "virtio-tablet-pci",
        "-display", "gtk",
    ]
    found = shares()
    for index, share in enumerate(found):
        if _check(share.path, share.read_only, found[:index]) != share.path:
            raise ShareError(Refusal.NOT_A_FOLDER, share.path)
        socket = os.path.join(socket_dir, f"{share.tag}.sock")
        daemon = [virtiofsd, "--socket-path", socket, "--shared-dir", share.path, "--sandbox=none"]
        if share.read_only:
            # virtiofsd refuses writes itself. One too old to know the option does not start.
            daemon.append("--readonly")
        daemons.append(daemon)
        argv += ["-chardev", f"socket,id={share.tag},path={_option(socket)}",
                 "-device", f"vhost-user-fs-pci,chardev={share.tag},tag={share.tag}"]
    return LaunchPlan(daemons, argv)
