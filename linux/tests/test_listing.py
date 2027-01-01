"""The list of Bootables systems: the grouping and search of the macOS app
(Tests/BootsahiTests/ListingTests.swift), the page state, and the helper run."""

import sys

import pytest
from conftest import FAKE_HELPER

from tunaos_media_writer import listing as systems
from tunaos_media_writer import protocol, strings
from tunaos_media_writer.controller import Controller
from tunaos_media_writer.flow import FileDestination, Flow, Notice, Source, Step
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


@pytest.mark.parametrize("computer", ["linux/amd64", "linux/arm64"])
def test_the_list_and_its_default_do_not_depend_on_this_computer(fake_env, run_until, computer):
    flow, ctl = controller(fake_env, computer)
    loaded(flow, ctl, run_until)
    default = {item.listing: flow.platform_of(item) for item in flow.offered_listings}
    assert default["fake/arm-os"] == "linux/arm64"
    assert default["fake/known-os"] == default["fake/pc-os"] == "linux/amd64"


def test_the_picked_computer_type_stays_only_where_it_exists(fake_env, run_until):
    flow, ctl = controller(fake_env)
    loaded(flow, ctl, run_until)
    flow.select_listing("fake/known-os")
    flow.select_platform("linux/arm64")
    flow.select_listing("fake/known-os-kde")  # another version, with that build
    assert flow.platform_of(flow.listed) == "linux/arm64"
    flow.select_listing("fake/pc-os")
    flow.select_platform("linux/arm64")  # it has no such build
    assert flow.platform_of(flow.listed) == "linux/amd64"
    flow.select_listing("fake/known-os")
    flow.select_platform("linux/arm64")
    flow.select_listing("")
    flow.select_listing("fake/known-os")
    assert flow.platform_of(flow.listed) == "linux/amd64"
    flow.select_platform("linux/arm64")
    ctl.open_listing_link("fake/known-os")  # a link names no kind of computer
    assert flow.platform_of(flow.listed) == "linux/amd64"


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
    sources = []
    for platform in ("linux/amd64", "linux/arm64"):
        flow, ctl = controller(fake_env)
        loaded(flow, ctl, run_until)
        flow.select_listing("fake/known-os")
        flow.select_platform(platform)
        ctl.check_listing("fake/known-os")
        assert flow.checking_listing
        run_until(lambda f=flow: f.step is Step.DESTINATION)
        assert any(f"check-image --bootables fake/known-os --platform {platform}" in line for line in ctl.details)
        assert flow.source.build_args() == ["--bootables", "fake/known-os", "--platform", platform]
        sources.append(flow.source)
        assert not flow.checking_listing and flow.destination is None
        flow.back()
        assert flow.selected_listing == "fake/known-os" and flow.platform_of(flow.listed) == platform
    pc, arm = sources
    assert pc.key != arm.key and pc.save_name != arm.save_name  # no ISO of one is taken for the other
    assert strings.PLATFORM_LABELS["linux/arm64"] in arm.label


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


def test_a_tunaos_system_is_built_as_its_catalog_target(fake_env, run_until):
    """The helper does not build an image of its catalog with --bootables."""
    flow, ctl = controller(fake_env)
    loaded(flow, ctl, run_until)
    flow.select_listing("tuna-os/yellowfin-gnome")
    ctl.check_listing("tuna-os/yellowfin-gnome")
    run_until(lambda: flow.step is Step.DESTINATION)
    assert flow.source.build_args() == ["--target", "yellowfin:gnome:linux/amd64"]
    assert flow.source.from_tunaos and not flow.source.may_lack_installer
    flow.back()
    assert flow.selected_listing == "tuna-os/yellowfin-gnome"
    ctl.check_listing("tuna-os/yellowfin-gnome")
    run_until(lambda: flow.step is Step.DESTINATION)
    ctl.start(FileDestination(str(fake_env / "out.iso")))
    run_until(lambda: flow.step in (Step.DONE, Step.ERROR))
    assert flow.step is Step.DONE, flow.error


def test_a_check_that_ends_before_the_catalog_gets_the_target_too(fake_env, run_until):
    flow, ctl = controller(fake_env)
    ctl.open_bootables("tuna-os/yellowfin-gnome")
    run_until(lambda: flow.pending_bootables is not None)
    ctl.load_catalog()
    run_until(lambda: flow.step is Step.DESTINATION)
    assert flow.source.target_id == "yellowfin:gnome:linux/amd64"


@pytest.mark.parametrize("listing", ["tuna-os/wahoo-gnome", "tuna-os/wolffish-tuna"])
def test_a_tunaos_system_that_is_not_offered_is_refused_at_the_check(fake_env, run_until, listing):
    """Withheld, or in the helper's catalog with no target: no build can work."""
    flow, ctl = controller(fake_env)
    loaded(flow, ctl, run_until)
    ctl.open_listing_link(listing)
    run_until(lambda: ctl._bootables_check is None)
    assert flow.take_notice() is Notice.LINK_REFUSED
    assert flow.step is Step.CHOOSE and flow.source is None and not flow.checking_listing
    note = flow.catalog.withheld.get("wahoo:gnome:linux/amd64") if "wahoo" in listing else ""
    assert note in flow.link_message


def _typed(flow, ctl):
    ctl.open_image("ghcr.io/fake/own-os", "fake/own-os")


NEWER = {
    "target": lambda flow, ctl: flow.open_target("yellowfin:gnome:linux/amd64"),
    "usb": lambda flow, ctl: flow.open_image_target("ghcr.io/tuna-os/yellowfin:gnome", "linux/amd64"),
    "usb-no-target": lambda flow, ctl: flow.open_image_target("ghcr.io/fake/none", "linux/amd64"),
    "choose": lambda flow, ctl: flow.choose(Source(label="x", save_name="x.iso", target_id="yellowfin:gnome:linux/amd64")),
    "page": lambda flow, ctl: flow.select_listing("fake/other-os"),
    "typed-image": _typed,
    "system": lambda flow, ctl: ctl.open_system("fake-core"),
}


@pytest.mark.parametrize("newer", NEWER)
def test_a_newer_request_drops_a_link_that_waits_for_the_list(fake_env, run_until, newer):
    flow, ctl = controller(fake_env)
    ctl.open_listing_link("fake/known-os")
    ctl.load_catalog()
    run_until(lambda: flow.step is Step.CHOOSE)
    NEWER[newer](flow, ctl)
    assert flow.pending_listing is None
    run_until(lambda: ctl._bootables_check is None)
    before = (flow.step, flow.source, flow.selected_listing)
    ctl.load_listings()
    run_until(lambda: flow.listings is not None)
    assert (flow.step, flow.source, flow.selected_listing) == before
