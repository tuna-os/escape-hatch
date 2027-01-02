"""The "Try first" VM (docs/adr/0004): its disk, its shared folders, the
command lines that start it and the runner of those processes. No GTK."""

from __future__ import annotations

import enum
import json
import os
import re
import secrets
import subprocess
import tempfile
import time
from dataclasses import asdict, dataclass
from typing import Callable, NamedTuple, Protocol

from . import APP_ID, kvm

TAG = re.compile(r"[A-Za-z0-9_-]{1,36}")  # 36 bytes is the virtiofs limit
DOC_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")  # a document id of the document portal

_PORTAL_NAME = "org.freedesktop.portal.Documents"
_PORTAL_PATH = "/org/freedesktop/portal/documents"
_PORTAL_TIMEOUT_MS = 5000

# Host path of a document id. Raises when the portal cannot tell.
PortalLookup = Callable[[str], str]
# Drops the portal's grant for a document id. Never touches the files.
PortalRevoke = Callable[[str], None]


class Refusal(enum.Enum):
    NOT_A_FOLDER = "not-a-folder"
    TOO_WIDE = "too-wide"  # /, the home folder, or a folder above it
    VM_DATA = "vm-data"  # holds the VM's own disk and list, or is inside them
    OVERLAP = "overlap"  # already shared, or would change what a read-only share allows
    PORTAL = "portal"  # a document portal folder whose host path cannot be found


class ShareError(ValueError):
    def __init__(self, reason: Refusal, path: str):
        super().__init__(f"{reason.value}: {path}")
        self.reason = reason


@dataclass(frozen=True)
class Share:
    path: str  # with symlinks resolved; what virtiofsd gets (inside the sandbox)
    tag: str
    read_only: bool
    # Set for a folder that came through the document portal: the portal's
    # document id and the folder's path on the host, which the rules use.
    doc_id: str | None = None
    host_path: str | None = None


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


def _portal_fields_ok(share: Share) -> bool:
    """Both portal fields or neither. Lists from before the portal have neither."""
    if share.doc_id is None and share.host_path is None:
        return True
    return (isinstance(share.doc_id, str) and DOC_ID.fullmatch(share.doc_id) is not None
            and isinstance(share.host_path, str) and os.path.isabs(share.host_path))


def shares() -> list[Share]:
    """The shared folders. A list that cannot be read in full shares nothing."""
    try:
        with open(_list_path(), encoding="utf-8") as fh:
            found = [Share(**entry) for entry in json.load(fh)]
        valid = all(isinstance(s.path, str) and os.path.isabs(s.path) and isinstance(s.read_only, bool)
                    and isinstance(s.tag, str) and TAG.fullmatch(s.tag) and _portal_fields_ok(s)
                    for s in found)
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


class _Checked(NamedTuple):
    path: str  # the folder as the sandbox sees it, with symlinks resolved
    doc_id: str | None
    host_path: str | None


def _portal_roots() -> list[str]:
    roots = [f"/run/user/{os.getuid()}/doc"]
    if os.environ.get("XDG_RUNTIME_DIR"):
        roots.append(os.path.join(os.environ["XDG_RUNTIME_DIR"], "doc"))
    return [os.path.realpath(root) for root in roots]


def _portal_parts(real: str) -> tuple[str, str] | None:
    """(document id, path inside the document) for a path in the document
    portal mount, else None. ShareError when it is in the mount without a
    usable id, so that such a path is never treated as an ordinary folder."""
    for root in _portal_roots():
        if real != root and not real.startswith(root + os.sep):
            continue
        first, _, rest = real[len(root):].lstrip(os.sep).partition(os.sep)
        if not DOC_ID.fullmatch(first) or first == "by-app":
            raise ShareError(Refusal.PORTAL, real)
        return first, rest
    return None


def _portal_host_path(doc_id: str) -> str:
    """Asks the document portal (session bus) for the host path of a document."""
    from gi.repository import Gio, GLib

    bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    reply = bus.call_sync(_PORTAL_NAME, _PORTAL_PATH, _PORTAL_NAME, "GetHostPaths",
                          GLib.Variant("(as)", ([doc_id],)), GLib.VariantType("(a{say})"),
                          Gio.DBusCallFlags.NONE, _PORTAL_TIMEOUT_MS, None)
    raw = reply.unpack()[0][doc_id]
    return os.fsdecode(bytes(raw)).rstrip("\0")


def _portal_revoke(doc_id: str) -> None:
    """Removes the portal's entry for a document. The file is not deleted.
    No portal, or no such document: nothing to revoke."""
    try:
        from gi.repository import Gio, GLib
    except ImportError:
        return
    try:
        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        bus.call_sync(_PORTAL_NAME, _PORTAL_PATH, _PORTAL_NAME, "Delete",
                      GLib.Variant("(s)", (doc_id,)), GLib.VariantType("()"),
                      Gio.DBusCallFlags.NONE, _PORTAL_TIMEOUT_MS, None)
    except GLib.Error:
        pass


