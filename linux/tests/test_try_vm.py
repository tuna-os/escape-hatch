import subprocess
import json
import os
from pathlib import Path

import pytest

from tunaos_media_writer import kvm, try_vm


@pytest.fixture
def home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_DATA_HOME", str(home / "app" / "data"))
    return home


def folder(parent, name):
    path = parent / name
    path.mkdir(parents=True)
    return path


def usable():
    return kvm.Preflight()


def plan(tmp_path, **changes):
    values = dict(disk="/d/disk.raw", firmware="/f/code.fd", socket_dir=str(tmp_path / "run"),
                  qemu="/b/qemu", virtiofsd="/b/virtiofsd", preflight=usable)
    return try_vm.launch_plan(**{**values, **changes})


def refused(path, reason, **kwargs):
    with pytest.raises(try_vm.ShareError) as error:
        try_vm.add_share(path, **kwargs)
    assert error.value.reason is reason


def test_paths_follow_xdg_data_home(home):
    assert try_vm.data_dir() == str(home / "app" / "data" / "try")
    assert try_vm.disk_path() == str(home / "app" / "data" / "try" / "disk.raw")


def test_without_xdg_data_home_the_path_is_the_flatpak_one(home, monkeypatch):
    monkeypatch.delenv("XDG_DATA_HOME")
    assert try_vm.data_dir() == str(home / ".var/app/org.tunaos.MediaWriter/data/try")


def test_the_new_disk_is_sparse(home):
    path = try_vm.create_disk(1 << 30)
    assert path == try_vm.disk_path()
    assert os.stat(path).st_size == 1 << 30
    assert os.stat(path).st_blocks * 512 < 1 << 20


def test_an_existing_disk_is_left_alone(home):
    os.makedirs(try_vm.data_dir())
    with open(try_vm.disk_path(), "wb") as disk:
        disk.write(b"mine")
    with pytest.raises(FileExistsError):
        try_vm.create_disk(1 << 20)
    with open(try_vm.disk_path(), "rb") as disk:
        assert disk.read() == b"mine"


def test_a_link_in_the_disk_place_is_not_followed(home, tmp_path):
    os.makedirs(try_vm.data_dir())
    os.symlink(tmp_path / "elsewhere", try_vm.disk_path())
    with pytest.raises(FileExistsError):
        try_vm.create_disk(1 << 20)
    assert not (tmp_path / "elsewhere").exists()


def test_a_disk_that_cannot_be_sized_leaves_nothing(home):
    with pytest.raises((OSError, OverflowError, ValueError)):
        try_vm.create_disk(-1)
    assert not os.path.exists(try_vm.disk_path())


def test_add_and_remove_persist_and_keep_the_files(home):
    assert try_vm.shares() == []
    photos, music = folder(home, "Photos"), folder(home, "Music")
    (photos / "a.jpg").write_bytes(b"a")
    first = try_vm.add_share(str(photos), read_only=True)
    second = try_vm.add_share(str(music))
    assert first.tag != second.tag
    assert try_vm.shares() == [first, second]
    assert (first.read_only, second.read_only) == (True, False)
    try_vm.remove_share(first.tag)
    assert try_vm.shares() == [second]
    assert (photos / "a.jpg").read_bytes() == b"a"


def test_root_home_and_the_folders_above_home_are_refused(home, tmp_path):
    os.symlink(home, tmp_path / "link")
    for path in ("/", str(home), str(tmp_path), str(tmp_path / "link")):
        refused(path, try_vm.Refusal.TOO_WIDE)
    assert try_vm.shares() == []


def test_the_vm_data_folder_is_refused_from_inside_and_outside(home, tmp_path):
    inside = folder(home / "app" / "data" / "try", "inside")
    os.symlink(inside, tmp_path / "link")
    for path in (try_vm.data_dir(), str(inside), str(home / "app"), str(tmp_path / "link")):
        refused(path, try_vm.Refusal.VM_DATA)
    assert try_vm.shares() == []


