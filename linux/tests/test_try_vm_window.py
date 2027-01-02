"""The opt-in "Try first" screens (docs/adr/0004) in a real window, with the
flag on and the VM faked. Needs GTK and a display, as tests/ui_smoke.py does."""

import pytest

pytest.importorskip("gi")

from conftest import FAKE_HELPER  # noqa: E402
from test_try_vm_controller import FakeStart  # noqa: E402

from tunaos_media_writer import kvm, strings, try_vm, try_vm_controller as tvc  # noqa: E402
from tunaos_media_writer.funnel import Funnel  # noqa: E402
from tunaos_media_writer.policy import Policy  # noqa: E402


def make_app(tmp_path, monkeypatch, *, enabled, preflight=kvm.Preflight(), runtime=tvc.Runtime()):
    from gi.repository import Gdk, Gio

    from tunaos_media_writer import window
    from tunaos_media_writer.app import Application

    if Gdk.Display.get_default() is None:
        pytest.skip("no display")
    for name, folder in (("XDG_STATE_HOME", "state"), ("XDG_CONFIG_HOME", "config"), ("XDG_CACHE_HOME", "cache"),
                         ("XDG_DATA_HOME", "data")):
        monkeypatch.setenv(name, str(tmp_path / folder))
    monkeypatch.setattr(window, "TryVmController", lambda: tvc.TryVmController(
        preflight=lambda: preflight, runtime=lambda: runtime, start_vm=FakeStart(), post=lambda call: call()))
    app = Application(load_policy=Policy, counts=Funnel(str(tmp_path / "funnel"), ""), try_vm_enabled=enabled)
    app.fake_helper = FAKE_HELPER
    app.set_flags(app.get_flags() | Gio.ApplicationFlags.NON_UNIQUE)  # each test registers its own
    app.register(None)
    app.activate()
    return app


def test_with_the_flag_off_the_window_has_no_try_first(tmp_path, monkeypatch):
    app = make_app(tmp_path, monkeypatch, enabled=False)
    try:
        assert app.window.try_vm is None and not app.window.migrate.try_group.get_visible()
        app.window.migrate.show_try_first()
        assert app.window.migrate.try_dialog is None
    finally:
        app.window.close()


def test_without_kvm_the_dialog_says_why_and_offers_the_other_ways(tmp_path, monkeypatch):
    app = make_app(tmp_path, monkeypatch, enabled=True, preflight=kvm.Preflight(kvm.Problem.DENIED))
    try:
        pages = app.window.migrate
        pages.show_try_first()
        assert pages.try_stack.get_visible_child_name() == "unavailable"
        assert strings.TRY_VM_PROBLEMS["denied"] in pages.try_unavailable.get_description()
        assert pages.try_usb_button.get_visible()
        assert not pages.try_replace_row.get_sensitive()
    finally:
        app.window.close()


def test_with_kvm_folders_can_be_shared_made_read_only_and_revoked(tmp_path, monkeypatch):
    app = make_app(tmp_path, monkeypatch, enabled=True)
    docs = tmp_path / "home" / "docs"
    docs.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    try:
        pages = app.window.migrate
        pages.show_try_first()
        assert pages.try_stack.get_visible_child_name() == "ready"
        # No guest disk or QEMU is set up: Start says so instead of failing later.
        assert not pages.try_start_button.get_sensitive()
        assert pages.try_status.get_label() == strings.TRY_VM_NOT_SET_UP
        assert pages._add_try_folder(str(docs)) == ""
        assert len(pages.try_share_rows) == 1 and [s.path for s in try_vm.shares()] == [str(docs)]
        assert pages._add_try_folder(str(tmp_path / "nothing")) == strings.TRY_VM_SHARE_ERRORS["not-a-folder"]
        tag = try_vm.shares()[0].tag
        pages._on_try_read_only(_Switch(True), None, tag)
        assert try_vm.shares()[0].read_only
        pages._on_try_revoke(tag)
        assert try_vm.shares() == [] and not pages.try_share_rows and docs.is_dir()
    finally:
        app.window.close()


def _chooser_result(dialog_error=None, path=None):
    """A FileDialog whose select_folder_finish fails with `dialog_error`, or returns a folder at `path`."""
    from gi.repository import Gio, GLib, Gtk

    class Dialog:
        def select_folder_finish(self, _result):
            if dialog_error is not None:
                raise GLib.Error.new_literal(Gtk.DialogError.quark(), "chooser", dialog_error)
            return Gio.File.new_for_path(path)

    return Dialog()


class _Toasts:
    """Stands in for the Adw.ToastOverlay, which has no getter for what it shows."""

    def __init__(self):
        self.titles = []

    def add_toast(self, toast):
        self.titles.append(toast.get_title())


def test_a_chooser_that_fails_says_so_and_a_dismissed_one_stays_silent(tmp_path, monkeypatch):
    from gi.repository import Gtk

    app = make_app(tmp_path, monkeypatch, enabled=True)
    try:
        pages = app.window.migrate
        pages.show_try_first()
        pages.try_toasts = toasts = _Toasts()
        pages._on_try_folder_chosen(_chooser_result(Gtk.DialogError.DISMISSED), None)
        assert toasts.titles == [] and try_vm.shares() == []
        pages._on_try_folder_chosen(_chooser_result(Gtk.DialogError.FAILED), None)
        assert toasts.titles == [strings.TRY_VM_SHARE_FAILED] and try_vm.shares() == []
    finally:
        app.window.close()


def test_a_chosen_folder_goes_to_the_rules_as_it_is(tmp_path, monkeypatch):
    app = make_app(tmp_path, monkeypatch, enabled=True)
    docs = tmp_path / "home" / "docs"
    docs.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    try:
        pages = app.window.migrate
        pages.show_try_first()
        pages._on_try_folder_chosen(_chooser_result(path=str(docs)), None)
        assert [s.path for s in try_vm.shares()] == [str(docs)]
    finally:
        app.window.close()


class _Switch:
    def __init__(self, active):
        self.active = active

    def get_active(self):
        return self.active
