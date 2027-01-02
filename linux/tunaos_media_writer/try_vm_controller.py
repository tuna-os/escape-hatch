"""The "Try first" VM as the window uses it (docs/adr/0004): the KVM check,
the shared folders, and one VM session that runs on a worker thread. Only the
default `post` needs GLib, so the rest runs without GTK. Behind an opt-in flag."""

from __future__ import annotations

import enum
import os
import shutil
import tempfile
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass

from . import kvm, strings, try_vm

ENV_FLAG = "TUNAOS_TRY_VM"
# The Flatpak's own copies, used when the environment names none.
BUNDLED_QEMU = "/app/bin/qemu-system-x86_64"
BUNDLED_VIRTIOFSD = "/app/libexec/virtiofsd"


def enabled_by_environment(env: Mapping[str, str] = os.environ) -> bool:
    return env.get(ENV_FLAG) == "1"


class State(enum.Enum):
    STOPPED = "stopped"
    STARTING = "starting"
    RUNNING = "running"
    FAILED = "failed"


@dataclass(frozen=True)
class Runtime:
    """What starting the VM needs. An empty string is a part that is not set up."""

    disk: str = ""
    qemu: str = ""
    virtiofsd: str = ""
    firmware: str = ""

    @property
    def missing(self) -> tuple[str, ...]:
        return tuple(name for name in ("disk", "qemu", "virtiofsd", "firmware") if not getattr(self, name))

    @property
    def ready(self) -> bool:
        return not self.missing


def find_runtime(env: Mapping[str, str] = os.environ) -> Runtime:
    """Paths from TUNAOS_TRY_VM_{DISK,QEMU,VIRTIOFSD,FIRMWARE}. A path that is
    not there counts as not set up."""

    def named(key: str, fallback: str, executable: bool) -> str:
        path = env.get(f"{ENV_FLAG}_{key}") or fallback
        if not path or not os.path.isfile(path):
            return ""
        return path if not executable or os.access(path, os.X_OK) else ""

    return Runtime(
        disk=named("DISK", try_vm.disk_path(), False),
        qemu=named("QEMU", BUNDLED_QEMU, True),
        virtiofsd=named("VIRTIOFSD", BUNDLED_VIRTIOFSD, True),
        firmware=named("FIRMWARE", "", False),
    )


def share_error_text(error: try_vm.ShareError) -> str:
    return strings.TRY_VM_SHARE_ERRORS.get(error.reason.value, strings.TRY_VM_SHARE_FAILED)


def _post_to_glib(call: Callable[[], None]) -> None:
    from gi.repository import GLib

    GLib.idle_add(lambda: call() or GLib.SOURCE_REMOVE)


