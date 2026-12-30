"""What the screens, links, arguments and jobs do under an organization's
policy (rules.py). The policy is injected: no test reads the host's /etc."""

import json
import os
import re
from dataclasses import replace
from datetime import date
from urllib.parse import quote

import pytest
from conftest import HERE
from test_controller import controller

from tunaos_media_writer import strings
from tunaos_media_writer.catalog import Base, Catalog, Desktop, InstallerPin, Target
from tunaos_media_writer.flow import FileDestination, Flow, Notice, Source, Step, load_request
from tunaos_media_writer.host import Host
from tunaos_media_writer.migrate import MigrateFlow, MigrateStep, load_offers
from tunaos_media_writer.migrate_controller import MigrateController
from tunaos_media_writer.modes import Mode, Modes
from tunaos_media_writer.policy import Policy
from tunaos_media_writer.router import Router
from tunaos_media_writer.rules import Rules

GNOME = "yellowfin:gnome:linux/amd64"
KDE = "yellowfin:kde:linux/amd64"
GNOME_REF = "ghcr.io/tuna-os/yellowfin:gnome"
KDE_REF = "ghcr.io/tuna-os/yellowfin:kde"
BONITO_REF = "ghcr.io/tuna-os/bonito:gnome"
PLATFORM = "linux/amd64"  # of the targets below, on any host
DIGEST = "sha256:" + "a" * 64
PIN = InstallerPin("ghcr.io/tuna-os/iso:kde", DIGEST, DIGEST, 1, DIGEST, "someone")

WRITE_OFF = Policy(disable_write_media=True)
MIGRATE_OFF = Policy(disable_migrate=True)
BOTH_OFF = Policy(disable_write_media=True, disable_migrate=True)
UNREADABLE = Policy(disable_write_media=True, disable_migrate=True, unreadable=True)


def only(*values, default=""):
    return Policy(allowed_images=frozenset(values), default_image=default)


def target(target_id, ref, installer=None):
    base, desktop, platform = target_id.split(":")
    return Target(target_id, base, desktop, platform, image=ref, installer=installer)


def catalog(pin=None):
    desktops = [Desktop("gnome", "GNOME"), Desktop("kde", "KDE Plasma")]
    return Catalog(desktops, [], [target(GNOME, GNOME_REF), target(KDE, KDE_REF, pin),
                            target("bonito:gnome:linux/amd64", BONITO_REF)], default_target=GNOME)


class Stub:
    """A controller that only records what the router asked for."""

    def __init__(self):
        self.calls, self.details = [], []

    def __getattr__(self, name):
        return lambda *args: self.calls.append((name, *args))


class App:
    def __init__(self, policy=None, loaded_catalog=True):
        self.rules = Rules(policy, platform=PLATFORM)
        self.flow = Flow(rules=self.rules)
        self.migrate = MigrateFlow(rules=self.rules)
        self.modes = Modes(self.rules, self.flow.turned_off)
        self.controller, self.mover = Stub(), Stub()
        self.router = Router(self.rules, self.flow, self.controller, self.modes, self.migrate, self.mover)
        if loaded_catalog:
            self.flow.catalog_loaded(catalog())


def build(query):
    return f"tunaos-media-writer://build?{query}"


WRITE_ROUTES = [
    lambda r: r.open_target(KDE),
    lambda r: r.open_uri(build(f"target={quote(KDE, safe='')}")),
    lambda r: r.open_uri(build("bootables=fake%2Fknown-os")),
    lambda r: r.open_uri(build("system=fake-core")),
]
MIGRATE_ROUTES = [
    lambda r: r.open_migrate("bluefin"),
    lambda r: r.open_uri("tunaos-media-writer://migrate?image=bluefin"),
]