def test_a_name_that_only_starts_like_the_data_folder_is_allowed(home):
    assert try_vm.add_share(str(folder(home / "app" / "data", "trying")))


def test_a_file_or_a_missing_folder_is_refused(home):
    (home / "file").write_bytes(b"")
    for path in (home / "file", home / "nothing"):
        refused(str(path), try_vm.Refusal.NOT_A_FOLDER)


def test_a_link_is_stored_as_its_target(home):
    target = folder(home, "real")
    os.symlink(target, home / "link")
    assert try_vm.add_share(str(home / "link")).path == str(target)
    refused(str(target), try_vm.Refusal.OVERLAP)


@pytest.mark.parametrize("outer,inner", [(True, False), (False, True)])
def test_a_writable_share_cannot_open_a_read_only_one(home, outer, inner):
    child = folder(home / "Documents", "child")
    try_vm.add_share(str(home / "Documents"), read_only=outer)
    refused(str(child), try_vm.Refusal.OVERLAP, read_only=inner)


@pytest.mark.parametrize("content", [
    b"", b"not json", b"\xff", b"{}", b'[{"path": "/x"}]',
    b'[{"path": "/x", "tag": "share-1", "read_only": "no"}]',
    b'[{"path": "x", "tag": "share-1", "read_only": false}]',
    b'[{"path": "/x", "tag": "a,b", "read_only": false}]',
    b'[{"path": "/x", "tag": "t", "read_only": false}, {"path": "/y", "tag": "t", "read_only": false}]',
])
def test_a_damaged_list_shares_nothing(home, content):
    os.makedirs(try_vm.data_dir())
    with open(os.path.join(try_vm.data_dir(), "shares.json"), "wb") as fh:
        fh.write(content)
    assert try_vm.shares() == []


@pytest.mark.parametrize("problem", list(kvm.Problem))
def test_no_plan_without_kvm(home, tmp_path, problem):
    result = plan(tmp_path, preflight=lambda: kvm.Preflight(problem))
    assert not isinstance(result, try_vm.LaunchPlan)
    assert result.reason and result.choices == kvm.FALLBACK_CHOICES


def values_of(argv, option):
    return [argv[i + 1] for i, word in enumerate(argv) if word == option]


def test_the_plan_uses_kvm_only_with_shared_memory_and_a_gtk_window(home, tmp_path):
    result = plan(tmp_path)
    argv = result.qemu
    assert argv[0] == "/b/qemu"
    assert result.virtiofsd == []
    (machine,) = values_of(argv, "-machine")
    assert {"accel=kvm", "memory-backend=mem"} <= set(machine.split(","))
    assert not any("tcg" in word for word in argv)
    (memory,) = values_of(argv, "-object")
    assert memory.startswith("memory-backend-memfd,id=mem,") and "share=on" in memory
    assert values_of(argv, "-display") == ["gtk"]
    assert values_of(argv, "-bios") == ["/f/code.fd"]
    assert "file.filename=/d/disk.raw" in values_of(argv, "-blockdev")[0]


def test_each_folder_gets_its_own_daemon_and_device(home, tmp_path):
    reading = try_vm.add_share(str(folder(home, "a,b c")), read_only=True)
    writing = try_vm.add_share(str(folder(home, "w")))
    result = plan(tmp_path)
    for share, daemon in zip((reading, writing), result.virtiofsd, strict=True):
        socket = str(tmp_path / "run" / f"{share.tag}.sock")
        assert daemon[0] == "/b/virtiofsd" and "--sandbox=none" in daemon
        assert values_of(daemon, "--shared-dir") == [share.path]
        assert values_of(daemon, "--socket-path") == [socket]
        assert ("--readonly" in daemon) is share.read_only
        assert f"socket,id={share.tag},path={socket}" in values_of(result.qemu, "-chardev")
        assert f"vhost-user-fs-pci,chardev={share.tag},tag={share.tag}" in values_of(result.qemu, "-device")


