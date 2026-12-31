"""The Bootables name, look and Preview mark of the Move list, from the
helper's `moves` event (helper/PROTOCOL.md). The bundled catalog stays the
source of everything else."""

import json
import sys
from unittest.mock import MagicMock

import pytest
from conftest import FAKE_HELPER
from test_migrate import host  # noqa: F401 - the fake host fixture

from tunaos_media_writer import protocol
from tunaos_media_writer.migrate import MigrateFlow, MigrateStep, Offer
from tunaos_media_writer.migrate_controller import MigrateController
from tunaos_media_writer.policy import Policy
from tunaos_media_writer.rules import Rules
from tunaos_media_writer.window import Adw, Gdk, MigratePages, Pango

HELPER = [sys.executable, FAKE_HELPER]
RAW = "https://raw.githubusercontent.com/o/r/c/"


def offer(entry_id, name, image, **extra):
    return Offer(entry_id, name, "", image, logo=RAW + "old.svg", logo_dark=RAW + "old-dark.svg",
                 color="#111111", **extra)


AURORA = offer("aurora", "Aurora", "ghcr.io/ublue-os/aurora:stable", listing="ublue-os/aurora", backend="ostree")
BAZZITE = offer("bazzite", "Bazzite", "ghcr.io/ublue-os/bazzite:stable")
TUNA = offer("yellowfin-gnome", "Yellowfin", "ghcr.io/tuna-os/yellowfin:gnome", desktop_name="GNOME")
OFFERS = [AURORA, BAZZITE, TUNA]


def listed(**fields):
    return protocol.Listed(**fields)


NEW = listed(display_name="Aurora Desktop", logo=RAW + "new.svg", logo_dark=RAW + "new-dark.png",
             color="#222222", preview=True)


def chosen(offers=OFFERS, rules=None):
    flow = MigrateFlow(rules)
    flow.probe_started()
    flow.probed("ghcr.io/x/booted:1", list(offers))
    return flow


def by_id(flow):
    return {o.id: o for o in flow.offers}


# -- protocol ----------------------------------------------------------
def test_the_moves_event_is_parsed():
    event = protocol.parse_event(json.dumps({"event": "moves", "moves": [
        {"id": "aurora", "listed": {"displayName": "A", "logo": "l", "logoDark": "d", "color": "#000000",
                                    "preview": True, "signer": "o/r", "architectures": ["arm64"]}},
        {"id": "bazzite", "listed": None},
        {"id": "odd", "listed": {"displayName": 3, "preview": "yes"}},
        {"listed": {}},
        "junk",
    ]}))
    assert event == protocol.Moves({"aurora": listed(display_name="A", logo="l", logo_dark="d", color="#000000",
                                                     preview=True), "odd": listed()})


@pytest.mark.parametrize("moves", [None, {}, "x"])
def test_a_malformed_moves_event_is_no_event(moves):
    assert protocol.parse_event(json.dumps({"event": "moves", "moves": moves})) is None


# -- the overlay -------------------------------------------------------
def test_a_listing_gives_the_name_the_look_and_the_preview_mark():
    flow = chosen()
    flow.set_listed({"aurora": NEW})
    aurora = by_id(flow)["aurora"]
    assert (aurora.title, aurora.logo, aurora.logo_dark, aurora.color, aurora.preview) == (
        "Aurora Desktop", RAW + "new.svg", RAW + "new-dark.png", "#222222", True)
    assert aurora.name == "Aurora"
    assert by_id(flow)["bazzite"] == BAZZITE


@pytest.mark.parametrize("fields", [
    {},
    {"logo": "https://example.com/x.svg", "logo_dark": "http://x", "color": "red"},
])
def test_an_empty_or_refused_field_keeps_the_bundled_one(fields):
    flow = chosen()
    flow.set_listed({"aurora": listed(**fields)})
    assert by_id(flow)["aurora"] == AURORA


def test_a_tunaos_system_keeps_its_title():
    flow = chosen()
    flow.set_listed({"yellowfin-gnome": NEW})
    tuna = by_id(flow)["yellowfin-gnome"]
    assert tuna.title == TUNA.title and tuna.color == "#222222" and tuna.preview


def test_two_systems_with_the_same_title_keep_their_catalog_names():
    flow = chosen()
    flow.set_listed({"aurora": listed(display_name="Same"), "bazzite": listed(display_name="Same")})
    assert [o.title for o in flow.offers[:2]] == ["Aurora", "Bazzite"]
    flow.set_listed({"aurora": listed(display_name="Bazzite", preview=True)})
    assert [o.title for o in flow.offers[:2]] == ["Aurora", "Bazzite"]
    assert by_id(flow)["aurora"].preview


def test_ids_images_order_policy_and_links_are_unchanged():
    rules = Rules(Policy(allowed_images=frozenset({"aurora", AURORA.image_ref, "bazzite"})))
    flow = chosen(rules=rules)

    def facts():
        return [(o.id, o.name, o.image_ref, o.backend, o.listing, o.proven, flow.experimental(o))
                for o in flow.visible_offers]

    before = facts()
    flow.set_listed({"aurora": NEW, "bazzite": listed(preview=True), "unknown": NEW})
    assert facts() == before and before
    flow.set_link("ublue-os/aurora")
    assert flow.linked_offer == by_id(flow)["aurora"] and flow.linked_ref == AURORA.image_ref


def test_a_listing_that_came_first_applies_to_the_probed_offers():
    flow = MigrateFlow()
    flow.set_listed({"aurora": NEW})
    flow.probe_started()
    flow.set_link("aurora")
    flow.probed("ghcr.io/x/booted:1", list(OFFERS))
    assert by_id(flow)["aurora"].title == "Aurora Desktop"
    assert flow.linked_offer == by_id(flow)["aurora"]


