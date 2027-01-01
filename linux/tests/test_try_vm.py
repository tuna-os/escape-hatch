import os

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