def test_commas_are_doubled_in_qemu_option_strings(home, tmp_path):
    try_vm.add_share(str(folder(home, "a")))
    result = plan(tmp_path, disk="/d/x,readonly=on", socket_dir="/run/s,t")
    assert values_of(result.qemu, "-blockdev")[0].endswith("file.filename=/d/x,,readonly=on")
    assert "path=/run/s,,t/" in values_of(result.qemu, "-chardev")[0]
    assert values_of(result.virtiofsd[0], "--socket-path")[0].startswith("/run/s,t/")


def test_a_shared_folder_that_became_a_link_to_home_stops_the_plan(home, tmp_path):
    shared = folder(home, "shared")
    try_vm.add_share(str(shared))
    shared.rmdir()
    os.symlink(home, shared)
    with pytest.raises(try_vm.ShareError):
        plan(tmp_path)


def test_an_arm_computer_gets_a_machine_it_has(home, tmp_path):
    argv = plan(tmp_path, machine="virt").qemu
    assert values_of(argv, "-machine")[0].split(",")[0] == "virt"
    assert "virtio-gpu-pci" in values_of(argv, "-device")


# The document portal: a fake mount under XDG_RUNTIME_DIR and fake lookup and revoke callables.

@pytest.fixture
def portal(home, tmp_path, monkeypatch):
    run = tmp_path / "run"
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(run))

    class Portal:
        hosts = {}  # document id -> host path
        revoked = []

        def mount(self, doc_id, host, *inner):
            self.hosts[doc_id] = str(host)
            # The portal shows an exported folder as <doc id>/<its name>.
            path = run / "doc" / doc_id / Path(host).name
            path.mkdir(parents=True, exist_ok=True)
            for part in inner:
                path = path / part
                path.mkdir(exist_ok=True)
            return path

        def lookup(self, doc_id):
            return self.hosts[doc_id]

        def revoke(self, doc_id):
            self.revoked.append(doc_id)

    fake = Portal()
    fake.hosts, fake.revoked = {}, []
    return fake


def portal_refused(path, reason, fake, **kwargs):
    with pytest.raises(try_vm.ShareError) as error:
        try_vm.add_share(str(path), portal_lookup=fake.lookup, **kwargs)
    assert error.value.reason is reason
    assert try_vm.shares() == []


def test_a_portal_folder_is_accepted_and_keeps_its_sandbox_path(home, tmp_path, portal):
    host = folder(tmp_path / "host", "Photos")
    mounted = portal.mount("abc123", host)
    share = try_vm.add_share(str(mounted), portal_lookup=portal.lookup)
    assert (share.path, share.doc_id, share.host_path) == (str(mounted), "abc123", str(host))
    assert try_vm.shares() == [share]


def test_a_folder_inside_a_portal_document_uses_its_subpath(home, tmp_path, portal):
    host = folder(tmp_path / "host", "Photos")
    mounted = portal.mount("abc123", host, "2026", "trip")
    share = try_vm.add_share(str(mounted), portal_lookup=portal.lookup)
    assert share.host_path == str(host / "2026" / "trip")


def test_a_subfolder_is_not_checked_under_a_doubled_folder_name(home, tmp_path, portal):
    host = folder(tmp_path / "host", "Photos")
    folder(host, "Photos")  # a real Photos/Photos that the bug would have landed on
    mounted = portal.mount("abc123", host, "2026")
    assert try_vm.add_share(str(mounted), portal_lookup=portal.lookup).host_path == str(host / "2026")


def test_a_portal_path_that_is_not_under_the_exported_name_is_refused(home, tmp_path, portal):
    host = folder(tmp_path / "host", "Photos")
    mounted = portal.mount("abc123", host)
    renamed = mounted.with_name("Other")
    mounted.rename(renamed)
    portal_refused(renamed, try_vm.Refusal.PORTAL, portal)


def test_a_portal_folder_above_the_vm_data_folder_is_refused(home, portal):
    os.makedirs(try_vm.data_dir(), exist_ok=True)
    parent = Path(try_vm.data_dir()).parent
    portal_refused(portal.mount("up", parent), try_vm.Refusal.VM_DATA, portal)


