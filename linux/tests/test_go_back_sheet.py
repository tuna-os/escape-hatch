"""The go-back sheet that the confirm page offers to save before a move:
its text for each route, and the button that writes it."""

from datetime import date
from unittest.mock import MagicMock

import pytest
from test_migrate import BLUEFIN

from tunaos_media_writer import go_back_sheet, strings
from tunaos_media_writer.migrate import (
    BOOTC_ROLLBACK, MigrateFlow, PlanResult, Route, ScanResult, WayBack, load_offers,
)
from tunaos_media_writer.window import Gio, GLib, MigratePages

DAY = date(2026, 3, 4)


def sheet(route):
    return go_back_sheet.sheet_text(route, "Old System 1", "New System 2", DAY)


@pytest.mark.parametrize("route", list(Route))
def test_a_sheet_names_the_move_and_where_to_ask(route):
    text = sheet(route)
    for fact in ("Old System 1", "New System 2", "2026-03-04", strings.SUPPORT_URL):
        assert fact in text
    assert all(heading in text for heading in strings.SHEET_HEADINGS)
    assert "{" not in text and "sudo" not in text  # filled in, and no commands


def test_each_route_has_its_own_steps():
    assert len({sheet(route) for route in Route}) == len(Route)
    # The names of boot entries that the repo documents.
    assert "Linux Boot Manager" in sheet(Route.OSTREE) and "Previous system" not in sheet(Route.OSTREE)
    assert "Previous system" in sheet(Route.PACKAGE)
    assert "Fedora" in sheet(Route.COMPOSEFS) and "Previous system" not in sheet(Route.COMPOSEFS)
    assert "Fedora" not in sheet(Route.OTHER) and "Previous system" not in sheet(Route.OTHER)


def confirming(booted=BLUEFIN, route=None):
    flow = MigrateFlow()
    flow.probed(booted, load_offers(), package_host=booted is None)
    flow.select(flow.visible_offers[0])
    flow.scanned(ScanResult(True))
    flow.planned(PlanResult("", True, route=route))
    flow.proceed()
    return flow


@pytest.mark.parametrize("booted, plan, route", [
    (None, None, Route.PACKAGE),
    (BLUEFIN, ("ostree", "composefs"), Route.COMPOSEFS),
    (BLUEFIN, ("ostree", "ostree"), Route.BOOTC),
    (BLUEFIN, ("composefs", "composefs"), Route.OTHER),
    (BLUEFIN, None, Route.OTHER),
    (BLUEFIN, ("composefs", "ostree"), Route.OSTREE),
    (None, ("composefs", "ostree"), Route.PACKAGE),
])
def test_the_flow_picks_the_route_of_its_way_back(booted, plan, route):
    assert confirming(booted, plan).route is route


def test_the_way_back_from_composefs_to_ostree_names_the_firmware_entry():
    assert "Linux Boot Manager" in confirming(BLUEFIN, ("composefs", "ostree")).way_back
    assert "Linux Boot Manager" not in confirming(BLUEFIN, ("ostree", "ostree")).way_back


def test_a_move_without_a_button_in_the_app_does_not_promise_one():
    # composefs to composefs, and a route that is not known: parse_bootc_way_back()
    # offers no row there, so the text sends the person to the boot menu.
    for plan in (("composefs", "composefs"), None):
        flow = confirming(BLUEFIN, plan)
        assert flow.way_back == strings.MIGRATE_WAY_BACK != strings.MIGRATE_WAY_BACK_BOOTC
    text = sheet(Route.OTHER)
    assert strings.SHEET_STARTS_OTHER[0] in text and strings.SHEET_STARTS_BOOTC[0] not in text
    assert "/etc" not in text


def test_composefs_to_ostree_says_which_system_to_pick_in_a_menu():
    # With /boot on an encrypted root the new system is the menu's default, so
    # both a restart and "Linux Boot Manager" need the menu step.
    way_back = confirming(BLUEFIN, ("composefs", "ostree")).way_back
    assert strings.MENU_STEP in way_back
    assert sheet(Route.OSTREE).count(strings.MENU_STEP) == 2


def test_a_move_from_ostree_to_ostree_goes_back_in_the_app_and_says_what_stays():
    # The app goes back as it does after composefs: open it in the new system.
    assert strings.SHEET_STARTS_BOOTC[:2] == strings.SHEET_STARTS_COMPOSEFS[:2]
    text = sheet(Route.BOOTC)
    assert "/etc" in text and "/var" in text
    assert "/etc" not in sheet(Route.COMPOSEFS)
    assert confirming(BLUEFIN, ("ostree", "ostree")).way_back == strings.MIGRATE_WAY_BACK_BOOTC


def test_the_confirm_dialog_says_what_goes_back_after_a_bootc_rollback():
    flow = MigrateFlow()
    flow.probed(BLUEFIN, load_offers(), way_back=WayBack("Old", command=BOOTC_ROLLBACK, removable=False))
    assert "/etc" in flow.go_back_confirm_body and "/var" in flow.go_back_confirm_body
    flow.way_back_to = WayBack("Old")
    assert flow.go_back_confirm_body == strings.MIGRATE_GO_BACK_CONFIRM_BODY


def saving(path):
    pages = MagicMock()
    pages.flow = confirming()
    MigratePages.write_sheet(pages, Gio.File.new_for_path(str(path)))
    return pages, pages.window.toasts.add_toast.call_args.args[0].get_title()


def test_the_sheet_is_written_to_the_chosen_file(tmp_path, monkeypatch):
    monkeypatch.setattr(GLib, "get_os_info", lambda _key: "Running System 3")
    monkeypatch.setattr(go_back_sheet, "HOST_OS_RELEASE", str(tmp_path / "none"))
    pages, toast = saving(tmp_path / "sheet.txt")
    text = (tmp_path / "sheet.txt").read_text(encoding="utf-8")
    assert "Running System 3" in text and pages.flow.selected.title in text
    assert toast == strings.SHEET_SAVED


def test_a_failed_save_says_so(tmp_path):
    _pages, toast = saving(tmp_path / "no-such-folder" / "sheet.txt")
    assert toast == strings.SHEET_SAVE_FAILED


@pytest.mark.parametrize("content, name", [
    ('NAME=x\nPRETTY_NAME="Host Linux 5"\n', "Host Linux 5"),
    ("PRETTY_NAME=Plain\n", "Plain"),
])
def test_the_current_system_is_the_host_not_the_sandbox(tmp_path, monkeypatch, content, name):
    (tmp_path / "os-release").write_text(content, encoding="utf-8")
    monkeypatch.setattr(go_back_sheet, "HOST_OS_RELEASE", str(tmp_path / "os-release"))
    assert go_back_sheet.current_system("fallback") == name