class TryVmController:
    """Listeners run through `post`, which is the main loop in the app."""

    def __init__(self, *, preflight: Callable[[], kvm.Preflight] = kvm.preflight,
                 runtime: Callable[[], Runtime] = find_runtime,
                 start_vm: Callable[..., try_vm.VmSession] = try_vm.start_vm,
                 post: Callable[[Callable[[], None]], None] = _post_to_glib) -> None:
        self._preflight = preflight
        self._runtime = runtime
        self._start_vm = start_vm
        self._post = post
        self._listeners: list[Callable[[TryVmController], None]] = []
        self._lock = threading.Lock()
        self._session: try_vm.VmSession | None = None
        self._worker: threading.Thread | None = None
        self._stop_requested = False
        self.state = State.STOPPED
        self.message = ""
        self.check = preflight()

    def connect(self, listener: Callable[[TryVmController], None]) -> None:
        self._listeners.append(listener)

    def disconnect(self, listener: Callable[[TryVmController], None]) -> None:
        if listener in self._listeners:
            self._listeners.remove(listener)

    def _notify(self) -> None:
        for listener in list(self._listeners):
            listener(self)

    def _set(self, state: State, message: str = "") -> None:
        with self._lock:
            self.state, self.message = state, message
        self._post(self._notify)

    # -- the KVM check -------------------------------------------------
    def refresh(self) -> kvm.Preflight:
        self.check = self._preflight()
        return self.check

    @property
    def usable(self) -> bool:
        return self.check.usable

    @property
    def reason(self) -> str:
        return self.check.reason

    @property
    def choices(self) -> tuple[str, ...]:
        return self.check.choices

    # -- the shared folders --------------------------------------------
    @property
    def active(self) -> bool:
        return self.state in (State.STARTING, State.RUNNING)

    def shares(self) -> list[try_vm.Share]:
        return try_vm.shares()

    def add_folder(self, path: str, read_only: bool = False) -> tuple[try_vm.Share | None, str]:
        """(the share, "") or (None, why not), in words for the person."""
        if self.active:
            return None, strings.TRY_VM_SHARES_LOCKED
        try:
            return try_vm.add_share(path, read_only=read_only), ""
        except try_vm.ShareError as error:
            return None, share_error_text(error)
        except OSError:
            return None, strings.TRY_VM_SHARE_FAILED

    def set_read_only(self, tag: str, read_only: bool) -> str:
        """"" or why not."""
        if self.active:
            return strings.TRY_VM_SHARES_LOCKED
        try:
            try_vm.set_read_only(tag, read_only)
        except try_vm.ShareError as error:
            return share_error_text(error)
        except (KeyError, OSError):
            return strings.TRY_VM_SHARE_FAILED
        return ""

    def revoke(self, tag: str) -> str:
        """"" or why not. The folder itself is not touched."""
        if self.active:
            return strings.TRY_VM_SHARES_LOCKED
        try:
            try_vm.remove_share(tag)
        except OSError:
            return strings.TRY_VM_SHARE_FAILED
        return ""

    # -- the VM --------------------------------------------------------
    def start_blocker(self) -> str:
        """Why Start does nothing, in words for the person; "" when it can."""
        if not self.check.usable:
            return self.check.reason
        if not self._runtime().ready:
            return strings.TRY_VM_NOT_SET_UP
        return ""

    def start(self) -> bool:
        with self._lock:
            if self.state in (State.STARTING, State.RUNNING):
                return False
        blocker = self.start_blocker()
        if blocker:
            self._set(State.FAILED, blocker)
            return False
        runtime = self._runtime()
        with self._lock:
            if self.state in (State.STARTING, State.RUNNING):
                return False
            self._stop_requested = False
            self.state, self.message = State.STARTING, ""
            # Started under the lock, so shutdown never sees a worker that is made but not yet running.
            self._worker = threading.Thread(target=self._run, args=(runtime,), daemon=True)
            self._worker.start()
        self._post(self._notify)
        return True

    def _run(self, runtime: Runtime) -> None:
        socket_dir = None
        session = None
        try:
            socket_dir = tempfile.mkdtemp(prefix="try-vm-", dir=os.environ.get("XDG_RUNTIME_DIR") or None)
            log_dir = os.path.join(try_vm.data_dir(), "log")
            os.makedirs(log_dir, mode=0o700, exist_ok=True)
            plan = try_vm.launch_plan(disk=runtime.disk, firmware=runtime.firmware, socket_dir=socket_dir,
                                      qemu=runtime.qemu, virtiofsd=runtime.virtiofsd, preflight=self._preflight)
            if isinstance(plan, kvm.Preflight):
                self.check = plan
                self._set(State.FAILED, plan.reason)
                return
            session = self._start_vm(plan, log_dir=log_dir, cancelled=self._cancelled)
            with self._lock:
                self._session = session
                stop_now = self._stop_requested
            if stop_now:
                session.stop()
                self._set(State.STOPPED)
                return
            self._set(State.RUNNING)
            code = session.wait()
            session.stop()  # the folders' daemons outlive QEMU until told
            with self._lock:
                stopped = self._stop_requested
            if stopped or code == 0:
                self._set(State.STOPPED)
            else:
                self._set(State.FAILED, strings.TRY_VM_EXITED)
        except try_vm.VmCancelled:  # stop or shutdown came while starting; start_vm stopped what it had begun
            self._set(State.STOPPED)
        except try_vm.ShareError as error:  # a stored folder no longer passes the rules
            self._set(State.FAILED, share_error_text(error))
        except Exception as error:  # noqa: BLE001 - whatever it is, the person sees a failed start
            print(f"try vm: {error}")
            if session is not None:
                try:
                    session.stop()
                except Exception:  # noqa: BLE001
                    pass
            self._set(State.FAILED, strings.TRY_VM_START_FAILED)
        finally:
            with self._lock:
                self._session = None
            if socket_dir is not None:
                shutil.rmtree(socket_dir, ignore_errors=True)

    def _cancelled(self) -> bool:
        with self._lock:
            return self._stop_requested

    def stop(self) -> None:
        """Asks the VM to stop; a start in progress is cancelled."""
        with self._lock:
            if self.state not in (State.STARTING, State.RUNNING):
                return
            self._stop_requested = True
            session = self._session
        if session is not None:
            threading.Thread(target=self._stop_session, args=(session,), daemon=True).start()

    @staticmethod
    def _stop_session(session: try_vm.VmSession) -> None:
        try:
            session.stop()
        except Exception as error:  # noqa: BLE001
            print(f"try vm: stop: {error}")

    def shutdown(self) -> None:
        """Window closes: stops every process and waits until the worker is done,
        also when it is still starting: start_vm sees the cancel within 0.1 s and
        stops what it began, and stopping a process is bounded by its grace time."""
        with self._lock:
            self._stop_requested = True
            session, worker = self._session, self._worker
        if session is not None:
            self._stop_session(session)
        if worker is not None and worker.is_alive():
            worker.join()