# -- turned off --------------------------------------------------------
@pytest.mark.parametrize("policy", [WRITE_OFF, BOTH_OFF, UNREADABLE])
@pytest.mark.parametrize("route", WRITE_ROUTES)
def test_every_way_into_writing_is_refused(policy, route):
    app = App(policy)
    route(app.router)
    assert app.flow.take_notice() is Notice.TURNED_OFF
    assert app.modes.mode is Mode.START and app.flow.source is None and app.controller.calls == []


@pytest.mark.parametrize("policy", [MIGRATE_OFF, BOTH_OFF, UNREADABLE])
@pytest.mark.parametrize("route", MIGRATE_ROUTES)
def test_every_way_into_moving_is_refused(policy, route):
    app = App(policy)
    route(app.router)
    assert app.flow.take_notice() is Notice.TURNED_OFF
    assert app.modes.mode is Mode.START and app.mover.calls == []


def test_one_mode_off_leaves_the_other():
    app = App(MIGRATE_OFF)
    app.router.open_target(KDE)
    assert app.modes.mode is Mode.WRITE and app.flow.step is Step.DESTINATION and not app.rules.app_off
    app = App(WRITE_OFF)
    app.router.open_migrate("bluefin")
    assert app.modes.mode is Mode.MIGRATE and ("open_link", "bluefin", "keep") in app.mover.calls
    # The move page's "Make a USB installer" buttons.
    assert not app.modes.set(Mode.WRITE) and app.flow.take_notice() is Notice.TURNED_OFF
    app.flow.open_image_target(KDE_REF, "linux/amd64")
    assert app.flow.source is None


@pytest.mark.parametrize("policy", [BOTH_OFF, UNREADABLE])
def test_both_off_turns_off_the_app(policy):
    assert App(policy).rules.app_off


def test_writing_off_refuses_a_request_file_a_check_and_a_job(tmp_path):
    flow = Flow(rules=Rules(WRITE_OFF))
    flow.catalog_loaded(catalog())
    flow.choose(Source("x", "x.iso", request_path="r.json", ref=KDE_REF))
    assert flow.take_notice() is Notice.TURNED_OFF and flow.step is Step.CHOOSE
    _flow, ctl = controller(tmp_path)
    ctl.flow = flow
    for check in (lambda: ctl.open_bootables("fake/known-os"), lambda: ctl.open_system("fake-core"),
                  lambda: ctl.open_image("ghcr.io/fake/own-os", "fake/own-os")):
        check()
        assert flow.take_notice() is Notice.TURNED_OFF and ctl._bootables_check is None


def test_moving_off_refuses_the_probe_and_a_selection():
    flow = MigrateFlow(rules=Rules(MIGRATE_OFF))
    ctl = MigrateController(flow, Host())
    ctl._status = lambda **_: pytest.fail("the host was probed")
    ctl.enter()
    flow.probed("", load_offers())
    assert not flow.select(load_offers()[0]) and flow.step is MigrateStep.CHOOSE


# -- before the policy and the catalog ---------------------------------
@pytest.mark.parametrize("route", WRITE_ROUTES[:2] + MIGRATE_ROUTES)
def test_a_link_waits_for_the_policy(route):
    app = App(loaded_catalog=False)
    app.flow.catalog_loaded(catalog())
    route(app.router)
    assert app.flow.step is Step.LOADING and app.modes.mode is Mode.START
    assert app.mover.calls == [] and app.controller.calls == [] and not app.modes.set(Mode.WRITE)
    assert app.flow.take_notice() is None
    app.rules.load(Policy())
    assert app.modes.mode is not Mode.START


@pytest.mark.parametrize("policy_first", [True, False])
def test_a_link_before_the_catalog_obeys_the_policy(policy_first):
    app = App(loaded_catalog=False)
    app.router.open_target(KDE)
    steps = [lambda: app.rules.load(only(GNOME)), lambda: app.flow.catalog_loaded(catalog())]
    for step in steps if policy_first else reversed(steps):
        step()
    assert app.flow.step is Step.CHOOSE and app.flow.source is None
    assert app.flow.take_notice() is Notice.NOT_ALLOWED