def _resolve_host(path: str, doc_id: str, inner: str, lookup: PortalLookup) -> str:
    """The host path of a portal folder. Fails closed."""
    try:
        base = lookup(doc_id)
    except Exception as error:  # the portal is missing, or does not know the document
        raise ShareError(Refusal.PORTAL, path) from error
    if not isinstance(base, str) or not base or "\0" in base or not os.path.isabs(base):
        raise ShareError(Refusal.PORTAL, path)
    if not inner or base == os.sep:
        return os.path.realpath(os.path.join(base, inner))
    # The portal shows an exported folder as <doc id>/<its name>/..., and the
    # host path it reports already ends in that name.
    name, _, below = inner.partition(os.sep)
    if name != os.path.basename(base.rstrip(os.sep)):
        raise ShareError(Refusal.PORTAL, path)
    return os.path.realpath(os.path.join(base, below))


def _check(path: str, read_only: bool, others: list[Share],
           lookup: PortalLookup | None = None) -> _Checked:
    """The resolved folder, if it may be shared next to `others`. The rules
    use its host path: for a portal folder that is what the portal reports."""
    real = os.path.realpath(path)
    data = os.path.realpath(data_dir())
    portal = _portal_parts(real)
    if not os.path.isdir(real):
        raise ShareError(Refusal.NOT_A_FOLDER, path)
    doc_id = host = None
    if portal:
        doc_id = portal[0]
        host = _resolve_host(path, doc_id, portal[1], lookup or _portal_host_path)
    where = host or real
    if _within(os.path.realpath(os.path.expanduser("~")), where):
        raise ShareError(Refusal.TOO_WIDE, path)
    if _within(where, data) or _within(data, where):
        raise ShareError(Refusal.VM_DATA, path)
    for other in others:
        there = other.host_path or other.path
        overlaps = _within(where, there) or _within(there, where)
        if where == there or (overlaps and (read_only or other.read_only)):
            raise ShareError(Refusal.OVERLAP, path)
    return _Checked(real, doc_id, host)


def add_share(path: str, read_only: bool = False, *, portal_lookup: PortalLookup | None = None) -> Share:
    """`portal_lookup` maps a document id to its host path; the default asks the portal."""
    found = shares()
    real, doc_id, host = _check(path, read_only, found, portal_lookup)
    share = Share(real, f"share-{secrets.token_hex(6)}", read_only, doc_id, host)
    _save([*found, share])
    return share


def set_read_only(tag: str, read_only: bool, *, portal_lookup: PortalLookup | None = None) -> Share:
    """Changes what one shared folder allows. KeyError for an unknown tag,
    ShareError when the folder no longer passes the rules."""
    found = shares()
    index = next((i for i, share in enumerate(found) if share.tag == tag), None)
    if index is None:
        raise KeyError(tag)
    old = found[index]
    others = found[:index] + found[index + 1:]
    if _check(old.path, read_only, others, portal_lookup) != (old.path, old.doc_id, old.host_path):
        raise ShareError(Refusal.NOT_A_FOLDER, old.path)  # the folder is no longer what was saved
    changed = Share(old.path, old.tag, read_only, old.doc_id, old.host_path)
    found[index] = changed
    _save(found)
    return changed


def remove_share(tag: str, *, portal_revoke: PortalRevoke | None = None) -> None:
    """Stops sharing. The folder and its files are not touched. A portal
    folder's grant is dropped when no other share uses the same document."""
    found = shares()
    kept = [share for share in found if share.tag != tag]
    _save(kept)
    used = {share.doc_id for share in kept}
    for doc_id in {share.doc_id for share in found if share.tag == tag} - used - {None}:
        try:
            (portal_revoke or _portal_revoke)(doc_id)
        except Exception:  # the list is already saved; a stale grant is not worth a failure
            pass


def _option(value: str) -> str:
    """A value inside a QEMU option string, where ",," means one comma."""
    return value.replace(",", ",,")