def test_the_run_user_path_is_a_portal_path_too(home, tmp_path, portal, monkeypatch):
    uid_root = tmp_path / "uid-run"
    monkeypatch.setattr(os, "getuid", lambda: 4242)
    monkeypatch.setattr(try_vm.os.path, "realpath",
                        lambda p, _real=os.path.realpath: _real(p.replace("/run/user/4242", str(uid_root))))
    mounted = folder(uid_root / "doc", "d1")
    portal.hosts["d1"] = str(home)
    portal_refused(mounted, try_vm.Refusal.TOO_WIDE, portal)


@pytest.mark.parametrize("where", ["root", "home", "above", "data"])
def test_a_portal_folder_that_is_a_wide_or_vm_folder_on_the_host_is_refused(home, tmp_path, portal, where):
    host = {"root": "/", "home": str(home), "above": str(tmp_path),
            "data": try_vm.data_dir()}[where]
    os.makedirs(try_vm.data_dir(), exist_ok=True)
    mounted = portal.mount("wide", host)
    reason = try_vm.Refusal.VM_DATA if where == "data" else try_vm.Refusal.TOO_WIDE
    portal_refused(mounted, reason, portal)


def test_a_portal_folder_inside_the_vm_data_folder_is_refused(home, portal):
    inside = folder(home / "app" / "data" / "try", "inside")
    portal_refused(portal.mount("vm", inside), try_vm.Refusal.VM_DATA, portal)


def test_a_portal_folder_inside_home_on_the_host_is_allowed(home, portal):
    mounted = portal.mount("docs", folder(home, "Documents"))
    assert try_vm.add_share(str(mounted), portal_lookup=portal.lookup).doc_id == "docs"


@pytest.mark.parametrize("read_only", [False, True])
def test_a_portal_folder_that_is_a_share_already_is_refused(home, tmp_path, portal, read_only):
    host = folder(tmp_path / "host", "Photos")
    first = try_vm.add_share(str(host), read_only=read_only)
    portal_refused_after(portal.mount("same", host), portal, first, read_only=read_only)


@pytest.mark.parametrize("outer,inner", [(True, False), (False, True)])
def test_a_portal_folder_cannot_open_a_read_only_share(home, tmp_path, portal, outer, inner):
    host = folder(tmp_path / "host", "Photos")
    child = folder(host, "child")
    first = try_vm.add_share(str(host), read_only=outer)
    portal_refused_after(portal.mount("child", host, "child"), portal, first, read_only=inner)
    assert child.is_dir()


def portal_refused_after(mounted, fake, existing, **kwargs):
    with pytest.raises(try_vm.ShareError) as error:
        try_vm.add_share(str(mounted), portal_lookup=fake.lookup, **kwargs)
    assert error.value.reason is try_vm.Refusal.OVERLAP
    assert try_vm.shares() == [existing]


def test_an_ordinary_folder_that_overlaps_a_portal_share_is_refused(home, tmp_path, portal):
    host = folder(tmp_path / "host", "Photos")
    try_vm.add_share(str(portal.mount("p", host)), portal_lookup=portal.lookup)
    refused(str(host), try_vm.Refusal.OVERLAP)


def test_two_folders_of_one_portal_document_can_be_shared(home, tmp_path, portal):
    host = folder(tmp_path / "host", "Photos")
    folder(host, "a"), folder(host, "b")
    first = try_vm.add_share(str(portal.mount("d", host, "a")), portal_lookup=portal.lookup)
    second = try_vm.add_share(str(portal.mount("d", host, "b")), portal_lookup=portal.lookup)
    assert first.doc_id == second.doc_id


def unresolvable(fake):
    def lookup(doc_id):
        raise OSError("portal error")
    return lookup


