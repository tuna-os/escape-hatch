#!/usr/bin/env python3
"""UI smoke run: walks all four steps of "Write a USB installer" against the
fake helper, then every page of "Move this computer to a new system" against the
fake host, and saves a PNG of the window at each one. Needs a display (CI:
xvfb-run + dbus-run-session).

    python3 tests/ui_smoke.py --out screenshots/

The app starts with `--target` (a link from iso.tunaos.org) and ends with
two more launches of the app that must forward their links to this instance.

Run inside the Flatpak to test the installed code instead of the checkout:
    flatpak run --filesystem=$PWD --env=PYTHONPATH=/app/share/tunaos-media-writer \
        --command=python3 org.tunaos.MediaWriter tests/ui_smoke.py --out $PWD/screenshots
"""

import argparse
import importlib.util
import os
import re
import subprocess
import sys
import threading
import tempfile
import time
from urllib.parse import quote

HERE = os.path.dirname(os.path.abspath(__file__))
# Appended, so an installed copy on PYTHONPATH wins over the checkout.
sys.path.append(os.path.dirname(HERE))

os.environ.setdefault("GSK_RENDERER", "cairo")
# The app keeps "a move did not finish" here; an earlier walk must not count.
os.environ["XDG_STATE_HOME"] = tempfile.mkdtemp(prefix="mw-smoke-state-")
# No stored answer about step counts, so the app asks.
os.environ["XDG_CONFIG_HOME"] = tempfile.mkdtemp(prefix="mw-smoke-config-")
os.environ["FAKE_HELPER_DELAY"] = "0.1"
os.environ["FAKE_HELPER_ISO_BYTES"] = str(8 * 1024 * 1024)
os.environ["FAKE_HELPER_DIR"] = tempfile.mkdtemp(prefix="mw-smoke-drives-")
os.environ.pop("FAKE_HELPER_FAIL", None)

import fake_host  # noqa: E402

_host_dir = tempfile.mkdtemp(prefix="mw-smoke-host-")
FAKE_HOST_INFO = fake_host.install(_host_dir)
FAKE_LOGO = (b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 40 40">'
             b'<circle cx="20" cy="20" r="18" fill="#3550ec"/></svg>')
os.environ["PATH"] = os.path.join(_host_dir, "bin") + os.pathsep + os.environ["PATH"]
for _name in ("BOOTC", "BOOTED", "PKEXEC", "SCAN", "REBASE", "REBOOT", "DELAY", "ROOT", "LOG"):
    os.environ.pop(f"FAKE_HOST_{_name}", None)

import tunaos_media_writer  # noqa: E402
from tunaos_media_writer import funnel, logos, strings  # noqa: E402
from tunaos_media_writer.app import Application  # noqa: E402
from tunaos_media_writer.flow import Part, Stage, Step  # noqa: E402
from tunaos_media_writer.host import Host  # noqa: E402
from tunaos_media_writer.migrate import MigrateStep, WayBack  # noqa: E402
from tunaos_media_writer.modes import Mode  # noqa: E402
from tunaos_media_writer.policy import Policy  # noqa: E402
from tunaos_media_writer.window import Gtk  # noqa: E402

from gi.repository import Gdk, GLib, Graphene  # noqa: E402

TIMEOUT = 60
LAUNCH_TARGET = "yellowfin:gnome:linux/amd64"  # the catalog default: step 1 looks as without a link
LINK_TARGET = "yellowfin:kde:linux/amd64"
_policy_gate = threading.Event()


def load_policy() -> Policy:
    """Empty, never the host's /etc, and held until the walk has looked at
    the window without it."""
    _policy_gate.wait(TIMEOUT)
    return Policy()


class FakeCounts(funnel.Funnel):
    """The real choice and rules; the names stay here, never on the network."""

    def __init__(self):
        super().__init__(os.path.join(os.environ["XDG_CONFIG_HOME"], "funnel"), "http://invalid.invalid/count")
        self.names = []

    def _request(self, name):
        self.names.append(name)


def launch_again(*args: str) -> subprocess.Popen:
    """A second `tunaos-media-writer ARGS`, as a browser opening a link does."""
    root = os.path.dirname(os.path.dirname(os.path.abspath(tunaos_media_writer.__file__)))
    env = dict(os.environ, PYTHONPATH=root)
    return subprocess.Popen([sys.executable, "-m", "tunaos_media_writer", *args], env=env)


def capture(window: Gtk.Window, path: str) -> None:
    # A frame can be mid-layout (e.g. right after a dialog is presented) and
    # snapshot to nothing; let the main loop run until it draws.
    context = GLib.MainContext.default()
    deadline = time.monotonic() + 5
    while True:
        width, height = window.get_width(), window.get_height()
        snapshot = Gtk.Snapshot()
        Gtk.WidgetPaintable.new(window).snapshot(snapshot, width, height)
        node = snapshot.to_node()
        if node is not None or time.monotonic() > deadline:
            break
        context.iteration(False)
        time.sleep(0.02)
    assert node is not None, f"window drew nothing for {path}"
    texture = window.get_native().get_renderer().render_texture(node, Graphene.Rect().init(0, 0, width, height))
    texture.save_to_png(path)
    print(f"screenshot {path} ({width}x{height})", flush=True)


def _request_failed(*_):
    raise GLib.Error.new_literal(Gtk.DialogError.quark(), "no", Gtk.DialogError.FAILED)


class FailingLauncher:
    """A Gtk.UriLauncher on a computer where no browser opens."""

    def __init__(self, **_):
        pass

    def launch(self, _parent, _cancellable, done):
        done(self, None)

    launch_finish = _request_failed


class FailingFileDialog:
    """A Gtk.FileDialog whose portal answers with an error."""

    def __init__(self, **_):
        pass

    def save(self, _parent, _cancellable, done):
        done(self, None)

    save_finish = _request_failed


def shown_label(widget, text: str) -> Gtk.Label | None:
    """The label on screen with this text, in this widget or inside it."""
    if isinstance(widget, Gtk.Label) and widget.get_mapped() and widget.get_label() == text:
        return widget
    child = widget.get_first_child()
    while child is not None:
        if found := shown_label(child, text):
            return found
        child = child.get_next_sibling()
    return None