def launch_plan(*, disk: str, firmware: str, socket_dir: str, qemu: str, virtiofsd: str,
                machine: str = "q35", memory_mib: int = 4096, cpus: int = 2,
                preflight: Callable[[], kvm.Preflight] = kvm.preflight,
                portal_lookup: PortalLookup | None = None) -> LaunchPlan | kvm.Preflight:
    """The command lines, or the failed preflight with its reason and choices.

    `machine` is "q35" on x86_64 and "virt" on aarch64. ShareError when a
    stored folder no longer passes the rules: it may have become a link.
    `portal_lookup` maps a document id to its host path (default: the portal).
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
        if _check(share.path, share.read_only, found[:index], portal_lookup) != (
                share.path, share.doc_id, share.host_path):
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


# virtiofsd logs this after it has dropped its capabilities and opened the
# folder. Its socket exists before that.
READY_LINE = "Waiting for vhost-user socket connection"
STOP_GRACE_SECONDS = 5.0


class VmCancelled(RuntimeError):
    """start_vm stopped because `cancelled` said so, with every process it had started already stopped."""


class VmError(RuntimeError):
    """A VM process failed to start, exited early or was not ready in time."""


class Process(Protocol):
    returncode: int | None

    def poll(self) -> int | None: ...
    def wait(self, timeout: float | None = None) -> int: ...
    def terminate(self) -> None: ...
    def kill(self) -> None: ...


# Starts argv with stdin from /dev/null and stdout and stderr in the log file.
Spawner = Callable[[list[str], str], Process]


def _spawn(argv: list[str], log: str) -> Process:
    with open(log, "wb") as out:
        return subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT)


def _stop(process: Process, grace: float) -> None:
    if process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=grace)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=grace)


def _stop_all(processes: list[Process], grace: float) -> Exception | None:
    """Stops every process even when stopping one fails. The first failure."""
    failure = None
    for process in processes:
        try:
            _stop(process, grace)
        except Exception as error:
            failure = failure or error
    return failure


class VmSession:
    """The running VM: QEMU and one virtiofsd per shared folder. Leaving the
    `with` block stops every process."""

    def __init__(self, qemu: Process, daemons: list[Process], *, grace: float = STOP_GRACE_SECONDS):
        self.qemu = qemu
        self.daemons = daemons
        self.grace = grace

    def wait(self, timeout: float | None = None) -> int:
        """QEMU's exit code. subprocess.TimeoutExpired when it runs on."""
        return self.qemu.wait(timeout=timeout)

    def stop(self) -> None:
        """Terminate QEMU first, then the daemons; kill what ignores it."""
        failure = _stop_all([self.qemu, *self.daemons], self.grace)
        if failure is not None:
            raise failure

    def __enter__(self) -> VmSession:
        return self

    def __exit__(self, *exc) -> None:
        self.stop()


def _socket_of(daemon: list[str]) -> str:
    return daemon[daemon.index("--socket-path") + 1]


def _wait_ready(process: Process, socket: str, log: str, deadline: float,
                cancelled: Callable[[], bool] = lambda: False) -> None:
    """Does not connect to the socket: virtiofsd serves one connection only."""
    while True:
        if cancelled():
            raise VmCancelled("start cancelled")
        if process.poll() is not None:
            raise VmError(f"virtiofsd exited with {process.returncode}")
        try:
            with open(log, encoding="utf-8", errors="replace") as fh:
                ready = READY_LINE in fh.read()
        except OSError as error:
            raise VmError(f"virtiofsd log is unreadable: {error}") from error
        if ready and os.path.exists(socket):
            return
        if time.monotonic() >= deadline:
            raise VmError(f"virtiofsd is not ready at {socket}")
        time.sleep(0.1)


def start_vm(plan: LaunchPlan, *, log_dir: str, ready_timeout: float = 30.0,
             spawner: Spawner = _spawn, grace: float = STOP_GRACE_SECONDS,
             cancelled: Callable[[], bool] = lambda: False) -> VmSession:
    """Starts every virtiofsd, waits until each is ready, then starts QEMU.

    Logs go to `log_dir`/virtiofsd-N.log and qemu.log. VmError, with every
    process already started stopped, when a daemon exits early or is not ready
    in `ready_timeout` seconds, or when QEMU does not start. VmCancelled, in the
    same way, when `cancelled()` turns true: it is checked before each process
    starts and every 0.1 s while a daemon is not ready.
    """
    started: list[Process] = []
    try:
        for index, argv in enumerate(plan.virtiofsd):
            if cancelled():
                raise VmCancelled("start cancelled")
            log = os.path.join(log_dir, f"virtiofsd-{index}.log")
            try:
                started.append(spawner(argv, log))
            except OSError as error:
                raise VmError(f"virtiofsd did not start: {error}") from error
            _wait_ready(started[-1], _socket_of(argv), log, time.monotonic() + ready_timeout, cancelled)
        for daemon in started:  # the first may have exited while the second started
            if daemon.poll() is not None:
                raise VmError(f"virtiofsd exited with {daemon.returncode}")
        if cancelled():
            raise VmCancelled("start cancelled")
        try:
            qemu = spawner(plan.qemu, os.path.join(log_dir, "qemu.log"))
        except OSError as error:
            raise VmError(f"QEMU did not start: {error}") from error
    except BaseException:
        _stop_all(started[::-1], grace)  # the original error matters more
        raise
    return VmSession(qemu, started, grace=grace)