@pytest.mark.parametrize("answer", ["", "relative/path", "/host\0path", None, 5, b"/bytes"])
def test_a_host_path_that_is_not_an_absolute_string_is_refused(home, tmp_path, portal, answer):
    mounted = portal.mount("bad", tmp_path)
    with pytest.raises(try_vm.ShareError) as error:
        try_vm.add_share(str(mounted), portal_lookup=lambda doc_id: answer)
    assert error.value.reason is try_vm.Refusal.PORTAL
    assert try_vm.shares() == []


def test_a_portal_that_cannot_answer_is_refused(home, portal):
    mounted = portal.mount("gone", "/nowhere")
    with pytest.raises(try_vm.ShareError) as error:
        try_vm.add_share(str(mounted), portal_lookup=unresolvable(portal))
    assert error.value.reason is try_vm.Refusal.PORTAL
    assert try_vm.shares() == []


def test_a_document_that_the_portal_does_not_know_is_refused(home, portal):
    mounted = portal.mount("unknown", "/x")
    portal.hosts.clear()
    with pytest.raises(try_vm.ShareError) as error:
        try_vm.add_share(str(mounted), portal_lookup=portal.lookup)
    assert error.value.reason is try_vm.Refusal.PORTAL


@pytest.mark.parametrize("name", ["", "by-app", "a b", "x" * 65])
def test_a_portal_path_without_a_usable_document_id_is_refused(home, tmp_path, portal, name):
    mounted = folder(tmp_path / "run" / "doc", name) if name else tmp_path / "run" / "doc"
    mounted.mkdir(parents=True, exist_ok=True)
    called = []
    with pytest.raises(try_vm.ShareError) as error:
        try_vm.add_share(str(mounted), portal_lookup=lambda doc_id: called.append(doc_id) or str(tmp_path))
    assert error.value.reason is try_vm.Refusal.PORTAL
    assert called == []


def test_the_plan_gives_virtiofsd_the_sandbox_path(home, tmp_path, portal):
    host = folder(tmp_path / "host", "Photos")
    share = try_vm.add_share(str(portal.mount("abc", host)), read_only=True, portal_lookup=portal.lookup)
    result = plan(tmp_path, portal_lookup=portal.lookup)
    assert values_of(result.virtiofsd[0], "--shared-dir") == [share.path] != [str(host)]
    assert "--readonly" in result.virtiofsd[0]


def test_the_plan_checks_the_host_path_again(home, tmp_path, portal):
    host = folder(tmp_path / "host", "Photos")
    try_vm.add_share(str(portal.mount("abc", host)), portal_lookup=portal.lookup)
    portal.hosts["abc"] = str(home)  # the document now points at home
    with pytest.raises(try_vm.ShareError) as error:
        plan(tmp_path, portal_lookup=portal.lookup)
    assert error.value.reason is try_vm.Refusal.PORTAL  # and no longer has the folder's name
    portal.hosts["abc"] = str(folder(tmp_path / "host", "Other"))  # a different folder
    with pytest.raises(try_vm.ShareError):
        plan(tmp_path, portal_lookup=portal.lookup)
    del portal.hosts["abc"]  # the portal forgot it
    with pytest.raises(try_vm.ShareError) as error:
        plan(tmp_path, portal_lookup=portal.lookup)
    assert error.value.reason is try_vm.Refusal.PORTAL


def test_removing_a_portal_share_revokes_its_grant_and_keeps_the_files(home, tmp_path, portal):
    host = folder(tmp_path / "host", "Photos")
    (host / "a.jpg").write_bytes(b"a")
    share = try_vm.add_share(str(portal.mount("abc", host)), portal_lookup=portal.lookup)
    try_vm.remove_share(share.tag, portal_revoke=portal.revoke)
    assert portal.revoked == ["abc"]
    assert try_vm.shares() == []
    assert (host / "a.jpg").read_bytes() == b"a"


