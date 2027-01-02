import subprocess
import threading
import time

import pytest

from tunaos_media_writer import kvm, strings, try_vm, try_vm_controller as tvc


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_DATA_HOME", str(home / "app" / "data"))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    return home


def folder(parent, name):
    path = parent / name
    path.mkdir(parents=True)
    return path


READY = tvc.Runtime(disk="/d", qemu="/q", virtiofsd="/v", firmware="/f")


class FakeProcess:
    def __init__(self):
        self.returncode = None
        self.stopped = threading.Event()

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        if not self.stopped.wait(timeout):
            raise subprocess.TimeoutExpired("fake", timeout)
        return self.returncode

    def terminate(self):
        self.finish(0)

    def kill(self):
        self.finish(-9)

    def finish(self, code):
        if self.returncode is None:
            self.returncode = code
        self.stopped.set()


class FakeStart:
    def __init__(self, error=None):
        self.error = error
        self.sessions = []
        self.plans = []

    def __call__(self, plan, *, log_dir, cancelled=lambda: False):
        self.plans.append(plan)
        if self.error:
            raise self.error
        session = try_vm.VmSession(FakeProcess(), [FakeProcess() for _ in plan.virtiofsd], grace=0.1)
        self.sessions.append(session)
        return session


def controller(start=None, runtime=READY, preflight=kvm.Preflight(), states=None):
    result = tvc.TryVmController(preflight=lambda: preflight, runtime=lambda: runtime,
                                 start_vm=start or FakeStart(), post=lambda call: call())
    if states is not None:
        result.connect(lambda c: states.append((c.state, c.message)))
    return result


def wait_for(ctl, state):
    deadline = threading.Event()
    for _ in range(200):
        if ctl.state is state:
            return
        deadline.wait(0.02)
    raise AssertionError(f"still {ctl.state}")


def test_an_unusable_computer_gives_its_reason_and_the_fallbacks():
    ctl = controller(preflight=kvm.Preflight(kvm.Problem.MISSING))
    assert not ctl.usable
    assert ctl.reason == strings.TRY_VM_PROBLEMS["missing"]
    assert ctl.choices == ("keep", "replace", "usb")
    assert ctl.start_blocker() == ctl.reason
    assert ctl.start() is False
    assert ctl.state is tvc.State.FAILED and ctl.message == ctl.reason


def test_a_usable_computer_offers_no_fallback():
    ctl = controller()
    assert ctl.usable and ctl.reason == "" and ctl.choices == ()


def test_refresh_reads_the_check_again():
    answers = iter([kvm.Preflight(kvm.Problem.DENIED), kvm.Preflight()])
    ctl = tvc.TryVmController(preflight=lambda: next(answers), post=lambda call: call())
    assert not ctl.usable
    assert ctl.refresh().usable and ctl.usable


def test_start_is_blocked_while_a_part_is_not_set_up():
    ctl = controller(runtime=tvc.Runtime(disk="/d"))
    assert ctl.start_blocker() == strings.TRY_VM_NOT_SET_UP
    assert ctl.start() is False
    assert ctl.state is tvc.State.FAILED and ctl.message == strings.TRY_VM_NOT_SET_UP


def test_runtime_comes_from_the_environment(tmp_path):
    files = {name: tmp_path / name for name in ("disk", "qemu", "virtiofsd", "fw")}
    for path in files.values():
        path.write_text("")
    files["qemu"].chmod(0o755)
    env = {"TUNAOS_TRY_VM_DISK": str(files["disk"]), "TUNAOS_TRY_VM_QEMU": str(files["qemu"]),
           "TUNAOS_TRY_VM_VIRTIOFSD": str(files["virtiofsd"]), "TUNAOS_TRY_VM_FIRMWARE": str(files["fw"])}
    found = tvc.find_runtime(env)
    # virtiofsd is not executable, so it does not count.
    assert found == tvc.Runtime(disk=str(files["disk"]), qemu=str(files["qemu"]), firmware=str(files["fw"]))
    assert found.missing == ("virtiofsd",)
    files["virtiofsd"].chmod(0o755)
    assert tvc.find_runtime(env).ready


def test_the_flag_is_off_unless_the_environment_sets_it():
    assert not tvc.enabled_by_environment({})
    assert not tvc.enabled_by_environment({"TUNAOS_TRY_VM": "0"})
    assert tvc.enabled_by_environment({"TUNAOS_TRY_VM": "1"})


def test_add_read_only_and_revoke_a_folder(home):
    ctl = controller()
    docs = folder(home, "docs")
    share, problem = ctl.add_folder(str(docs))
    assert problem == "" and share.path == str(docs) and not share.read_only
    assert ctl.set_read_only(share.tag, True) == ""
    assert [s.read_only for s in ctl.shares()] == [True]
    assert ctl.set_read_only(share.tag, False) == ""
    assert ctl.revoke(share.tag) == ""
    assert ctl.shares() == [] and docs.is_dir()


@pytest.mark.parametrize("make, reason", [
    (lambda home: home / "nothing", "not-a-folder"),
    (lambda home: home, "too-wide"),
])
def test_a_refused_folder_gives_the_text_of_its_reason(home, make, reason):
    share, problem = controller().add_folder(str(make(home)))
    assert share is None and problem == strings.TRY_VM_SHARE_ERRORS[reason]