def test_a_late_listing_updates_the_list_and_keeps_the_linked_system():
    flow = chosen()
    flow.set_link("aurora")
    seen = []
    flow.connect(lambda f: seen.append(f.top_offer.title))
    flow.set_listed({"aurora": NEW})
    assert seen == ["Aurora Desktop"]
    assert flow.linked_offer == by_id(flow)["aurora"] and flow.top_offer is flow.linked_offer


def test_a_late_listing_waits_until_a_check_is_left():
    flow = chosen()
    flow.set_link("aurora")
    picked = flow.linked_offer
    flow.select(picked)
    changes = []
    flow.connect(changes.append)
    flow.set_listed({"aurora": NEW})
    assert not changes and flow.step is MigrateStep.CHECKING
    assert flow.selected is picked and flow.linked_offer is picked
    flow.back()
    assert by_id(flow)["aurora"].title == "Aurora Desktop"
    assert flow.linked_offer == by_id(flow)["aurora"]
    # Picking the old object again (retry) takes the listed one.
    flow.select(picked)
    assert flow.selected.title == "Aurora Desktop" and flow.linked_offer is not None


# -- what the window shows ---------------------------------------------
@pytest.mark.parametrize("name", ["A & B", "A <B>"])
@pytest.mark.parametrize("booted", [BAZZITE.image_ref, None], ids=["running", "usb-only"])
def test_a_link_refusal_shows_the_listed_name_as_it_is(name, booted):
    """A toast reads its title as markup unless told not to, and shows
    nothing when that fails. No display needed: the widgets are stand-ins,
    the toast is real."""
    flow = MigrateFlow()
    flow.set_listed({"bazzite": listed(display_name=name)})
    flow.probe_started()
    flow.probed(booted, list(OFFERS), package_host=booted is None)
    flow.set_link("bazzite")
    pages = MagicMock()
    MigratePages._render(pages, flow)
    toast = pages.window.toasts.add_toast.call_args.args[0]
    title = toast.get_title()
    shown = Pango.parse_markup(title, -1, "\0")[2] if toast.get_use_markup() else title
    assert name in shown


@pytest.mark.parametrize("name", ["A & B", "A <B>"])
def test_the_page_titles_show_the_listed_name_as_it_is(name):
    """These titles are plain text, so an escaped name shows its entities.
    CI has no display here: the failed page is real only where there is one."""
    flow = MigrateFlow()
    flow.set_listed({"bazzite": listed(display_name=name)})
    flow.probe_started()
    flow.probed(AURORA.image_ref, list(OFFERS))
    flow.select(by_id(flow)["bazzite"])
    pages = MagicMock()
    if Gdk.Display.get_default() is not None:
        pages.failed_status = Adw.StatusPage()

    MigratePages._render(pages, flow)
    for set_title in (pages.review_title.set_title, pages.review_page.set_title, pages.checking_status.set_title):
        assert name in set_title.call_args.args[0]

    flow.step = MigrateStep.RUNNING  # the check and confirmation are not the subject
    flow.finished(False, "boom")
    MigratePages._render(pages, flow)
    status = pages.failed_status
    title = status.get_title() if isinstance(status, Adw.StatusPage) else status.set_title.call_args.args[0]
    assert name in title


# -- the controller against the fake helper ----------------------------
def move_probed(host, run_until, helper=HELPER):  # noqa: F811
    flow = MigrateFlow()
    ctl = MigrateController(flow, host, helper_argv=helper)
    ctl.enter()
    run_until(lambda: flow.step is not MigrateStep.PROBING)
    return flow, ctl


def fetched(ctl, run_until):
    run_until(lambda: not ctl.fetching_listings)


def test_the_list_does_not_wait_for_the_listings(host, run_until, fake_env, monkeypatch):  # noqa: F811
    gate = fake_env / "gate"
    monkeypatch.setenv("FAKE_HELPER_MOVES_GATE", str(gate))
    flow, ctl = move_probed(host, run_until)
    assert flow.step is MigrateStep.CHOOSE and ctl.fetching_listings
    assert not by_id(flow)["aurora"].preview
    gate.touch()
    fetched(ctl, run_until)
    assert by_id(flow)["aurora"].preview


@pytest.mark.parametrize("case", ["network", "signature", "missing", "malformed", "null", "broken"])
def test_without_a_usable_listing_the_list_is_as_bundled(host, run_until, fake_env, monkeypatch, case):  # noqa: F811
    helper = HELPER
    if case in ("network", "signature"):
        monkeypatch.setenv("FAKE_HELPER_FAIL", f"moves:{case}")
    elif case == "missing":
        helper = [str(fake_env / "no-helper")]
    else:
        path = fake_env / "moves.json"
        path.write_text({"malformed": '{"moves": 5}', "null": '{"moves": [{"id": "aurora", "listed": null}]}',
                         "broken": "not json"}[case])
        monkeypatch.setenv("FAKE_HELPER_MOVES", str(path))
    flow, ctl = move_probed(host, run_until, helper)
    fetched(ctl, run_until)
    bundled = MigrateController(MigrateFlow(), host)._load_offers()
    assert flow.offers == bundled
    assert flow.step is MigrateStep.CHOOSE and flow.take_notice() is None
    lines = [line for line in ctl.details if line.startswith("moves:")]
    assert len(lines) == (0 if case == "null" else 1)
    if case in ("network", "signature"):
        # With the helper's own error, so that the two can be told apart.
        assert f": {case}: " in lines[0]