def test_a_grant_stays_while_another_share_uses_the_document(home, tmp_path, portal):
    host = folder(tmp_path / "host", "Photos")
    folder(host, "a"), folder(host, "b")
    first = try_vm.add_share(str(portal.mount("d", host, "a")), portal_lookup=portal.lookup)
    second = try_vm.add_share(str(portal.mount("d", host, "b")), portal_lookup=portal.lookup)
    try_vm.remove_share(first.tag, portal_revoke=portal.revoke)
    assert portal.revoked == []
    try_vm.remove_share(second.tag, portal_revoke=portal.revoke)
    assert portal.revoked == ["d"]


def test_an_ordinary_share_or_an_unknown_tag_revokes_nothing(home, portal):
    share = try_vm.add_share(str(folder(home, "Music")))
    try_vm.remove_share("share-unknown", portal_revoke=portal.revoke)
    assert try_vm.shares() == [share]
    try_vm.remove_share(share.tag, portal_revoke=portal.revoke)
    assert portal.revoked == [] and try_vm.shares() == []


def test_a_failing_revoke_still_clears_the_list(home, tmp_path, portal):
    share = try_vm.add_share(str(portal.mount("abc", folder(tmp_path / "host", "P"))),
                             portal_lookup=portal.lookup)

    def broken(doc_id):
        raise RuntimeError("no portal")

    try_vm.remove_share(share.tag, portal_revoke=broken)
    assert try_vm.shares() == []


def test_a_list_from_before_the_portal_still_reads(home, tmp_path):
    shared = folder(home, "Music")
    os.makedirs(try_vm.data_dir())
    entry = {"path": str(shared), "tag": "share-1", "read_only": True}
    with open(os.path.join(try_vm.data_dir(), "shares.json"), "w", encoding="utf-8") as fh:
        json.dump([entry], fh)
    (share,) = try_vm.shares()
    assert (share.doc_id, share.host_path) == (None, None)
    assert plan(tmp_path).virtiofsd[0][0] == "/b/virtiofsd"
    try_vm.remove_share("share-1")
    assert try_vm.shares() == []


@pytest.mark.parametrize("extra", [
    {"doc_id": "abc"}, {"host_path": "/h"}, {"doc_id": "a b", "host_path": "/h"},
    {"doc_id": "abc", "host_path": "h"}, {"doc_id": 5, "host_path": "/h"}, {"doc_id": "abc", "host_path": 5},
])
def test_half_or_malformed_portal_fields_share_nothing(home, extra):
    os.makedirs(try_vm.data_dir())
    entry = {"path": "/x", "tag": "share-1", "read_only": False, **extra}
    with open(os.path.join(try_vm.data_dir(), "shares.json"), "w", encoding="utf-8") as fh:
        json.dump([entry], fh)
    assert try_vm.shares() == []


READY = "[INFO  virtiofsd] Waiting for vhost-user socket connection...\n"


class Fake:
    """A child process: poll() gives the next code, then repeats the last."""

    def __init__(self, *codes, ignores_terminate=False, stuck=False):
        self.stuck = stuck
        self.codes = list(codes) or [None]
        self.returncode = None
        self.ignores_terminate = ignores_terminate
        self.calls = []

    def poll(self):
        if self.stuck:
            self.returncode = None
        elif self.calls and not self.ignores_terminate or "kill" in self.calls:
            self.returncode = -9
        else:
            self.returncode = self.codes.pop(0) if len(self.codes) > 1 else self.codes[0]
        return self.returncode

    def terminate(self):
        self.calls.append("terminate")

    def kill(self):
        self.calls.append("kill")

    def wait(self, timeout=None):
        self.calls.append("wait")
        if self.stuck:
            raise subprocess.TimeoutExpired("fake", timeout)
        if self.ignores_terminate and "kill" not in self.calls:
            raise subprocess.TimeoutExpired("fake", timeout)
        return 0


def vm_plan(tmp_path, count=2):
    daemons = [["/b/virtiofsd", "--socket-path", str(tmp_path / f"s{i}.sock")] for i in range(count)]
    return try_vm.LaunchPlan(daemons, ["/b/qemu"])