# -- AllowedImages: writing --------------------------------------------
@pytest.mark.parametrize("entry", [KDE, KDE_REF, "yellowfin-kde"])
def test_an_entry_matches_by_reference_target_id_or_catalog_id(entry):
    app = App(only(entry))
    assert [t.id for t in app.flow.offered.targets] == [KDE]
    app.router.open_target(KDE)
    assert app.flow.step is Step.DESTINATION
    app = App(only(entry))
    app.router.open_target(GNOME)
    assert app.flow.source is None and app.flow.take_notice() is Notice.NOT_ALLOWED


def test_nothing_allowed_offers_nothing():
    app = App(only("no-such-image"))
    assert app.flow.offered.targets == () and app.flow.offered.default_desktop("linux/amd64") is None
    assert not app.flow.can_type_image


def test_the_typed_image_entry_is_off_when_it_cannot_succeed():
    assert App(Policy()).flow.can_type_image
    # The helper refuses to build a typed image of the catalog.
    for entry in (KDE, KDE_REF, "yellowfin-kde", "tuna-os/yellowfin:kde"):
        assert not App(only(entry)).flow.can_type_image, entry
    assert App(only("ghcr.io/fake/own-os:latest")).flow.can_type_image
    assert App(only(KDE_REF, "ghcr.io/fake/own-os")).flow.can_type_image


@pytest.mark.parametrize("cell,digest", [(PIN.ref, DIGEST), ("", "")])
def test_a_link_with_the_catalogs_own_pin(cell, digest):
    flow = Flow(rules=Rules(only(KDE)))
    flow.catalog_loaded(catalog(PIN))
    flow.open_target(KDE, cell, digest)
    assert flow.step is Step.DESTINATION and flow.source.cell == PIN.ref


@pytest.mark.parametrize("pin,cell,digest", [
    (None, "ghcr.io/tuna-os/other:x", ""), (PIN, "ghcr.io/tuna-os/other:x", DIGEST),
    (PIN, PIN.ref, "sha256:" + "b" * 64), (PIN, PIN.ref, ""),
])
def test_a_link_cannot_get_around_the_limit_with_a_cell(pin, cell, digest):
    flow = Flow(rules=Rules(only(KDE)))
    flow.catalog_loaded(catalog(pin))
    flow.open_target(KDE, cell, digest)
    assert flow.source is None and flow.take_notice() is Notice.NOT_ALLOWED


def request(tmp_path, **fields):
    path = tmp_path / "request.json"
    path.write_text(json.dumps({"schemaVersion": 1, **fields}), encoding="utf-8")
    return str(path)


@pytest.mark.parametrize("fields,allowed", [
    ({"image": KDE_REF}, True),
    ({"image": "tuna-os/yellowfin:kde"}, True),  # the helper reads it from ghcr.io
    ({"image": GNOME_REF}, False),
    ({"image": KDE_REF, "cell": PIN.ref, "digest": DIGEST}, True),
    ({"image": KDE_REF, "cell": "ghcr.io/tuna-os/other:x"}, False),
])
def test_a_request_file_obeys_the_limit(tmp_path, fields, allowed):
    flow = Flow(rules=Rules(only(KDE_REF)))
    flow.catalog_loaded(catalog(PIN))
    flow.choose(load_request(request(tmp_path, **fields)))
    assert (flow.step is Step.DESTINATION) is allowed
    assert flow.take_notice() is (None if allowed else Notice.NOT_ALLOWED)


@pytest.mark.parametrize("key", ["Image", "CELL", "Cell", "Digest"])
def test_a_request_file_with_a_key_that_the_helper_reads_differently(tmp_path, key):
    # Go matches JSON keys without case; this app does not.
    with pytest.raises(ValueError):
        load_request(request(tmp_path, image=KDE_REF, **{key: GNOME_REF}))


