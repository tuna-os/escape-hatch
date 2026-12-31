"""The list of Bootables systems: the grouping and search of the macOS app
(Tests/BootsahiTests/ListingTests.swift), the page state, and the helper run."""

import sys

from conftest import FAKE_HELPER

from tunaos_media_writer import listing as systems
from tunaos_media_writer import protocol
from tunaos_media_writer.controller import Controller
from tunaos_media_writer.flow import Flow, Notice, Step
from tunaos_media_writer.policy import Policy
from tunaos_media_writer.rules import Rules

HELPER = [sys.executable, FAKE_HELPER]


def make(listing_id, name, variant="", desktop="kde", family="f", **more):
    return protocol.Listing(listing=listing_id, name=name, variant=variant, desktop=desktop,
                            display_name=f"{name} {variant}".strip(),
                            desktop_name=desktop.upper(), base="Fedora", family=family,
                            family_name=f"Family {family}", **more)


def ids(families):
    return [group[0].listing for family in families for group in family.systems]


def test_versions_are_grouped_under_their_system_and_project():
    listings = [
        make("a/x-gnome", "X", "GNOME", desktop="gnome"), make("a/x", "X"),
        make("a/new", "A new one", experimental=True), make("a/server", "Server", desktop="none"),
        make("b/y-nvidia", "Y", "NVIDIA", family="g"),
        make("b/y-start", "Y", "Start", family="g", variant_note="Start here if you are new."),
    ]
    families = systems.families(listings)
    assert [f.id for f in families] == ["f", "g"]
    # The preview comes last although its name sorts first; no server.
    assert [g[0].listing for g in families[0].systems] == ["a/x", "a/new"]
    assert [v.listing for v in families[0].systems[0]] == ["a/x", "a/x-gnome"]
    assert families[1].systems[0][0].listing == "b/y-start"
    assert [v.listing for v in systems.versions("a/x-gnome", listings)] == ["a/x", "a/x-gnome"]
    assert [d for d, _name in systems.desktops(listings)] == ["gnome", "kde"]


def test_search_and_the_desktop_filter():
    listings = [make("a/x", "Bazzite"), make("a/z", "Bluefin", desktop="gnome")]
    assert ids(systems.families(listings, desktop="gnome")) == ["a/z"]
    assert ids(systems.families(listings, search="fedora bazz")) == ["a/x"]
    assert systems.families(listings, search="arch") == []


def test_suggested_systems_come_first_and_only_there():
    listings = [make("a/x", "X"), make("a/good", "Good", recommended=True)]
    start, families = systems.split_new_here(systems.families(listings), filtered=False)
    assert [g[0].listing for g in start] == ["a/good"] and ids(families) == ["a/x"]
    start, families = systems.split_new_here(systems.families(listings), filtered=True)
    assert start == [] and ids(families) == ["a/good", "a/x"]


def test_the_listings_event_is_read():
    event = protocol.parse_event(
        '{"event":"listings","listings":[{"listing":"a/x","name":"X","displayName":"X Y","recommended":true,'
        '"color":"#112233","architectures":["arm64"]},{"listing":"a/old","name":"Old"},{"name":"no id"}]}')
    first, old = event.listings
    assert (first.display_name, first.color, first.recommended) == ("X Y", "#112233", True)
    assert first.platforms == ("linux/arm64",)
    assert old.platforms == ("linux/amd64",)  # a helper that does not say
    assert systems.page(first) == "https://bootables.org/image.html?id=x"


def controller(tmp_path, platform="linux/amd64", policy=None):
    flow = Flow(rules=Rules(policy or Policy(), platform=platform))
    return flow, Controller(flow, HELPER, None, str(tmp_path / "work"))


def loaded(flow, ctl, run_until):
    ctl.load_catalog()
    ctl.load_listings()
    run_until(lambda f=flow: f.step is Step.CHOOSE and f.listings is not None)


def test_the_list_has_the_builds_for_this_computer(fake_env, run_until):
    for platform in ("linux/amd64", "linux/arm64"):
        flow, ctl = controller(fake_env, platform)
        loaded(flow, ctl, run_until)
        assert flow.offered_listings
        assert all(platform in item.platforms for item in flow.offered_listings)


def test_no_list_when_listings_fails(fake_env, run_until, monkeypatch):
    monkeypatch.setenv("FAKE_HELPER_FAIL", "listings:network")
    flow, ctl = controller(fake_env)
    loaded(flow, ctl, run_until)
    assert flow.offered_listings == () and flow.step is Step.CHOOSE


def test_a_limit_on_images_lists_no_listing(fake_env, run_until):
    """A listing names no image before its check, so no list can allow it."""
    flow, ctl = controller(fake_env, policy=Policy(allowed_images=frozenset({"ghcr.io/fake/known-os"})))
    loaded(flow, ctl, run_until)
    assert flow.offered_listings == ()


def test_a_link_opens_the_system_page_and_checks_nothing(fake_env, run_until):
    flow, ctl = controller(fake_env)
    ctl.open_listing_link("fake/known-os")  # before the lists are here
    loaded(flow, ctl, run_until)
    assert flow.selected_listing == "fake/known-os" and flow.step is Step.CHOOSE
    assert flow.source is None and ctl._bootables_check is None


def test_a_link_to_an_unlisted_system_says_why(fake_env, run_until):
    flow, ctl = controller(fake_env)
    loaded(flow, ctl, run_until)
    ctl.open_listing_link("fake/unknown-os")
    run_until(lambda: ctl._bootables_check is None)
    assert flow.take_notice() is Notice.LINK_REFUSED and flow.selected_listing == ""


def test_continue_checks_and_back_returns_to_the_page(fake_env, run_until):
    for platform, extra in (("linux/amd64", []), ("linux/arm64", ["--platform", "linux/arm64"])):
        flow, ctl = controller(fake_env, platform)
        loaded(flow, ctl, run_until)
        flow.select_listing("fake/known-os")
        ctl.check_listing("fake/known-os")
        assert flow.checking_listing
        run_until(lambda f=flow: f.step is Step.DESTINATION)
        assert flow.source.build_args() == ["--bootables", "fake/known-os", *extra]
        assert not flow.checking_listing and flow.destination is None
        flow.back()
        assert flow.selected_listing == "fake/known-os"


def test_leaving_the_page_stops_the_check(fake_env, run_until):
    flow, ctl = controller(fake_env)
    loaded(flow, ctl, run_until)
    flow.select_listing("fake/known-os")
    ctl.check_listing("fake/known-os")
    ctl.cancel_check()
    flow.select_listing("")
    assert not flow.checking_listing and flow.step is Step.CHOOSE


def test_a_refusal_after_the_check_ends_the_wait(fake_env, run_until):
    flow, ctl = controller(fake_env, policy=Policy(allowed_images=frozenset({"ghcr.io/fake/other-os"})))
    loaded(flow, ctl, run_until)
    flow.select_listing("fake/known-os")
    ctl.check_listing("fake/known-os")
    run_until(lambda: ctl._bootables_check is None)
    assert flow.take_notice() is Notice.NOT_ALLOWED
    assert flow.step is Step.CHOOSE and not flow.checking_listing