def assert_icons_exist() -> None:
    """An icon that the theme does not have shows as a broken image."""
    source = os.path.join(os.path.dirname(tunaos_media_writer.__file__), "window.py")
    with open(source, encoding="utf-8") as fh:
        names = set(re.findall(r'"([a-z0-9-]+-symbolic)"', fh.read()))
    theme = Gtk.IconTheme.get_for_display(Gdk.Display.get_default())
    assert names and not [name for name in names if not theme.has_icon(name)], sorted(names)


def way_back_driver():
    """The driver of the real-host proof (bootc-migrate's app E2E, which a pull
    request does not run)."""
    path = os.path.join(HERE, "..", "..", "bootc-migrate", "tests", "app-way-back-driver.py")
    spec = importlib.util.spec_from_file_location("app_way_back_driver", path)
    driver = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(driver)
    return driver


def real_host_remove(app: Application):
    """The Remove of the real-host proof answers this dialog too: run it
    against the fake host."""
    driver = way_back_driver()
    win = app.window
    add_toast = win.toasts.add_toast  # the driver wraps it
    win.migrate.remove_dialog = None
    result: dict = {}
    yield from driver.scenario(app, "remove", tempfile.mkdtemp(prefix="mw-smoke-driver-"), result)
    win.toasts.add_toast = add_toast
    assert "ok" in result, result


def real_host_move(app: Application):
    """The move of the real-host proof answers every page up to the last one:
    run it against the fake host."""
    result: dict = {}
    for step in way_back_driver().move(app, tempfile.mkdtemp(prefix="mw-smoke-driver-"), result):
        yield step[0] if isinstance(step, tuple) else step  # the driver's longer time limits
    assert "ok" in result, result