def test_a_request_file_that_changed_is_refused_at_the_start(tmp_path):
    flow = Flow(rules=Rules(only(KDE_REF)))
    flow.catalog_loaded(catalog())
    path = request(tmp_path, image=KDE_REF)
    flow.choose(load_request(path))
    request(tmp_path, image=GNOME_REF)
    assert not flow.start(FileDestination(str(tmp_path / "out.iso")))
    assert flow.take_notice() is Notice.NOT_ALLOWED and flow.step is Step.DESTINATION


@pytest.mark.parametrize("policy,notice", [(only(GNOME), Notice.NOT_ALLOWED), (WRITE_OFF, Notice.TURNED_OFF)])
def test_the_job_checks_again(tmp_path, policy, notice):
    flow, ctl = controller(tmp_path)
    flow.catalog_loaded(catalog())
    flow.choose(Source.from_target(flow.catalog, flow.catalog.target(KDE)))
    flow.rules.policy = policy
    ctl._spawn = lambda *_a, **_k: pytest.fail("a job started")
    ctl.start(FileDestination(str(tmp_path / "out.iso")))
    assert flow.step is Step.DESTINATION and flow.take_notice() is notice


def test_a_listing_is_accepted_only_when_its_image_is_listed(fake_env, run_until):
    for ref, allowed in (("ghcr.io/fake/known-os:latest", True), (KDE_REF, False)):
        flow, ctl = controller(fake_env)
        flow.rules.policy = only(ref)
        flow.catalog_loaded(catalog())
        ctl.open_bootables("fake/known-os")
        run_until(lambda c=ctl: c._bootables_check is None)
        assert (flow.step is Step.DESTINATION) is allowed
        assert allowed or flow.take_notice() is Notice.NOT_ALLOWED


def test_a_typed_image_and_another_system_under_a_limit(tmp_path):
    flow, ctl = controller(tmp_path)
    flow.rules.policy = only(KDE_REF)
    flow.catalog_loaded(catalog())
    ctl._spawn = lambda *_a, **_k: pytest.fail("the helper ran")
    ctl.open_image("ghcr.io/fake/own-os", "fake/own-os")
    assert flow.take_notice() is Notice.IMAGE_REFUSED and flow.link_message == strings.IMAGE_NOT_ALLOWED
    ctl.open_system("fake-core")
    assert flow.take_notice() is Notice.NOT_ALLOWED and flow.source is None


# -- AllowedImages and DefaultImage: moving ----------------------------
def moving(policy):
    flow = MigrateFlow(rules=Rules(policy, platform=PLATFORM))
    flow.probed("", load_offers())
    return flow


@pytest.mark.parametrize("entry", ["yellowfin-kde", KDE_REF, KDE])
def test_move_offers_are_limited(entry):
    flow = moving(only(entry))
    assert [o.id for o in flow.visible_offers] == ["yellowfin-kde"]
    assert moving(only("no-such-image")).visible_offers == []


def test_a_migrate_link_to_an_image_that_is_not_allowed():
    flow = moving(only("yellowfin-kde"))
    flow.take_notice()
    flow.set_link("bluefin")
    assert flow.take_notice() == strings.IMAGE_NOT_ALLOWED
    assert flow.linked_offer is None and flow.usb_only_offer is None


def test_the_move_checks_again_at_selection_and_at_the_start():
    flow = moving(Policy())
    offer = next(o for o in flow.offers if o.id == "bluefin")
    flow.rules.policy = only("yellowfin-kde")
    assert not flow.select(offer) and flow.step is MigrateStep.CHOOSE
    for policy, message in ((only("yellowfin-kde"), strings.IMAGE_NOT_ALLOWED), (MIGRATE_OFF, strings.TURNED_OFF)):
        flow = moving(Policy())
        flow.selected, flow.step = offer, MigrateStep.CONFIRM
        flow.rules.policy = policy
        ctl = MigrateController(flow, Host())
        ctl._rebase = lambda *_: pytest.fail("the move started")
        ctl.start("migrate")
        assert flow.step is MigrateStep.CONFIRM and flow.take_notice() == message