def spawner(tmp_path, processes, ready=True):
    """Hands out `processes` in order and writes what a started virtiofsd logs."""
    left = list(processes)
    started = []

    def spawn(argv, log):
        started.append(argv)
        process = left.pop(0)
        if isinstance(process, OSError):
            raise process
        daemon = argv[0] != "/b/qemu"
        Path(log).write_text(READY if ready and daemon else "")
        if ready and daemon:
            Path(argv[2]).touch()
        return process

    spawn.started = started
    return spawn


def test_start_vm_starts_ready_daemons_then_qemu(tmp_path):
    daemons, qemu = [Fake(), Fake()], Fake()
    spawn = spawner(tmp_path, [*daemons, qemu])
    vm = try_vm.start_vm(vm_plan(tmp_path), log_dir=str(tmp_path), spawner=spawn)
    assert [argv[0] for argv in spawn.started] == ["/b/virtiofsd", "/b/virtiofsd", "/b/qemu"]
    assert vm.qemu is qemu and vm.daemons == daemons
    assert vm.wait(timeout=1) == 0
    assert all(not p.calls or p.calls == ["wait"] for p in (*daemons, qemu))


def test_early_daemon_exit_stops_the_earlier_daemons(tmp_path):
    first, second = Fake(), Fake(1)
    with pytest.raises(try_vm.VmError, match="exited with 1"):
        try_vm.start_vm(vm_plan(tmp_path), log_dir=str(tmp_path), spawner=spawner(tmp_path, [first, second]))
    assert "terminate" in first.calls


def test_daemon_that_exits_while_the_next_starts_is_an_error(tmp_path):
    first, second, qemu = Fake(None, 3), Fake(), Fake()
    spawn = spawner(tmp_path, [first, second, qemu])
    with pytest.raises(try_vm.VmError, match="exited with 3"):
        try_vm.start_vm(vm_plan(tmp_path), log_dir=str(tmp_path), spawner=spawn)
    assert len(spawn.started) == 2
    assert "terminate" in second.calls


def test_daemon_not_ready_in_time_is_stopped(tmp_path):
    daemon = Fake()
    with pytest.raises(try_vm.VmError, match="not ready"):
        try_vm.start_vm(vm_plan(tmp_path, 1), log_dir=str(tmp_path), ready_timeout=0.2,
                        spawner=spawner(tmp_path, [daemon], ready=False))
    assert "terminate" in daemon.calls


def test_a_socket_alone_is_not_ready(tmp_path):
    daemon = Fake()
    spawn = spawner(tmp_path, [daemon], ready=False)

    def only_socket(argv, log):
        Path(log).write_text("")
        Path(argv[2]).touch()
        return spawn(argv, log)

    with pytest.raises(try_vm.VmError, match="not ready"):
        try_vm.start_vm(vm_plan(tmp_path, 1), log_dir=str(tmp_path), ready_timeout=0.2, spawner=only_socket)


def test_a_start_cancelled_while_a_daemon_is_not_ready_stops_what_it_began(tmp_path):
    first, second = Fake(), Fake()
    spawn = spawner(tmp_path, [first, second], ready=False)
    polls = []

    def cancelled():
        polls.append(1)
        return len(polls) > 3  # the daemon started and never got ready

    with pytest.raises(try_vm.VmCancelled):
        try_vm.start_vm(vm_plan(tmp_path), log_dir=str(tmp_path), ready_timeout=30, spawner=spawn,
                        cancelled=cancelled)
    assert len(spawn.started) == 1 and "terminate" in first.calls


def test_a_start_cancelled_before_qemu_stops_every_daemon(tmp_path):
    daemons = [Fake(), Fake()]
    spawn = spawner(tmp_path, [*daemons, Fake()])
    with pytest.raises(try_vm.VmCancelled):
        try_vm.start_vm(vm_plan(tmp_path), log_dir=str(tmp_path), spawner=spawn,
                        cancelled=lambda: len(spawn.started) == 2)
    assert [argv[0] for argv in spawn.started] == ["/b/virtiofsd", "/b/virtiofsd"]
    assert all("terminate" in d.calls for d in daemons)