def scenario(app: Application, out: str):
    assert_icons_exist()
    win = app.window
    flow = win.flow
    shot = lambda name: capture(win, os.path.join(out, name + ".png"))  # noqa: E731
    toasts = []
    shown = []
    add_toast = win.toasts.add_toast
    win.toasts.add_toast = lambda toast: (toasts.append(toast.get_title()), shown.append(toast), add_toast(toast))

    # The first start asks about step counts, and the default is no.
    yield lambda: win.funnel_dialog is not None and win.funnel_dialog.get_mapped()
    assert not app.counts.enabled and win.funnel_dialog.get_default_response() == "no"
    shot("0-funnel-question")
    win.funnel_dialog.close()
    yield lambda: not win.funnel_dialog.get_mapped()
    assert not app.counts.enabled and not app.counts.should_ask and not app.counts.names

    # Until the policy is here, neither choice of the start page takes a click.
    assert not flow.rules.loaded
    assert not any(row.get_sensitive() for row in win.mode_rows.values())
    _policy_gate.set()

    # Started with --target: the linked system is picked; step 2 waits for the user.
    yield lambda: flow.step is Step.DESTINATION
    assert flow.source.target_id == LAUNCH_TARGET and flow.destination is None, flow.source
    shot("0-link-destination")
    flow.back()

    # Step 1 lists the systems of Bootables, the suggested ones first.
    yield lambda: flow.step is Step.CHOOSE and flow.listings and win.listing_rows
    # Every system, whatever this computer's own processor is.
    tunaos = "tuna-os/yellowfin-gnome"
    assert [i for i, _row in win.listing_rows] == ["fake/known-os", "fake/arm-os", "fake/pc-os", "fake/other-os", tunaos]
    assert not win.desktop_flow.get_visible() and not win.choose_view.get_reveal_bottom_bars()
    assert win.this_computer.get_visible() and win.others_group.get_visible()
    shot("1-choose")
    scroll = win.choose_stack.get_visible_child().get_vadjustment()
    scroll.set_value(10000)
    yield None
    shot("1-choose-end")
    scroll.set_value(0)
    win.search_entry.set_text("kde other")
    yield lambda: [i for i, _row in win.listing_rows] == ["fake/other-os"]
    assert not win.this_computer.get_visible() and not win.others_group.get_visible()
    shot("1-list-filtered")
    win.search_entry.set_text("")
    win.desktop_drop.set_selected(win._filter_ids.index("kde"))
    yield lambda: [i for i, _row in win.listing_rows] == ["fake/known-os-kde", "fake/other-os"]
    win.desktop_drop.set_selected(0)
    yield lambda: win.listing_rows[0][0] == "fake/known-os"
    # One system: nothing is checked or chosen until Continue.
    win.listing_rows[0][1].emit("activated")
    yield lambda: win.nav.get_visible_page().get_tag() == "system"
    assert flow.selected_listing == "fake/known-os" and flow.source.target_id == LAUNCH_TARGET
    assert win.version_row.get_visible() and win.system_continue.get_visible()
    shot("1-system")
    scroll = win.nav.get_visible_page().get_child().get_content().get_vadjustment()
    scroll.set_value(10000)
    yield None
    shot("1-system-end")
    scroll.set_value(0)
    # The stick can be for another kind of computer than this one.
    assert win.platform_row.get_visible() and not win.fact_rows["platform"].get_visible()
    assert flow.platform_of(flow.listed) == "linux/amd64" and win.platform_row.get_selected() == 0
    win.platform_row.set_selected(1)
    yield lambda: flow.platform_of(flow.listed) == "linux/arm64"
    shot("1-system-arm")
    win.version_row.set_selected(1)
    yield lambda: flow.selected_listing == "fake/known-os-kde" and win.variant_note.get_visible()
    assert flow.platform_of(flow.listed) == "linux/arm64"  # this version has that build too
    win.nav.pop()
    yield lambda: win.nav.get_visible_page().get_tag() == "choose" and not flow.selected_listing
    # A TunaOS image goes on as its catalog target, and Back returns to the page.
    win.listing_rows[-1][1].emit("activated")
    yield lambda: win.nav.get_visible_page().get_tag() == "system"
    assert not win.platform_row.get_visible() and win.fact_rows["platform"].get_visible()
    win.system_continue.emit("clicked")
    yield lambda: flow.step is Step.DESTINATION and flow.source.page == tunaos
    assert flow.source.target_id == "yellowfin:gnome:linux/amd64"
    assert strings.TRY_ONLY not in win.drives_group.get_description()
    win.nav.pop()
    yield lambda: win.nav.get_visible_page().get_tag() == "system"
    win.nav.pop()
    yield lambda: win.nav.get_visible_page().get_tag() == "choose"

    # Without a list (offline, an older helper) step 1 has the desktop cards.
    flow.listings_loaded(())
    yield lambda: win.desktop_flow.get_visible()
    assert win.selected_desktop() == "gnome", win.selected_desktop()
    shot("1-cards")
    assert win.lookup_action("open-request") is not None  # "Open a File From iso.tunaos.org…" in the menu
    # The catalog default's base is preselected; a different desktop keeps the
    # chosen base when that base offers it. Bases differ per architecture
    # (no AlmaLinux Kitten on arm64), so the expectations come from the catalog.
    catalog = flow.catalog
    selected_base = lambda: win.selected_target().base  # noqa: E731
    select_base = lambda base: win.base_row.set_selected(win._base_ids.index(base))  # noqa: E731
    default_base = catalog.default_base_for("gnome", win.platform)
    assert selected_base() == default_base, (selected_base(), default_base)
    kde_bases = {b.id for b in catalog.bases_for("kde", win.platform)}
    other = next((b.id for b in catalog.bases_for("gnome", win.platform)
                  if b.id in kde_bases and b.id != default_base), None)
    if other is not None:
        select_base(other)
        win.select_desktop("kde")
        assert selected_base() == other, selected_base()
        win.select_desktop("gnome")
    select_base(default_base)

    # Untested images are listed with a label, and step 2 and the erase question repeat it.
    assert win.base_row.get_subtitle() and not win.selected_target().untested
    win.select_desktop("xfce")
    index = win.base_row.get_selected()
    assert win.selected_target().untested
    assert strings.NOT_TESTED.lower() in win.base_row.get_model().get_string(index).lower()
    assert win.base_row.get_subtitle() == GLib.markup_escape_text(win.selected_target().note)
    yield None
    shot("1-cards-untested")
    win.continue_button.emit("clicked")
    yield lambda: flow.step is Step.DESTINATION and win.controller.drives
    assert strings.ERASE_UNTESTED in win.drives_group.get_description()
    shot("2-destination-untested")
    win.confirm_erase(win.controller.drives[0])
    assert strings.ERASE_UNTESTED in win.confirm_dialog.get_body()
    yield None
    shot("2-confirm-erase-untested")
    win.confirm_dialog.force_close()
    flow.back()
    yield lambda: flow.step is Step.CHOOSE
    win.select_desktop("gnome")
    select_base(default_base)
    win.continue_button.emit("clicked")

    yield lambda: flow.step is Step.DESTINATION and win.controller.drives
    subtitle = win.destination_title.get_subtitle()
    assert subtitle == f"TunaOS GNOME · based on {catalog.base(default_base).label}", subtitle
    shot("2-destination")
    win.confirm_erase(win.controller.drives[0])
    yield None
    shot("2-confirm-erase")
    dialog = win.confirm_dialog
    dialog.emit("response", "erase")
    dialog.force_close()

    yield lambda: flow.stage is Stage.DOWNLOADING and (flow.fraction or 0) > 0.3
    shot("3-progress-downloading")

    yield lambda: flow.stage is Stage.BUILDING and (flow.fraction or 0) > 0.3
    shot("3-progress-building")
    win.close()  # asks first while working
    yield None
    shot("3-quit-confirm")
    win.quit_dialog.emit("response", "keep")
    win.quit_dialog.force_close()
    assert flow.step is Step.PROGRESS
    yield lambda: flow.stage is Stage.WRITING and (flow.fraction or 0) > 0.3
    shot("3-progress-writing")
    yield lambda: flow.step is Step.DONE
    assert flow.result.verified
    shot("4-done-usb")

    # Error paths. Not enough space: the page names both amounts.
    os.environ["FAKE_HELPER_FAIL"] = "build:storage"
    flow.start_over()
    win.select_desktop("kde")
    win.continue_button.emit("clicked")
    yield lambda: flow.step is Step.DESTINATION
    iso = os.path.join(tempfile.mkdtemp(prefix="mw-smoke-out-"), "tunaos.iso")
    win.save_to(iso)
    yield lambda: flow.step is Step.ERROR
    assert flow.error.kind == "storage" and flow.error.required_bytes > 0, flow.error
    shot("5-error-storage")
    flow.retry()
    yield lambda: flow.step is Step.DESTINATION

    # The published image does not fit yet: choosing a different system
    # is the main way on.
    os.environ["FAKE_HELPER_FAIL"] = "build:image-mismatch"
    win.save_to(iso)
    yield lambda: flow.step is Step.ERROR
    assert win.choose_another_button.get_visible()
    shot("5-error-image-mismatch")
    win.choose_another_button.emit("clicked")
    yield lambda: flow.step is Step.CHOOSE

    # The build fails with a network error.
    os.environ["FAKE_HELPER_FAIL"] = "build:network"
    win.continue_button.emit("clicked")
    yield lambda: flow.step is Step.DESTINATION
    win.save_to(iso)
    yield lambda: flow.step is Step.ERROR
    assert not win.choose_another_button.get_visible()
    shot("5-error")
    win.show_details()
    yield None
    shot("5-error-details")
    win.show_report(win.controller.details)  # what "Make a Report" does
    yield None
    shot("5-error-report")
    win.report_dialog.force_close()
    win.details_dialog.force_close()

    # "Try again" then save the ISO file only.
    del os.environ["FAKE_HELPER_FAIL"]
    flow.retry()
    yield lambda: flow.step is Step.DESTINATION
    win.save_to(iso)
    yield lambda: flow.step is Step.DONE
    assert os.path.getsize(iso) == 8 * 1024 * 1024
    shot("4-done-file")

    # A second launch with a link forwards it to this instance (GApplication
    # uniqueness) and exits; this window shows the linked system on step 2.
    second = launch_again(f"tunaos-media-writer://build?target={quote(LINK_TARGET, safe='')}")
    yield lambda: second.poll() is not None and flow.step is Step.DESTINATION
    assert second.returncode == 0, second.returncode
    assert flow.source.target_id == LINK_TARGET and flow.destination is None, flow.source
    if win.platform == "linux/amd64":  # step 1 offers it, so it is selected there too
        assert win.selected_desktop() == "kde", win.selected_desktop()
    shot("6-link-forwarded")

    # Unknown target and a malformed link: a visible notice, nothing selected.
    second = launch_again("--target", "yellowfin:no-such-desktop:linux/amd64")
    yield lambda: second.poll() is not None and strings.LINK_UNKNOWN_TARGET in toasts
    third = launch_again("https://iso.tunaos.org/?image=yellowfin")
    yield lambda: third.poll() is not None and strings.LINK_INVALID in toasts
    assert flow.step is Step.DESTINATION and flow.source.target_id == LINK_TARGET
    shot("6-link-rejected")
    for toast in shown:  # keep them off the next pages' screenshots
        toast.dismiss()

    # A Bootables link opens the system's page. Continue checks the listing
    # and the image signature, then step 2 names who signed it and waits.
    win.controller.load_listings()
    yield lambda: flow.listings
    second = launch_again(f"tunaos-media-writer://build?bootables={quote('fake/known-os', safe='')}")
    yield lambda: second.poll() is not None and flow.selected_listing == "fake/known-os"
    assert flow.step is Step.CHOOSE and flow.source is None and win.controller._bootables_check is None
    yield lambda: win.nav.get_visible_page().get_tag() == "system"
    shot("6-bootables-page")
    win.system_continue.emit("clicked")
    assert flow.checking_listing and not win.system_continue.get_visible()
    yield lambda: flow.step is Step.DESTINATION and flow.source.bootables
    # The page picks Intel or AMD on every computer, also on an ARM one, and
    # the helper adds the installer for those.
    medium = strings.INSTALLER_TEXT
    assert flow.source.bootables == "fake/known-os" and flow.destination is None, flow.source
    about = win.drives_group.get_description()
    assert strings.BOOTABLES_IMAGE.format(signer="fake/known-os") in about and strings.TRY_ONLY not in about, about
    assert win.save_row.get_title() == medium.save
    shot("6-bootables-link")
    # A listing that the helper refuses: a visible notice, nothing selected.
    third = launch_again("tunaos-media-writer://build?bootables=fake%2Funknown-os")
    yield lambda: third.poll() is not None and any("fake/unknown-os" in title for title in toasts)
    assert flow.source.bootables == "fake/known-os"
    for toast in shown:
        toast.dismiss()

    # An image that the user types, with the repository that signed it.
    assert not win.lookup_action("own-image").get_enabled()  # step 1 only
    flow.back()  # to the system's page, then to the list
    yield lambda: flow.step is Step.CHOOSE and win.nav.get_visible_page().get_tag() == "system"
    win.nav.pop()
    yield lambda: win.nav.get_visible_page().get_tag() == "choose"
    win.lookup_action("own-image").activate(None)
    yield lambda: win.image_dialog is not None
    win.image_row.set_text("quay.io/fake/own-os")
    assert win.signer_row.get_text() == ""  # quay.io does not say who built it
    win.image_row.set_text("ghcr.io/fake/own-os")
    assert win.signer_row.get_text() == "fake/own-os"
    yield None
    shot("6-own-image")
    # Another repository: the helper refuses, and the dialog says why.
    win.signer_row.set_text("someone/else")
    win.image_row.set_text("ghcr.io/fake/own-os:latest")
    assert win.signer_row.get_text() == "someone/else"  # what the user typed stays
    win.image_check_button.emit("clicked")
    assert not win.image_check_button.get_sensitive()
    assert win.image_message.get_label() == strings.IMAGE_CHECKING
    yield lambda: win.image_check_button.get_sensitive()
    assert "someone/else" in win.image_message.get_label() and flow.step is Step.CHOOSE
    yield None
    shot("6-own-image-refused")
    # Closing the dialog stops its check.
    win.image_check_button.emit("clicked")
    win.image_dialog.close()
    yield lambda: win.image_dialog is None
    assert flow.step is Step.CHOOSE and win.controller._bootables_check is None
    win.show_own_image()
    win.image_row.set_text("ghcr.io/fake/own-os")
    win.image_check_button.emit("clicked")
    yield lambda: flow.step is Step.DESTINATION and win._drive_rows
    assert win.image_dialog is None and flow.source.image == "ghcr.io/fake/own-os:latest", flow.source
    about = win.drives_group.get_description()
    # The app names no platform for a typed image, so it is an Intel or AMD
    # stick with the installer on every computer.
    assert strings.BOOTABLES_IMAGE.format(signer="fake/own-os") in about and strings.TRY_ONLY not in about, about
    assert win.save_row.get_title() == strings.INSTALLER_TEXT.save
    yield None
    shot("6-own-image-destination")
    win.confirm_erase(win.controller.drives[0])
    assert strings.ERASE_BOOTABLES.format(signer="fake/own-os") in win.confirm_dialog.get_body()
    assert strings.TRY_ONLY not in win.confirm_dialog.get_body()
    yield None
    shot("6-own-image-erase")
    win.confirm_dialog.force_close()
    # The tag moved after the check: nothing is kept, and step 1 is the way on.
    os.environ["FAKE_HELPER_DIGEST"] = "sha256:" + "0" * 64
    win.save_to(iso + ".own")
    yield lambda: flow.step is Step.ERROR
    del os.environ["FAKE_HELPER_DIGEST"]
    assert flow.error.kind == "image-changed" and not os.path.exists(iso + ".own"), flow.error
    assert win.choose_another_button.get_visible() and not win.retry_button.get_visible()
    shot("6-own-image-changed")
    win.choose_another_button.emit("clicked")
    # The same image to a file: every page of the job calls it an installer.
    yield lambda: flow.step is Step.CHOOSE
    win.show_own_image()
    win.image_row.set_text("ghcr.io/fake/own-os")
    win.image_check_button.emit("clicked")
    yield lambda: flow.step is Step.DESTINATION
    win.save_to(iso + ".own")
    yield lambda: flow.stage is Stage.BUILDING
    assert win.stage_label.get_label() == strings.INSTALLER_TEXT.building
    yield lambda: flow.step is Step.DONE
    assert win.done_status.get_title() == strings.INSTALLER_TEXT.done_file
    assert strings.TRY_ONLY not in win.done_status.get_description() and not win.docs_link.get_visible()
    shot("6-own-image-done")
    flow.start_over()

    # A system that is not a bootc image: picked from the list on step 1.
    yield lambda: flow.step is Step.CHOOSE
    win.show_systems()
    yield lambda: win.system_rows
    assert [row.get_title() for row in win.system_rows] == ["Fake Core Desktop", "Large OS"]
    yield None
    shot("6-systems")
    win.system_rows[1].emit("activated")
    yield lambda: flow.step is Step.DESTINATION and win._drive_rows
    # Its installer does not fit the stick: say so before the download.
    assert flow.source.system.id == "large-os" and not win._drive_rows[0].get_sensitive()
    yield None
    shot("6-system-stick-too-small")
    # The same from a link.
    second = launch_again("tunaos-media-writer://build?system=fake-core")
    yield lambda: second.poll() is not None and flow.source.system.id == "fake-core"
    assert win._drive_rows[0].get_sensitive() and flow.destination is None
    for toast in shown:
        toast.dismiss()
    shot("6-system-link")
    win.confirm_erase(win.controller.drives[0])
    dialog = win.confirm_dialog
    dialog.emit("response", "erase")
    dialog.force_close()
    yield lambda: flow.stage is Stage.DOWNLOADING and (flow.fraction or 0) > 0.3
    assert not win.part_items[Part.BUILD].get_visible()
    shot("6-system-downloading")
    yield lambda: flow.step is Step.DONE
    assert flow.result.verified and not win.docs_link.get_visible()
    shot("6-system-done")
    flow.start_over()

    # Move this computer to a new system, on the fake host. Not a bootc system:
    # the way out is the USB installer.
    migrate = win.migrate
    # No PCI devices: the pictures must not depend on this computer's card.
    migrate.controller.host = Host(flatpak_info=FAKE_HOST_INFO, pci_devices=os.path.join(_host_dir, "no-pci"))
    # A logo of our own: the test needs no network. The first list has none.
    offline = True

    fake_png = logos.texture("logo.svg", FAKE_LOGO).save_to_png_bytes().get_data()

    def fetch(link: str) -> bytes:
        if offline:
            raise OSError("offline")
        return fake_png if link.endswith(".png") else FAKE_LOGO

    migrate.logos.fetch = fetch
    migrate.logos._folder = os.path.join(_host_dir, "logos")
    os.environ["FAKE_HOST_BOOTC"] = "missing"
    win.modes.set(Mode.START)
    yield None
    assert win.funnel_row.get_visible() and not win.funnel_row.get_active()
    shot("7-start")
    win.funnel_row.set_active(True)
    assert app.counts.enabled
    win.funnel_row.set_active(False)
    assert not app.counts.enabled
    win.mode_rows[Mode.MIGRATE].emit("activated")
    yield lambda: migrate.flow.step is MigrateStep.UNAVAILABLE
    assert migrate.flow.unavailable_message == strings.MIGRATE_NOT_BOOTC
    shot("7-migrate-unavailable")
    migrate.write_instead_button.emit("clicked")
    yield lambda: win.mode_stack.get_visible_child_name() == Mode.WRITE.value

    # A bootc host (Bluefin Classic): Bluefin Classic itself is not offered.
    del os.environ["FAKE_HOST_BOOTC"]
    win.modes.set(Mode.MIGRATE)
    migrate.controller.probe()
    yield lambda: migrate.flow.step is MigrateStep.CHOOSE
    # The helper's listings come on their own time; the fake one has a preview.
    yield lambda: not migrate.controller.fetching_listings
    assert [o.id for o in migrate.flow.visible_offers if o.preview] == ["aurora"]
    images = [o.image_ref for o in migrate.flow.visible_offers]
    assert fake_host.DEFAULT_BOOTED not in images and images, images
    # Desktop first for TunaOS images, the product name for any other.
    titles = [row.get_title() for row in migrate.offer_rows]
    assert titles == [GLib.markup_escape_text(o.title) for o in migrate.flow.visible_offers], titles
    assert migrate.offers_group.get_visible()
    assert any(title.startswith("TunaOS GNOME") for title in titles) and "Bluefin" in titles, titles
    # Letters while no logo loads, then the logos.
    assert len(migrate._offer_logos) == len(titles)
    yield lambda: not migrate.logos._waiting
    assert {tile.get_visible_child_name() for tile in migrate._offer_logos} == {"letter"}
    offline = False
    migrate._rendered_offers = None  # fill the list again
    migrate.flow._changed()
    yield lambda: {tile.get_visible_child_name() for tile in migrate._offer_logos} == {"logo"}
    assert migrate._brand == ""  # nothing is picked
    shot("7-migrate-choose")
    # The end of the list leads to the systems for a different computer.
    scroll = migrate.start_stack.get_visible_child().get_vadjustment()
    scroll.set_value(10000)
    yield None
    shot("7-migrate-choose-end")
    scroll.set_value(0)
    yield None
    # After a package host switched: go back, or remove the old system.
    assert not migrate.go_back_group.get_visible()
    migrate.flow.way_back_to = WayBack("Ubuntu 24.04 LTS")
    migrate.flow._changed()  # re-render the choose page
    assert migrate.go_back_group.get_visible()
    assert migrate.go_back_row.get_title() == GLib.markup_escape_text(migrate.flow.go_back_title)
    assert migrate.remove_row.get_title() == GLib.markup_escape_text(migrate.flow.remove_title)
    assert migrate.go_back_row.get_title() == GLib.markup_escape_text(strings.GO_BACK)
    assert migrate.remove_row.get_title() == GLib.markup_escape_text(strings.REMOVE_OLD_SYSTEM)
    # The opening page offers the same two rows, in the same order.
    start_group, start_go_back, start_remove, _spinner = win.start_way_back
    assert start_group.get_visible() and start_go_back.get_title() == migrate.go_back_row.get_title()
    assert start_remove.get_visible() and start_remove.get_title() == migrate.remove_row.get_title()
    # Where the flow does not take the way back (a dismissed password prompt),
    # neither page offers it, and the confirmations do nothing.
    migrate.flow.step = MigrateStep.UNAVAILABLE
    migrate.flow._changed()
    assert not start_group.get_visible() and not migrate.go_back_group.get_visible()
    dialog = getattr(migrate, "go_back_dialog", None)
    migrate.confirm_remove()
    migrate.confirm_go_back()
    assert not migrate.flow.planning_removal and getattr(migrate, "go_back_dialog", None) is dialog
    migrate.flow.step = MigrateStep.CHOOSE
    migrate.flow._changed()
    assert start_group.get_visible() and migrate.go_back_group.get_visible()
    # While the old system is planned, changed or probed, nothing leads away.
    for field in ("planning_removal", "probing"):
        setattr(migrate.flow, field, True)
        migrate.flow._changed()
        assert not migrate.back_to_start_button.get_sensitive()
        assert not win.start_way_back[1].get_sensitive() and not migrate.go_back_row.get_sensitive()
        if field == "planning_removal":
            assert not migrate.other_computer_row.get_sensitive() and not win.move_row.get_sensitive()
            assert migrate.offer_rows and not any(row.get_sensitive() for row in migrate.offer_rows)
        setattr(migrate.flow, field, False)
        migrate.flow._changed()
    assert migrate.back_to_start_button.get_sensitive() and all(row.get_sensitive() for row in migrate.offer_rows)
    shot("7-migrate-way-back")
    # Remove reads the plan of the tool first; the button waits for two answers.
    os.environ["FAKE_HOST_WAY_BACK"] = "named"
    migrate.remove_dialog = None
    migrate.remove_row.emit("activated")
    assert migrate.remove_spinner.get_visible() and not migrate.go_back_row.get_sensitive()
    yield lambda: migrate.remove_dialog is not None
    dialog = migrate.remove_dialog
    accept, have, skip = migrate.remove_checks
    assert dialog.get_default_response() == dialog.get_close_response() == "cancel"
    for check in (accept, have):
        assert not dialog.get_response_enabled("remove")
        check.set_active(True)
    assert dialog.get_response_enabled("remove")
    accept.set_active(False)
    skip.set_active(True)
    assert not dialog.get_response_enabled("remove")
    skip.set_active(False)
    yield None
    shot("7-migrate-remove")
    dialog.close()
    os.environ["FAKE_HOST_PLAN"] = "refused"
    migrate.remove_dialog = None
    yield None
    migrate.remove_row.emit("activated")
    yield lambda: migrate.remove_dialog is not None
    assert not migrate.remove_dialog.has_response("remove")
    yield None
    shot("7-migrate-remove-refused")
    migrate.remove_dialog.close()
    del os.environ["FAKE_HOST_PLAN"]
    yield None
    yield from real_host_remove(app)
    del os.environ["FAKE_HOST_WAY_BACK"]
    migrate.flow.way_back_to = None
    migrate.flow._changed()
    assert not win.start_way_back[0].get_visible()
    # An NVIDIA card (RTX 4090): Ohio, which has no driver for it, says so in
    # the list and again on the review page.
    ohio = [o.id for o in migrate.flow.visible_offers].index("ohio")
    before = migrate.offer_rows[ohio].get_subtitle()
    migrate.flow.nvidia_gpus = (0x2684,)
    migrate.flow._changed()
    ohio = [o.id for o in migrate.flow.visible_offers].index("ohio")
    assert migrate.offer_rows[ohio].get_subtitle() != before
    migrate.offer_rows[ohio].emit("activated")
    yield lambda: migrate.flow.step is MigrateStep.REVIEW
    assert migrate.gpu_row.get_visible() and migrate.gpu_row.get_subtitle()
    assert migrate.review_continue.get_sensitive()  # a warning, not a refusal
    shot("7-migrate-nvidia")
    migrate.nav.pop()
    yield lambda: migrate.flow.step is MigrateStep.CHOOSE
    migrate.flow.nvidia_gpus = ()
    migrate.flow._changed()
    dakota = [o.id for o in migrate.flow.visible_offers].index("dakota")

    # A refusal that also has lost hardware still says why it is refused.
    os.environ["FAKE_HOST_SCAN"] = "no"
    os.environ["FAKE_HOST_CHANGES"] = "hardware"
    migrate.offer_rows[dakota].emit("activated")
    yield lambda: migrate.flow.step is MigrateStep.REVIEW
    assert not migrate.review_continue.get_sensitive()
    assert migrate.flow.scan.hardware and migrate.flow.plan.ok
    assert migrate.verdict_row.get_title() == strings.MIGRATE_INCOMPATIBLE
    assert migrate.flow.scan.reasons[0] in migrate.verdict_row.get_subtitle()
    assert not migrate.hardware_group.get_visible()
    # The picked system's logo and colour, until the user goes back.
    assert migrate.picked_logos[0].get_visible_child_name() == "logo"
    assert migrate._brand
    shot("7-migrate-incompatible")
    # The way on: a USB stick. Dakota has no target in this catalog: step 1.
    assert migrate.review_usb_button.get_visible()
    migrate.review_usb_button.emit("clicked")
    yield lambda: flow.step is Step.CHOOSE and win.mode_stack.get_visible_child_name() == Mode.WRITE.value
    win.modes.set(Mode.MIGRATE)
    yield None
    migrate.nav.pop()
    yield lambda: migrate.flow.step is MigrateStep.CHOOSE
    del os.environ["FAKE_HOST_SCAN"], os.environ["FAKE_HOST_CHANGES"]
    assert migrate._brand == ""

    # Another desktop on another base, and a device without a driver: the
    # review explains it, and waits until the user accepts the lost hardware.
    os.environ["FAKE_HOST_CHANGES"] = "base,desktop,hardware"
    os.environ["FAKE_HOST_DELAY"] = "0.4"
    migrate.controller.open_link("aurora", "keep")
    assert migrate.linked_group.get_visible()
    shot("7-migrate-link")
    linked = migrate.flow.visible_offers.index(migrate.flow.linked_offer)
    migrate.offer_rows[linked].emit("activated")
    yield lambda: migrate.flow.scan_percent == 50
    assert migrate.checking_bar.get_visible()
    shot("7-migrate-checking")
    yield lambda: migrate.flow.step is MigrateStep.REVIEW
    del os.environ["FAKE_HOST_DELAY"]
    assert migrate.desktop_row.get_visible() and migrate.reset_row.get_visible() and migrate.base_row.get_visible()
    assert not migrate.review_continue.get_sensitive()
    migrate.hardware_accept.set_active(True)
    assert migrate.review_continue.get_sensitive()
    migrate.reset_row.set_active(True)
    assert "--de-migrate" in migrate.flow.move_flags
    shot("7-migrate-differences")
    migrate.review_stack.get_visible_child().get_vadjustment().set_value(10000)
    yield None
    shot("7-migrate-differences-end")
    migrate.nav.pop()
    yield lambda: migrate.flow.step is MigrateStep.CHOOSE
    del os.environ["FAKE_HOST_CHANGES"]
    migrate.flow.clear_link()
    migrate.flow._changed()
    assert not migrate.linked_group.get_visible()
    # A link puts the one proven system of a bootc host on top: no empty
    # heading stays below it.
    migrate.controller.open_link("dakota", "keep")
    assert migrate.linked_group.get_visible() and not migrate.offers_group.get_visible()
    migrate.flow.clear_link()
    migrate.flow._changed()
    assert migrate.offers_group.get_visible()

    def to_confirm():
        migrate.offer_rows[dakota].emit("activated")
        yield lambda: migrate.flow.step is MigrateStep.REVIEW
        assert migrate.review_continue.get_sensitive()
        migrate.review_continue.emit("clicked")
        yield lambda: migrate.flow.step is MigrateStep.CONFIRM
        assert not migrate.start_button.get_sensitive()
        migrate.confirm_entry.set_text("Bluefin")
        # Neither choice is made for the person, and the word alone is not enough.
        assert not migrate.backup_have.get_active() and not migrate.backup_waive.get_active()
        assert not migrate.start_button.get_sensitive()
        migrate.backup_have.set_active(True)
        assert migrate.backup_where.get_visible() and migrate.backup_opened.get_visible()
        assert not migrate.start_button.get_sensitive()
        migrate.backup_where.set_text("USB drive")
        assert not migrate.start_button.get_sensitive()
        migrate.backup_opened.set_active(True)
        assert migrate.start_button.get_sensitive()
        migrate.backup_waive.set_active(True)
        assert not migrate.backup_where.get_visible() and migrate.start_button.get_sensitive()

    migrate.offer_rows[dakota].emit("activated")
    yield lambda: migrate.flow.step is MigrateStep.REVIEW
    assert not migrate.gpu_row.get_visible()
    assert migrate.computer_group.get_visible() and not migrate.unread_row.get_visible()
    # The fake host has no LUKS, so nothing shows as kept; Continue is open.
    assert migrate.keep_group.get_visible() and not migrate.keep_rows["carried"].get_visible()
    assert migrate.keep_rows["unproven"].get_visible() and migrate.review_continue.get_sensitive()
    assert not migrate.warning_row.get_visible() and not migrate.refusal_row.get_visible()
    shot("7-migrate-review")
    migrate.technical.set_expanded(True)
    yield None
    shot("7-migrate-review-details")
    migrate.nav.pop()
    yield lambda: migrate.flow.step is MigrateStep.CHOOSE
    migrate.offer_rows[dakota].emit("activated")
    yield lambda: migrate.flow.step is MigrateStep.REVIEW
    migrate.review_continue.emit("clicked")
    yield lambda: migrate.flow.step is MigrateStep.CONFIRM
    assert not migrate.start_button.get_sensitive()
    scroll = migrate.start_button.get_ancestor(Gtk.ScrolledWindow).get_vadjustment()
    scroll.set_value(10000)  # the choices and the start button
    yield None
    shot("7-migrate-confirm-unanswered")
    migrate.confirm_entry.set_text("Bluefin")
    migrate.backup_waive.set_active(True)
    assert migrate.start_button.get_sensitive()
    scroll.set_value(10000)
    yield None
    shot("7-migrate-confirm-waived")
    migrate.nav.pop()
    yield lambda: migrate.flow.step is MigrateStep.REVIEW
    migrate.nav.pop()
    yield lambda: migrate.flow.step is MigrateStep.CHOOSE
    # The computer check: warnings and unread values do not block, a refusal
    # does, and a check that cannot be read only says so.
    for mode in ("warning", "refused", "failed"):
        os.environ["FAKE_HOST_PREFLIGHT"] = mode
        migrate.offer_rows[dakota].emit("activated")
        yield lambda: migrate.flow.step is MigrateStep.REVIEW
        assert migrate.review_continue.get_sensitive() is (mode != "refused")
        assert migrate.warning_row.get_visible() is (mode == "warning")
        assert migrate.refusal_row.get_visible() is (mode == "refused")
        assert migrate.unread_row.get_visible() is (mode == "failed")
        assert migrate.summary_group.get_visible() is (mode != "refused")
        assert migrate.summary_group.get_description() == strings.SWITCH_MODE_TEXT["keep"][0]
        assert migrate.keep_group.get_visible() is (mode != "refused")
        shot(f"7-migrate-computer-{mode}")
        migrate.review_stack.get_visible_child().get_vadjustment().set_value(220)
        yield None
        shot(f"7-migrate-computer-{mode}-rows")
        migrate.nav.pop()
        yield lambda: migrate.flow.step is MigrateStep.CHOOSE
    del os.environ["FAKE_HOST_PREFLIGHT"]
    yield from to_confirm()
    shot("7-migrate-confirm")
    assert migrate.sheet_button.get_mapped() and migrate.sheet_button.get_sensitive()

    # A failure before anything is installed: the old system still starts. It
    # comes first: the app remembers a later one.
    os.environ["FAKE_HOST_REBASE"] = "unsigned"
    migrate.start_button.emit("clicked")
    yield lambda: migrate.flow.step is MigrateStep.FAILED
    assert strings.MIGRATE_OLD_SYSTEM_STARTS in migrate.flow.failure_text[1]
    shot("7-migrate-failed-unchanged")
    del os.environ["FAKE_HOST_REBASE"]
    migrate.controller.back()
    yield lambda: migrate.flow.step is MigrateStep.CHOOSE

    yield from to_confirm()
    os.environ["FAKE_HOST_REBASE"] = "fail"
    migrate.start_button.emit("clicked")
    yield lambda: migrate.flow.step is MigrateStep.FAILED
    assert migrate.flow.error.endswith("No space left on device (os error 28)")
    assert migrate.failed_retry.get_visible()
    assert strings.MIGRATE_OLD_SYSTEM_UNSURE in migrate.flow.failure_text[1]
    shot("7-migrate-failed")
    assert migrate.help_button.get_mapped()
    migrate.help_button.emit("clicked")
    yield lambda: migrate.help_dialog is not None and migrate.help_open.get_mapped()
    assert migrate.help_save.get_mapped()
    shot("7-migrate-help")
    # A failed request says so on the dialog, not in the window under it.
    real = Gtk.UriLauncher, Gtk.FileDialog
    Gtk.UriLauncher, Gtk.FileDialog = FailingLauncher, FailingFileDialog
    try:
        for button, message in ((migrate.help_open, strings.HELP_OPEN_FAILED),
                                (migrate.help_save, strings.HELP_SAVE_FAILED)):
            button.emit("clicked")
            yield lambda message=message: shown_label(migrate.help_dialog, message)
            shot("7-migrate-help-open-failed" if button is migrate.help_open else "7-migrate-help-save-failed")
            assert message not in toasts
            assert not shown_label(migrate.help_dialog, message).get_layout().is_ellipsized(), message
            migrate.help_toasts.dismiss_all()
            yield lambda message=message: not shown_label(migrate.help_dialog, message)
    finally:
        Gtk.UriLauncher, Gtk.FileDialog = real
    # The report of this failed move, from inside Get Help.
    migrate.help_report.emit("clicked")
    yield lambda: win.report_dialog is not None and win.report_dialog.get_mapped()
    shot("7-migrate-help-report")
    Gtk.FileDialog = FailingFileDialog
    try:
        win._choose_report_path("", win.report_toasts)
        yield lambda: shown_label(win.report_dialog, strings.REPORT_SAVE_FAILED)
        shot("7-migrate-help-report-save-failed")
        assert strings.REPORT_SAVE_FAILED not in toasts
    finally:
        Gtk.FileDialog = real[1]
    win.report_dialog.force_close()
    migrate.help_dialog.force_close()
    yield None
    del os.environ["FAKE_HOST_REBASE"]
    migrate.controller.back()
    yield lambda: migrate.flow.step is MigrateStep.CHOOSE

    yield from to_confirm()
    os.environ["FAKE_HOST_DELAY"] = "0.5"
    migrate.start_button.emit("clicked")
    yield lambda: len(migrate.flow.log) >= 3
    shot("7-migrate-running")
    migrate.log_expander.set_expanded(True)
    yield None
    shot("7-migrate-running-details")
    win.close()  # asks first while migrating
    yield None
    shot("7-migrate-quit-confirm")
    win.quit_dialog.emit("response", "keep")
    win.quit_dialog.force_close()
    yield lambda: migrate.flow.step is MigrateStep.DONE
    del os.environ["FAKE_HOST_DELAY"]
    assert migrate.restart_later_button.get_visible()
    shot("7-migrate-done")

    migrate.flow.step = MigrateStep.PROBING  # the fake run is over: a new host
    migrate.controller.open_link("dakota", "keep")
    migrate.flow.probed("ghcr.io/ublue-os/bluefin:stable", migrate.controller._load_offers())
    yield from real_host_move(app)

    # A package host and a link to a system that only a USB stick can
    # install there: the page says why, and the button never starts a job.
    migrate.flow.step = MigrateStep.PROBING  # the fake run is over: a new host
    migrate.flow.set_link("dakota")
    migrate.flow.probed(None, migrate.controller._load_offers(), package_host=True)
    assert migrate.usb_only_group.get_visible()
    for toast in shown:
        toast.dismiss()
    yield None
    shot("8-migrate-usb-only")
    migrate.usb_only_button.emit("clicked")
    yield lambda: win.mode_stack.get_visible_child_name() == Mode.WRITE.value
    assert flow.step is Step.CHOOSE and flow.destination is None, flow.step
    win.make_usb("ghcr.io/tuna-os/yellowfin:kde")  # an image that has a target
    yield lambda: flow.step is Step.DESTINATION
    assert flow.source.target_id.startswith("yellowfin:kde:") and flow.destination is None, flow.source
    shot("8-usb-preselected")
    app.quit()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    out = os.path.abspath(args.out)
    os.makedirs(out, exist_ok=True)
    print(f"testing {tunaos_media_writer.__file__}", flush=True)

    app = Application(load_policy=load_policy, counts=FakeCounts())
    state = {"steps": None, "wait": None, "since": 0.0, "deadline": 0.0, "failed": None}

    def tick() -> bool:
        if app.window is None:
            return GLib.SOURCE_CONTINUE
        if state["steps"] is None:
            Gtk.Settings.get_default().set_property("gtk-enable-animations", False)
            state["steps"] = scenario(app, out)
            state["deadline"] = time.monotonic() + TIMEOUT
        now = time.monotonic()
        try:
            wait = state["wait"]
            if wait is not None and not wait():
                if now > state["deadline"]:
                    raise AssertionError(f"timed out on step {app.window.flow.step} stage {app.window.flow.stage}")
                return GLib.SOURCE_CONTINUE
            # Let a frame or two render before the next screenshot.
            if now - state["since"] < 0.4:
                return GLib.SOURCE_CONTINUE
            state["wait"] = next(state["steps"]) or (lambda: True)
            state["since"] = time.monotonic()
            state["deadline"] = state["since"] + TIMEOUT
        except StopIteration:
            return GLib.SOURCE_REMOVE
        except Exception as exc:  # noqa: BLE001 - report and exit non-zero
            import traceback

            traceback.print_exc()
            state["failed"] = exc
            app.quit()
            return GLib.SOURCE_REMOVE
        return GLib.SOURCE_CONTINUE

    GLib.timeout_add(50, tick)
    helper = os.path.join(HERE, "fake_helper.py")
    status = app.run([sys.argv[0], "--fake-helper", helper, "--target", LAUNCH_TARGET])
    if state["failed"] is not None:
        return 1
    expected = {"0-funnel-question", "0-link-destination", "1-choose", "1-choose-end", "1-list-filtered", "1-system", "1-system-end", "1-system-arm", "1-cards", "1-cards-untested",
                "6-bootables-page",
                "2-destination-untested", "2-confirm-erase-untested", "2-destination", "2-confirm-erase", "3-progress-downloading",
                "3-progress-building", "3-quit-confirm", "3-progress-writing",
                "4-done-usb", "5-error-storage", "5-error-image-mismatch", "5-error", "5-error-details", "5-error-report",
                "4-done-file", "6-link-forwarded", "6-link-rejected",
                "6-own-image", "6-own-image-refused", "6-own-image-destination", "6-own-image-erase",
                "6-own-image-changed", "6-own-image-done",
                "7-start", "7-migrate-unavailable", "7-migrate-choose", "7-migrate-choose-end",
                "7-migrate-nvidia",
                "7-migrate-incompatible",
                "7-migrate-computer-warning", "7-migrate-computer-refused", "7-migrate-computer-failed",
                "7-migrate-review", "7-migrate-review-details", "7-migrate-confirm", "7-migrate-failed",
                "7-migrate-confirm-unanswered", "7-migrate-confirm-waived",
                "7-migrate-failed-unchanged", "7-migrate-help",
                "7-migrate-help-open-failed", "7-migrate-help-save-failed",
                "7-migrate-running", "7-migrate-running-details", "7-migrate-quit-confirm", "7-migrate-done",
                "8-migrate-usb-only", "8-usb-preselected"}
    missing = expected - {os.path.splitext(f)[0] for f in os.listdir(out)}
    if missing:
        print(f"missing screenshots: {sorted(missing)}", file=sys.stderr)
        return 1
    return status


if __name__ == "__main__":
    sys.exit(main())