@pytest.mark.parametrize("default", ["yellowfin-kde", KDE_REF, KDE])
def test_the_default_image_is_preselected_for_writing(default):
    offered = App(Policy(default_image=default)).flow.offered
    assert offered.default_target == KDE


@pytest.mark.parametrize("policy", [Policy(default_image="no-such"), only(GNOME, default="yellowfin-kde")])
def test_a_default_that_is_not_offered_or_allowed_has_no_effect(policy):
    assert App(policy).flow.offered.default_target == GNOME
    assert moving(policy).default_offer is None


def test_the_default_image_comes_first_for_moving():
    flow = moving(Policy(default_image="yellowfin-kde"))
    assert flow.default_offer.id == "yellowfin-kde" and flow.visible_offers[0] == flow.default_offer


# -- every form of an entry, for every caller --------------------------
FORMS = [KDE, KDE_REF, "yellowfin-kde", "tuna-os/yellowfin:kde"]


@pytest.mark.parametrize("entry", FORMS)
def test_every_form_counts_without_a_target_of_the_writer(tmp_path, entry):
    rules = Rules(only(entry), platform="linux/amd64")
    assert rules.allows(KDE_REF) and not rules.allows(GNOME_REF)
    flow = Flow(rules=rules)
    flow.catalog_loaded(catalog())
    signed = Source(label="x", save_name="x.iso", image=KDE_REF, ref=KDE_REF)
    listing = Source(label="x", save_name="x.iso", bootables="fake/kde", ref=KDE_REF)
    for source in (signed, listing, load_request(request(tmp_path, image=KDE_REF))):
        assert flow.refusal(source) is None


@pytest.mark.parametrize("default", FORMS)
def test_every_form_of_the_default_image_for_moving(default):
    assert moving(Policy(default_image=default)).default_offer.id == "yellowfin-kde"


@pytest.mark.parametrize("entry", ["yellowfin:kde:linux/arm64", "yellowfin:kde:linux/amd64/v2"])
def test_a_target_id_of_another_platform(entry):
    rules = Rules(only(entry), platform="linux/amd64")
    assert rules.allows(KDE_REF) is entry.startswith("yellowfin:kde:linux/amd64")


def test_the_image_of_every_target_id_is_the_helpers():
    helper = os.path.join(os.path.dirname(os.path.dirname(HERE)), "helper", "internal", "catalog")
    with open(os.path.join(helper, "embedded", "catalog-snapshot.json"), encoding="utf-8") as fh:
        pairs = [(t["targetKey"], t["publication"]["ref"]) for t in json.load(fh)["targets"]]
    with open(os.path.join(helper, "siblings.go"), encoding="utf-8") as fh:
        go = fh.read()
    siblings = list(zip(re.findall(r'\bID:\s+"([^"]+:[^"]+)"', go), re.findall(r'\bImage:\s+"([^"]+)"', go)))
    assert pairs and siblings
    for target_id, ref in pairs + siblings:
        assert Rules(only(target_id), platform=target_id.split(":")[2]).allows(ref), target_id


# -- references without a tag ------------------------------------------
@pytest.mark.parametrize("entry,typed", [
    ("ghcr.io/fake/own-os", "ghcr.io/fake/own-os"),
    ("ghcr.io/fake/own-os", "ghcr.io/fake/own-os:latest"),
    ("ghcr.io/fake/own-os:latest", "ghcr.io/fake/own-os"),
    ("fake/own-os", "ghcr.io/fake/own-os"),
])
def test_a_reference_without_a_tag_means_latest(tmp_path, entry, typed):
    flow, ctl = controller(tmp_path)
    flow.rules.policy = only(entry)
    flow.catalog_loaded(catalog())
    assert flow.can_type_image
    ran = []
    ctl._spawn = lambda args, *_a, **_k: ran.append(args) or object()
    ctl.open_image(typed, "fake/own-os")
    assert ran and flow.take_notice() is Notice.IMAGE_CHECKING
    assert flow.refusal(load_request(request(tmp_path, image=typed))) is None
    assert not flow.rules.allows("ghcr.io/fake/own-os:other")