def test_qemu_that_does_not_start_stops_every_daemon(tmp_path):
    daemons = [Fake(), Fake()]
    spawn = spawner(tmp_path, [*daemons, FileNotFoundError("qemu")])
    with pytest.raises(try_vm.VmError, match="QEMU did not start"):
        try_vm.start_vm(vm_plan(tmp_path), log_dir=str(tmp_path), spawner=spawn)
    assert all("terminate" in d.calls for d in daemons)


def test_leaving_the_session_stops_everything_and_kills_what_ignores_terminate(tmp_path):
    daemon, qemu = Fake(), Fake(ignores_terminate=True)
    with try_vm.start_vm(vm_plan(tmp_path, 1), log_dir=str(tmp_path), grace=0.1,
                         spawner=spawner(tmp_path, [daemon, qemu])):
        pass
    assert "terminate" in daemon.calls
    assert qemu.calls == ["terminate", "wait", "kill", "wait"]


def test_stop_leaves_an_exited_process_alone(tmp_path):
    done = Fake(0)
    try_vm.VmSession(done, []).stop()
    assert done.calls == []


def test_daemon_that_does_not_spawn_is_a_vm_error_and_stops_the_earlier_ones(tmp_path):
    first = Fake()
    spawn = spawner(tmp_path, [first, PermissionError("virtiofsd")])
    with pytest.raises(try_vm.VmError, match="virtiofsd did not start"):
        try_vm.start_vm(vm_plan(tmp_path), log_dir=str(tmp_path), spawner=spawn)
    assert "terminate" in first.calls


def test_an_unreadable_daemon_log_is_a_vm_error(tmp_path):
    with pytest.raises(try_vm.VmError, match="log is unreadable"):
        try_vm.start_vm(vm_plan(tmp_path, 1), log_dir=str(tmp_path), spawner=lambda argv, log: Fake())


def test_stop_reaches_every_process_when_one_cannot_be_stopped(tmp_path):
    qemu, daemon = Fake(stuck=True), Fake()
    with pytest.raises(subprocess.TimeoutExpired):
        try_vm.VmSession(qemu, [daemon], grace=0.1).stop()
    assert "terminate" in daemon.calls


def test_a_failed_cleanup_does_not_replace_the_start_error(tmp_path):
    stuck, second = Fake(stuck=True), Fake(1)
    spawn = spawner(tmp_path, [stuck, second])
    with pytest.raises(try_vm.VmError, match="exited with 1"):
        try_vm.start_vm(vm_plan(tmp_path), log_dir=str(tmp_path), grace=0.1, spawner=spawn)
    assert "kill" in stuck.calls


def test_set_read_only_changes_one_share_and_keeps_its_tag(home):
    first = try_vm.add_share(str(folder(home, "a")))
    second = try_vm.add_share(str(folder(home, "b")))
    changed = try_vm.set_read_only(first.tag, True)
    assert changed.tag == first.tag and changed.read_only
    assert try_vm.shares() == [changed, second]
    with pytest.raises(KeyError):
        try_vm.set_read_only("nope", True)


def test_set_read_only_false_is_refused_where_it_would_overlap_a_read_only_share(home):
    outer = folder(home, "outer")
    inner = folder(outer, "inner")
    # Overlapping read-only folders are stored as they were made; making one writable is refused.
    both = [try_vm.Share(str(outer), "t-outer", True), try_vm.Share(str(inner), "t-inner", True)]
    try_vm._save(both)
    with pytest.raises(try_vm.ShareError) as error:
        try_vm.set_read_only("t-inner", False)
    assert error.value.reason is try_vm.Refusal.OVERLAP


def test_set_read_only_refuses_a_folder_that_became_a_link(home, tmp_path):
    real = folder(home, "real")
    share = try_vm.add_share(str(real))
    other = folder(home, "other")
    real.rmdir()
    real.symlink_to(other)
    with pytest.raises(try_vm.ShareError):
        try_vm.set_read_only(share.tag, True)
    assert not try_vm.shares()[0].read_only
