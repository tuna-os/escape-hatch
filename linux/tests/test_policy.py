"""The administrator's policy file, read with the real host commands on files
under tmp_path. The test user cannot make root-owned files, so the runner
reports what `stat` would say on a host where root owns them."""

import json
import os
import shutil
import stat
import subprocess

import pytest

from tunaos_media_writer import policy
from tunaos_media_writer.host import Host


class Admin:
    """Runs the reader's commands. Everything up to `root` is root's, and so is
    everything below it except the paths in `users`."""

    def __init__(self, root):
        self.root = str(root)
        self.users = set()
        self.path = os.path.join(self.root, "etc", "policy.json")
        os.mkdir(os.path.dirname(self.path), 0o755)

    def write(self, value, path=None, mode=0o644):
        path = path or self.path
        with open(path, "w", encoding="utf-8") as f:
            f.write(value if isinstance(value, str) else json.dumps(value))
        os.chmod(path, mode)

    def run(self, argv):
        done = subprocess.run(argv, capture_output=True)
        out = done.stdout
        if "stat -c" in " ".join(argv) and done.returncode == 0 and out.strip() != b"missing":
            path = argv[-1]
            uid, mode = out.split()
            if not path.startswith(self.root + os.sep):
                uid, mode = b"0", b"%x" % (stat.S_IFDIR | 0o755)
            else:
                uid = b"1000" if path in self.users else b"0"
            out = uid + b" " + mode
        return done.returncode, out

    def load(self, run=None):
        # CI runs these tests inside the Flatpak, where the default Host would
        # send the commands to a host that cannot see tmp_path.
        host = Host(flatpak_info=os.path.join(self.root, "no-flatpak-info"))
        return policy.load(host=host, path=self.path, run=run or self.run)


@pytest.fixture
def admin(tmp_path):
    return Admin(os.path.realpath(tmp_path))


OFF = {"DisableMigrate": True, "DisableWriteMedia": True}


def no_limit(p):
    return (not p.disable_migrate and not p.disable_write_media and not p.unreadable
            and p.allows("any", "ghcr.io/x/any:1") and p.default_image == "")


def test_missing_file_sets_no_limit(admin):
    assert no_limit(admin.load())


@pytest.mark.parametrize("key, field, other", [
    ("DisableMigrate", "disable_migrate", "disable_write_media"),
    ("DisableWriteMedia", "disable_write_media", "disable_migrate"),
])
def test_each_flag_turns_off_its_mode(admin, key, field, other):
    admin.write({key: True})
    p = admin.load()
    assert getattr(p, field) and not getattr(p, other)


@pytest.mark.parametrize("value", ["true", 1, [True], None, False])
def test_wrong_typed_or_false_flag_has_no_effect(admin, value):
    admin.write({"DisableMigrate": value, "DisableWriteMedia": value})
    assert no_limit(admin.load())


def test_allowed_images_match_id_or_exact_ref(admin):
    admin.write({"AllowedImages": [" bonito-gnome ", "ghcr.io/x/y:1"]})
    p = admin.load()
    assert p.allows("bonito-gnome", "ghcr.io/x/bonito:1")
    assert p.allows("", "ghcr.io/x/y:1")
    assert not p.allows("other", "ghcr.io/x/y:2")


def test_a_listing_allows_and_preselects_what_its_id_does(admin):
    for name in ("bazzite", "ublue-os/bazzite"):
        admin.write({"AllowedImages": [name], "DefaultImage": name})
        p = admin.load()
        assert p.allows("bazzite", "ref", "ublue-os/bazzite")
        assert p.preselects("bazzite", "ref", "ublue-os/bazzite")
    admin.write({"AllowedImages": ["ublue-os/no-such-system"], "DefaultImage": "ublue-os/no-such-system"})
    p = admin.load()
    assert not p.allows("bazzite", "ref", "ublue-os/bazzite")
    assert not p.preselects("bazzite", "ref", "ublue-os/bazzite")
    assert not p.allows("bazzite", "ref", "")


@pytest.mark.parametrize("value", [[], "bonito-gnome", None])
def test_empty_or_non_list_allowed_images_sets_no_limit(admin, value):
    admin.write({"AllowedImages": value})
    assert no_limit(admin.load())


def test_list_of_only_bad_entries_allows_nothing(admin):
    admin.write({"AllowedImages": [1, ""]})
    assert not admin.load().allows("bonito-gnome", "ghcr.io/x/y:1")


def test_default_image_is_preselected_only_when_allowed(admin):
    admin.write({"DefaultImage": "a"})
    p = admin.load()
    assert p.preselects("a", "ref-a") and not p.preselects("b", "ref-b")
    admin.write({"DefaultImage": "a", "AllowedImages": ["b"]})
    assert not admin.load().preselects("a", "ref-a")
    admin.write({"DefaultImage": 3})
    assert not admin.load().preselects("", "ref")


@pytest.mark.parametrize("who", ["file", "folder"])
def test_a_normal_users_file_or_folder_is_ignored(admin, who):
    admin.write(OFF)
    admin.users.add(admin.path if who == "file" else os.path.dirname(admin.path))
    assert no_limit(admin.load())