def test_the_typed_image_entry_agrees_with_the_check():
    # A target of another platform does not make its image one to type here.
    app = App(loaded_catalog=False)
    app.rules.load(only("yellowfin:kde:linux/arm64"))
    app.flow.catalog_loaded(Catalog([], [], [target("yellowfin:kde:linux/arm64", KDE_REF)]))
    assert not app.flow.can_type_image


# -- why nothing is offered --------------------------------------------
def test_an_empty_move_list_blames_the_policy_only_when_it_is_the_cause():
    flow = moving(only("no-such-image"))
    assert flow.visible_offers == [] and flow.none_allowed
    flow = MigrateFlow(rules=Rules(only("bluefin")))
    flow.probed("ghcr.io/ublue-os/bluefin:stable", load_offers())
    assert flow.visible_offers == [] and not flow.none_allowed
    flow = MigrateFlow(rules=Rules(only("dakota")))
    flow.probed(None, load_offers(), package_host=True)
    assert flow.visible_offers == [] and not flow.none_allowed
    assert not moving(Policy()).none_allowed


def test_an_empty_first_step_blames_the_policy_only_when_it_is_the_cause():
    assert App(only("no-such-image")).flow.nothing_allowed("linux/amd64")
    assert not App(only(KDE)).flow.nothing_allowed("linux/amd64")
    assert not App(only(KDE)).flow.nothing_allowed("linux/arm64")  # the catalog has nothing there
    assert not App(Policy()).flow.nothing_allowed("linux/amd64")


# -- the default of another platform -----------------------------------
@pytest.mark.parametrize("default", ["yellowfin:kde:linux/amd64", "yellowfin-kde", KDE_REF])
def test_a_default_that_this_platform_does_not_offer_has_no_effect(default):
    arm = [target("yellowfin:gnome:linux/arm64", GNOME_REF), target("bonito:kde:linux/arm64", "ghcr.io/x/bonito:kde")]
    flow = Flow(rules=Rules(Policy(default_image=default), platform="linux/arm64"))
    flow.catalog_loaded(Catalog(catalog().desktops, [], [target(KDE, KDE_REF), *arm], default_target=arm[0].id))
    assert flow.offered.default_target == arm[0].id


# -- a request file that pins what installs ----------------------------
OTHER = "sha256:" + "c" * 64


@pytest.mark.parametrize("fields", [
    {"resolvedInputs": {"platformManifestDigest": OTHER}},
    {"resolvedInputs": {"indexDigest": OTHER}},
    {"resolvedInputs": {"liveOverlayDigest": OTHER}},
    {"resolvedInputs": {"PlatformManifestDigest": OTHER}},
    {"registry": "https://registry.example"},
])
def test_a_request_file_cannot_pin_what_installs_under_a_limit(tmp_path, fields):
    source = load_request(request(tmp_path, image=KDE_REF, **fields))
    for policy, refused in ((only(KDE_REF), Notice.NOT_ALLOWED), (Policy(), None)):
        flow = Flow(rules=Rules(policy))
        flow.catalog_loaded(catalog())
        assert flow.refusal(source) is refused


@pytest.mark.parametrize("fields", [
    {"resolvedInputs": {"platformManifestDigest": "", "indexDigest": ""}},
    {"resolvedInputs": {}},
    {"registry": "https://relay.tunaos.org"},
    {"registry": "https://ghcr.io/"},
])
def test_a_request_file_that_pins_nothing(tmp_path, fields):
    flow = Flow(rules=Rules(only(KDE_REF)))
    flow.catalog_loaded(catalog())
    assert flow.refusal(load_request(request(tmp_path, image=KDE_REF, **fields))) is None