def test_every_refusal_has_a_text():
    assert {r.value for r in try_vm.Refusal} == set(strings.TRY_VM_SHARE_ERRORS)


def test_an_overlap_cannot_become_writable_again(home):
    ctl = controller()
    outer = folder(home, "outer")
    inner = folder(outer, "inner")
    first, _ = ctl.add_folder(str(outer), read_only=False)
    assert ctl.add_folder(str(inner), read_only=True)[1] == strings.TRY_VM_SHARE_ERRORS["overlap"]
    assert first is not None


def test_set_read_only_of_an_unknown_tag_fails_in_words():
    assert controller().set_read_only("nope", True) == strings.TRY_VM_SHARE_FAILED


def test_a_session_runs_reports_and_stops_with_its_folders(home):
    start = FakeStart()
    states = []
    ctl = controller(start, states=states)
    docs = folder(home, "docs")
    ctl.add_folder(str(docs))
    assert ctl.start() is True
    wait_for(ctl, tvc.State.RUNNING)
    assert len(start.plans[0].virtiofsd) == 1
    assert ctl.start() is False  # one session at a time
    assert ctl.add_folder(str(folder(home, "more")))[1] == strings.TRY_VM_SHARES_LOCKED
    assert ctl.revoke("x") == strings.TRY_VM_SHARES_LOCKED
    assert ctl.set_read_only("x", True) == strings.TRY_VM_SHARES_LOCKED
    ctl.stop()
    wait_for(ctl, tvc.State.STOPPED)
    session = start.sessions[0]
    assert session.qemu.stopped.is_set() and all(d.stopped.is_set() for d in session.daemons)
    assert [s for s, _ in states] == [tvc.State.STARTING, tvc.State.RUNNING, tvc.State.STOPPED]


def test_qemu_exiting_on_its_own_is_a_failure_and_stops_the_daemons(home):
    start = FakeStart()
    ctl = controller(start)
    ctl.add_folder(str(folder(home, "docs")))
    ctl.start()
    wait_for(ctl, tvc.State.RUNNING)
    start.sessions[0].qemu.finish(1)
    wait_for(ctl, tvc.State.FAILED)
    assert ctl.message == strings.TRY_VM_EXITED
    assert all(d.stopped.is_set() for d in start.sessions[0].daemons)


def test_a_failed_start_shows_a_plain_message():
    ctl = controller(FakeStart(error=try_vm.VmError("virtiofsd exited with 1")))
    ctl.start()
    wait_for(ctl, tvc.State.FAILED)
    assert ctl.message == strings.TRY_VM_START_FAILED


def test_a_stop_while_starting_stops_the_session_when_it_is_up():
    release = threading.Event()
    inner = FakeStart()

    def slow(plan, *, log_dir, cancelled):
        release.wait(5)
        return inner(plan, log_dir=log_dir)

    ctl = controller(slow)
    ctl.start()
    ctl.stop()
    release.set()
    wait_for(ctl, tvc.State.STOPPED)
    assert inner.sessions[0].qemu.stopped.is_set()


def test_shutdown_stops_a_running_session():
    start = FakeStart()
    ctl = controller(start)
    ctl.start()
    wait_for(ctl, tvc.State.RUNNING)
    ctl.shutdown()
    assert start.sessions[0].qemu.stopped.is_set()
    assert ctl.state is tvc.State.STOPPED


def test_shutdown_during_a_blocked_start_returns_only_after_the_start_is_cleaned_up():
    """start_vm can wait 30 s for virtiofsd; shutdown cancels it and waits for its cleanup."""
    entered, cleaned = threading.Event(), threading.Event()

    def blocked(plan, *, log_dir, cancelled):
        entered.set()
        while not cancelled():
            time.sleep(0.01)
        time.sleep(0.2)  # stopping what it had started takes a moment
        cleaned.set()
        raise try_vm.VmCancelled("start cancelled")

    states = []
    ctl = controller(blocked, states=states)
    ctl.start()
    assert entered.wait(5)
    ctl.shutdown()
    assert cleaned.is_set() and not ctl._worker.is_alive()
    assert ctl.state is tvc.State.STOPPED
    assert [s for s, _ in states] == [tvc.State.STARTING, tvc.State.STOPPED]


def test_stop_cancels_a_blocked_start():
    entered = threading.Event()

    def blocked(plan, *, log_dir, cancelled):
        entered.set()
        while not cancelled():
            time.sleep(0.01)
        raise try_vm.VmCancelled("start cancelled")

    ctl = controller(blocked)
    ctl.start()
    assert entered.wait(5)
    ctl.stop()
    wait_for(ctl, tvc.State.STOPPED)
    assert ctl.message == ""


def test_shutdown_without_a_session_does_nothing():
    controller().shutdown()


def test_a_socket_folder_that_cannot_be_made_fails_the_start(monkeypatch):
    def broken(**_kwargs):
        raise OSError("no space")

    monkeypatch.setattr(tvc.tempfile, "mkdtemp", broken)
    ctl = controller(FakeStart())
    ctl.start()
    wait_for(ctl, tvc.State.FAILED)
    assert ctl.message == strings.TRY_VM_START_FAILED