@pytest.mark.parametrize("target, mode", [
    ("file", 0o664), ("file", 0o646), ("folder", 0o775), ("folder", 0o757),
])
def test_group_or_world_writable_is_ignored(admin, target, mode):
    admin.write(OFF)
    os.chmod(admin.path if target == "file" else os.path.dirname(admin.path), mode)
    assert no_limit(admin.load())


@pytest.mark.parametrize("bad", [None, "target", "target folder", "link", "middle link"])
def test_symlinks_are_followed_and_every_step_checked(admin, bad):
    folder = os.path.join(admin.root, "store")
    os.mkdir(folder, 0o755)
    target = os.path.join(folder, "real.json")
    admin.write(OFF, path=target)
    middle = os.path.join(folder, "middle")
    os.symlink("real.json", middle)
    os.symlink("../store/middle", admin.path)
    if bad:
        admin.users.add({"target": target, "target folder": folder,
                         "link": admin.path, "middle link": middle}[bad])
    assert admin.load().disable_migrate is (bad is None)


@pytest.mark.parametrize("error, missing", [
    ("No such file or directory", True),  # GNU
    ("No such file or directory (os error 2)", True),  # some uutils versions
    ("Permission denied", False),
    ("Permission denied (os error 13)", False),
])
def test_each_stat_wording_of_a_failure(admin, tmp_path, monkeypatch, error, missing):
    """A fake `stat`, so the result does not depend on this machine's own."""
    fake = tmp_path / "bin" / "stat"
    fake.parent.mkdir()
    fake.write_text(f"#!/bin/sh\necho \"stat: cannot stat '/x': {error}\" >&2\nexit 1\n")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake.parent}{os.pathsep}{os.environ['PATH']}")
    p = admin.load()
    assert no_limit(p) if missing else all_off(p)


@pytest.mark.parametrize("value", [None, {"DisableMigrate": True}])
def test_a_warning_on_stderr_is_not_part_of_the_answer(admin, tmp_path, monkeypatch, value):
    """As the loader warns about a stale LD_PRELOAD, while the command works."""
    fakes = tmp_path / "bin"
    fakes.mkdir()
    for name in ("stat", "readlink", "cat"):
        fake = fakes / name
        fake.write_text(f'#!/bin/sh\necho "ERROR: ld.so: ignored." >&2\nexec {shutil.which(name)} "$@"\n')
        fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{fakes}{os.pathsep}{os.environ['PATH']}")
    if value:
        target = os.path.join(os.path.dirname(admin.path), "real.json")
        admin.write(value, path=target)
        os.symlink("real.json", admin.path)
    p = admin.load()
    if value:
        assert p.disable_migrate and not p.disable_write_media and not p.unreadable
    else:
        assert no_limit(p)


def test_dangling_link_sets_no_limit(admin):
    os.symlink("nowhere", admin.path)
    assert no_limit(admin.load())


def all_off(p):
    return p.unreadable and p.disable_migrate and p.disable_write_media


@pytest.mark.skipif(os.geteuid() == 0, reason="root can search any folder")
def test_a_folder_the_user_cannot_search_turns_both_modes_off(admin):
    admin.write(OFF)
    folder = os.path.dirname(admin.path)
    os.chmod(folder, 0o600)
    try:
        assert all_off(admin.load())
    finally:
        os.chmod(folder, 0o755)


@pytest.mark.parametrize("target", ["policy.json", "x" * 300, "file/policy.json"])
def test_a_lookup_that_fails_turns_both_modes_off(admin, target):
    """A link loop, a name that is too long, a file used as a folder."""
    admin.write(OFF, path=os.path.join(os.path.dirname(admin.path), "file"))
    os.symlink(target, admin.path)
    assert all_off(admin.load())


@pytest.mark.parametrize("text", ["{", "[]", ""])
def test_a_broken_admin_file_turns_both_modes_off(admin, text):
    admin.write(text)
    p = admin.load()
    assert p.unreadable and p.disable_migrate and p.disable_write_media


@pytest.mark.parametrize("code, out", [
    (1, b""), (0, b""), (0, b"0"), (0, b"0 41ed 0"), (0, b"root dir"),
])
def test_a_host_that_does_not_answer_turns_both_modes_off(admin, code, out):
    assert all_off(admin.load(run=lambda argv: (code, out)))


@pytest.mark.parametrize("out", [b"", b"\n", b"real.js"])
def test_a_short_link_target_turns_both_modes_off(admin, out):
    admin.write(OFF, path=os.path.join(os.path.dirname(admin.path), "real.json"))
    os.symlink("real.json", admin.path)

    def run(argv):
        return (0, out) if "readlink" in argv else admin.run(argv)

    assert all_off(admin.load(run=run))


def test_the_flatpak_asks_the_host(tmp_path):
    info = tmp_path / "flatpak-info"
    info.write_text("[Instance]\napp-path=/app\n")
    seen = []

    def run(argv):
        seen.append(argv)
        return 0, b"missing"

    policy.load(host=Host(str(info)), run=run)
    assert seen and all(argv[:2] == ["flatpak-spawn", "--host"] for argv in seen)