@pytest.mark.parametrize("key", ["Registry", "ResolvedInputs", "resolvedinputs"])
def test_a_request_file_with_a_pin_key_that_the_helper_reads_differently(tmp_path, key):
    with pytest.raises(ValueError):
        load_request(request(tmp_path, image=KDE_REF, **{key: ""}))


def test_a_request_file_with_the_cell_of_another_allowed_image(tmp_path):
    flow = Flow(rules=Rules(only(KDE_REF, GNOME_REF)))
    flow.catalog_loaded(catalog(PIN))
    source = load_request(request(tmp_path, image=GNOME_REF, cell=PIN.ref, digest=DIGEST))
    assert flow.refusal(source) is Notice.NOT_ALLOWED


# -- with the catalog's test results ------------------------------------
def test_the_limit_keeps_the_test_results():
    full = catalog()
    full.withheld, full.tested_on = {"x:gnome:linux/amd64": "It failed."}, date(2026, 12, 1)
    flow = Flow(rules=Rules(only(KDE)))
    flow.catalog_loaded(full)
    assert flow.offered.withheld == full.withheld and flow.offered.tested_on == full.tested_on


def test_an_untested_default_image_is_still_preselected():
    full = catalog()
    full.targets = tuple(replace(t, untested=t.id == KDE) for t in full.targets)
    full.bases = (Base("yellowfin", "Yellowfin"),)
    flow = Flow(rules=Rules(Policy(default_image=KDE), platform="linux/amd64"))
    flow.catalog_loaded(full)
    offered = flow.offered
    assert offered.default_desktop("linux/amd64") == "kde"
    assert offered.default_base_for("kde", "linux/amd64") == "yellowfin"


# -- a request file that the helper reads differently -------------------
@pytest.mark.parametrize("fields", [
    # Python keeps the last value; Go leaves a string as it is on null.
    f'"image": "{KDE_REF}", "cell": "ghcr.io/x/other:y", "cell": null',
    f'"image": "{GNOME_REF}", "image": null',
    f'"image": "{KDE_REF}", "registry": "https://registry.example", "registry": null',
    f'"image": "{KDE_REF}", "resolvedInputs": {{"indexDigest": "{DIGEST}", "indexDigest": null}}',
])
def test_a_request_file_with_a_repeated_key(tmp_path, fields):
    path = tmp_path / "request.json"
    path.write_text(f'{{"schemaVersion": 1, {fields}}}', encoding="utf-8")
    with pytest.raises(ValueError):
        load_request(str(path))


def test_a_request_file_nested_too_deep(tmp_path):
    path = tmp_path / "request.json"
    path.write_text("[" * 100_000, encoding="utf-8")
    with pytest.raises(ValueError):
        load_request(str(path))


def test_a_request_file_that_gained_a_repeated_key_is_refused_at_the_start(tmp_path):
    flow = Flow(rules=Rules(only(KDE_REF)))
    flow.catalog_loaded(catalog())
    path = request(tmp_path, image=KDE_REF)
    flow.choose(load_request(path))
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(f'{{"schemaVersion": 1, "image": "{KDE_REF}", "cell": "ghcr.io/x/other:y", "cell": null}}')
    assert not flow.start(FileDestination(str(tmp_path / "out.iso")))
    assert flow.take_notice() is Notice.NOT_ALLOWED and flow.step is Step.DESTINATION


def test_the_typed_image_entry_does_not_count_a_withheld_target():
    # It is not in the list, and the helper still reads it as a TunaOS image.
    held = catalog()
    held.withheld = {"skipjack:kde:linux/amd64": "It failed."}
    app = App(only("ghcr.io/tuna-os/skipjack:kde"), loaded_catalog=False)
    app.flow.catalog_loaded(held)
    assert not app.flow.can_type_image
