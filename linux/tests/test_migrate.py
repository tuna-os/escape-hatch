""""Move this computer to a new system": parsers, MigrateFlow, and the
MigrateController against a fake host (tests/fake_host.py) on a real GLib
main loop. The controller runs its real command lines; only the host
programs are fake."""

import json
import os
import re
from pathlib import Path

import pytest
from gi.repository import GLib

from conftest import HERE
from tunaos_media_writer import migrate, strings
from tunaos_media_writer.host import FLATPAK_INFO, PCI_DEVICES, Host
from tunaos_media_writer.migrate import (
    RUN_STAGE_COUNT,
    DesktopChange,
    Failure,
    HostKind,
    InvalidTransition,
    MigrateFlow,
    MigrateStep,
    Offer,
    PlanResult,
    ScanResult,
    Unavailable,
    WayBack,
    booted_image,
    classify_failure,
    failure_reason,
    load_offers,
    nvidia_gpus,
    package_source,
    parse_package_readiness,
    parse_scan,
    parse_bootc_way_back,
    parse_way_back,
    plan_implemented,
    plan_route,
    resolve_linked_image,
    run_stage,
    scan_progress,
    parse_host_report,
)
from tunaos_media_writer.migrate_controller import MigrateController
from tunaos_media_writer.policy import Policy
from tunaos_media_writer.rules import Rules

import fake_host

REPO = os.path.dirname(os.path.dirname(HERE))
ROOT_CATALOG = os.path.join(REPO, "catalog", "catalog.json")
CHECKOUT_COPY = os.path.join(os.path.dirname(HERE), "tunaos_media_writer", "data", "catalog.json")
BOOTC_MIGRATE_SOURCES = os.path.join(REPO, "bootc-migrate", "catalog", "sources.json")
BLUEFIN = "ghcr.io/ublue-os/bluefin:stable"
DAKOTA = "ghcr.io/projectbluefin/dakota:stable"
BLUEFIN_TITLE = next(o.title for o in load_offers() if o.image_ref == BLUEFIN)


# -- the embedded catalog ----------------------------------------------
@pytest.mark.parametrize("copy", [CHECKOUT_COPY, migrate.CATALOG_PATH], ids=["checkout", "imported"])
def test_embedded_catalog_is_the_repository_catalog(copy):
    """The app offers exactly what catalog/catalog.json says: the copy it
    reads must be byte-for-byte the shared catalog."""
    with open(ROOT_CATALOG, "rb") as root, open(copy, "rb") as embedded:
        assert embedded.read() == root.read(), f"{copy} differs from catalog/catalog.json; copy it again"


def test_catalog_backends_agree_with_bootc_migrate_sources():
    """bootc-migrate/catalog/sources.json is the second hand-edited list of
    the same images, and its `backend` picks the route the bootc-migrate TUI
    takes. Here `backend` decides what a package host is offered. The two
    files must not disagree about an image both of them list."""
    with open(ROOT_CATALOG, encoding="utf-8") as fh:
        ours = {e["platforms"]["linux"]["imageRef"]: e["backend"]
                for e in json.load(fh)["entries"] if "linux" in e["platforms"]}
    with open(BOOTC_MIGRATE_SOURCES, encoding="utf-8") as fh:
        theirs = {i["image"]: i["backend"] for i in json.load(fh)["images"]}
    shared = sorted(set(ours) & set(theirs))
    assert shared, "the two catalogs no longer share an image; is this test still needed?"
    disagree = {ref: (ours[ref], theirs[ref]) for ref in shared if ours[ref] != theirs[ref]}
    assert not disagree, f"backend differs (catalog/catalog.json, bootc-migrate/catalog/sources.json): {disagree}"


def test_an_entry_without_a_linux_block_is_not_offered(tmp_path):
    with open(ROOT_CATALOG, encoding="utf-8") as fh:
        data = json.load(fh)
    hidden = next(e for e in data["entries"] if "linux" in e["platforms"])
    del hidden["platforms"]["linux"]
    path = tmp_path / "catalog.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    ids = [o.id for o in load_offers(str(path))]
    assert ids and hidden["id"] not in ids


def test_offers_are_the_entries_with_a_linux_block():
    with open(ROOT_CATALOG, encoding="utf-8") as fh:
        entries = json.load(fh)["entries"]
    expected = [(e["id"], e["platforms"]["linux"]["imageRef"]) for e in entries
                if "linux" in e["platforms"] and "held" not in e]
    offers = load_offers()
    assert [(o.id, o.image_ref) for o in offers] == expected
    assert expected
    # Every row of the list can be told apart (TunaOS GNOME on Fedora vs on AlmaLinux).
    assert all(o.name for o in offers) and len({(o.title, o.subtitle) for o in offers}) == len(offers)


def test_offers_name_the_desktop_first_for_tunaos_and_the_product_otherwise():
    """The display rule in catalog/README.md."""
    by_id = {o.id: o for o in load_offers()}
    bonito, bluefin, ohio = by_id["bonito-gnome"], by_id["bluefin"], by_id["ohio"]
    assert (bonito.title, bonito.subtitle) == ("TunaOS GNOME (Fedora base)", "Based on Fedora 44")
    assert (bluefin.title, bluefin.subtitle) == ("Bluefin Classic", "GNOME, based on Universal Blue (Fedora)")
    assert ohio.title == "TunaOS Tuna Desktop"
    # The code name is small print only: never in the title or the subtitle.
    assert "Bonito" in bonito.code_name and bluefin.code_name == ""
    for offer in by_id.values():
        if offer.tunaos:
            assert offer.name not in offer.title + offer.subtitle, offer.id
    tuna = Offer("x", "Marlin", "", "ghcr.io/tuna-os/marlin:niri", desktop_name="Niri", base="Arch Linux")
    assert (tuna.title, tuna.subtitle) == ("TunaOS Niri", "Based on Arch Linux")
    bare = Offer("x", "Marlin", "", "ghcr.io/tuna-os/marlin:niri")
    assert (bare.title, bare.subtitle, bare.code_name) == ("TunaOS Marlin", "", "")
    other = Offer("x", "Bluefin", "", DAKOTA, desktop_name="GNOME")
    assert (other.title, other.subtitle) == ("Bluefin", "GNOME")
    assert Offer("x", "Bluefin", "", DAKOTA, base="Fedora").subtitle == "Based on Fedora"


def test_offer_titles_are_unique():
    """One title per system: a shared desktop carries the short base."""
    titles = [o.title for o in load_offers()]
    assert len(titles) == len(set(titles)), titles


# -- parsers -------------------------------------------------------------
def test_booted_image():
    status = {"status": {"booted": {"image": {"image": {"image": BLUEFIN, "transport": "registry"}}}}}
    assert booted_image(json.dumps(status)) == BLUEFIN
    assert booted_image(json.dumps({"status": {"booted": {"image": None}}})) == ""
    assert booted_image(json.dumps({"status": {"booted": None}})) is None
    assert booted_image(json.dumps({"apiVersion": "org.containers.bootc/v1"})) is None
    assert booted_image("not json") is None
    assert booted_image("[]") is None


def test_parse_scan_reads_the_verdict_and_its_reasons():
    result = parse_scan(json.dumps({"compatible": False, "issues": ["one", "two"], "hardware": None}))
    assert result.compatible is False
    assert result.reasons == ("one", "two")
    assert parse_scan('{"compatible": true}') == ScanResult(True)
    for bad in ("", "Scanning target image x...", "[]", "{}", '{"compatible": "yes"}'):
        assert parse_scan(bad).compatible is None


def test_parse_scan_reads_what_the_move_changes():
    def scan(**extra):
        return parse_scan(json.dumps({"compatible": True, "issues": [], **extra}))

    assert [scan(base_change=c).base_change for c in ("none", "base", "family", "unknown")] == [
        False, True, True, False]
    assert scan(desktop_change={"from": "gnome", "to": "kde"}).desktop_change == DesktopChange("GNOME", "KDE Plasma")
    assert scan(desktop_change=None).desktop_change is None
    assert scan(hardware={"findings": [
        {"severity": "warning", "subject": "a", "detail": "b"},
        {"severity": "blocking", "subject": "GPU", "detail": "no driver"},
    ]}).hardware == ("GPU: no driver",)


def test_plan_route():
    assert plan_route("Source: x\nRoute: ostree -> composefs via CoreMigration (implemented)") == ("ostree", "composefs")
    assert plan_route("nothing") is None


def test_scan_progress():
    assert [scan_progress(line) for line in ("[scan] 0%", "[scan] 42%", "[scan] 100%", "[scan] x", "42%")] == [
        0, 42, 100, None, None]


def test_plan_implemented():
    assert plan_implemented("Route: ostree -> composefs via CoreMigration (implemented)\nPhases: a")
    assert not plan_implemented("Route: composefs -> ostree via X (planned, not yet implemented)")
    assert not plan_implemented("")


# -- the flow ------------------------------------------------------------
OFFERS = [Offer("bluefin", "Bluefin", "", BLUEFIN), Offer("dakota", "Dakota", "", DAKOTA)]


def test_flow_hides_the_booted_image():
    flow = MigrateFlow()
    flow.probed(BLUEFIN, OFFERS)
    assert flow.step is MigrateStep.CHOOSE
    assert [o.id for o in flow.visible_offers] == ["dakota"]


def test_only_a_run_from_the_linux_app_proves_a_system(tmp_path):
    """Results on Windows and macOS say nothing about a move from Linux."""
    path = tmp_path / "catalog.json"
    path.write_text(json.dumps({"entries": [
        {"id": "windows", "platforms": {"windows-x86_64": {"status": "green"}, "linux": {"imageRef": "a"}}},
        {"id": "macos", "platforms": {"macos-arm64": {"verified": True}, "linux": {"imageRef": "b"}}},
        {"id": "linux", "platforms": {"linux": {"imageRef": "c", "proven": [{"host": "bootc", "ref": "r"}]}}},
    ]}))
    flow = MigrateFlow()
    flow.probed("", load_offers(str(path)))
    assert [o.id for o in flow.visible_offers] == ["linux", "windows", "macos"]
    assert [flow.experimental(o) for o in flow.visible_offers] == [False, True, True]


@pytest.mark.parametrize("booted, proven, unproven", [
    ("", "rebased", "switched"),  # a bootc host
    (None, "switched", "rebased"),  # a package host
])
def test_a_result_counts_for_its_own_kind_of_computer_only(booted, proven, unproven):
    offers = [Offer("switched", "S", "", "s", backend="ostree", proven=frozenset({HostKind.PACKAGE})),
              Offer("rebased", "R", "", "r", backend="ostree", proven=frozenset({HostKind.BOOTC}))]
    flow = MigrateFlow()
    flow.probed(booted, offers, package_host=booted is None)
    assert [o.id for o in flow.visible_offers] == [proven, unproven]
    assert [flow.experimental(o) for o in flow.visible_offers] == [False, True]


def test_offers_list_proven_systems_first_and_experimental_ones_last():
    bootc = frozenset({HostKind.BOOTC})
    offers = [Offer("dakota", "Dakota", "", DAKOTA),
              Offer("bluefin", "Bluefin", "", BLUEFIN, proven=bootc),
              Offer("grouper", "Grouper", "", "g"),
              Offer("bonito", "Bonito", "", "b", proven=bootc)]
    flow = MigrateFlow()
    flow.probed("", offers)
    assert [o.id for o in flow.visible_offers] == ["bluefin", "bonito", "dakota", "grouper"]
    assert [flow.experimental(o) for o in flow.visible_offers] == [False, False, True, True]


@pytest.mark.parametrize("booted, proven", [(BLUEFIN, ["dakota"]), (None, ["bonito-gnome"])])
def test_shipped_catalog_offers_experimental_systems_after_the_rest(booted, proven):
    flow = MigrateFlow()
    flow.probed(booted, load_offers(), package_host=booted is None)
    experimental = [flow.experimental(o) for o in flow.visible_offers]
    assert experimental == sorted(experimental)
    assert [o.id for o in flow.visible_offers if not flow.experimental(o)] == proven


@pytest.mark.parametrize("booted, link, rules, shown", [
    (BLUEFIN, "", {}, True),  # a proven system to list
    (DAKOTA, "", {}, False),  # the proven system runs already
    (BLUEFIN, "dakota", {}, False),  # a link puts it in the group on top
    (BLUEFIN, "", {"default_image": "dakota"}, False),  # so does DefaultImage
    (BLUEFIN, "", {"allowed_images": frozenset({"bluefin-lts"})}, False),  # only unproven ones are allowed
    (BLUEFIN, "", {"allowed_images": frozenset()}, True),  # the "no systems" row
])
def test_the_group_for_this_computer_has_no_heading_without_a_row(booted, link, rules, shown):
    offers = [Offer("dakota", "Dakota", "", DAKOTA, proven=frozenset({HostKind.BOOTC})),
              Offer("bluefin-lts", "Bluefin LTS", "", "l")]
    flow = MigrateFlow()
    flow.rules = Rules(Policy(**rules))
    if link:
        flow.set_link(link)
    flow.probed(booted, offers)
    assert flow.shows_offers_group is shown


def test_a_held_entry_is_not_offered(tmp_path):
    with open(ROOT_CATALOG, encoding="utf-8") as fh:
        data = json.load(fh)
    dakota = next(e for e in data["entries"] if e["id"] == "dakota")
    path = tmp_path / "catalog.json"
    path.write_text(json.dumps(data))
    assert "dakota" in [o.id for o in load_offers(str(path))]
    dakota["held"] = "no tag yet"
    path.write_text(json.dumps(data))
    assert "dakota" not in [o.id for o in load_offers(str(path))]


# -- NVIDIA steering (#336) ----------------------------------------------
OHIO = "ghcr.io/tuna-os/ohio:stable"
OHIO_NVIDIA = "ghcr.io/tuna-os/ohio-nvidia:stable"
RTX_4090, GTX_1650, GTX_1080 = 0x2684, 0x1F82, 0x1B80


def pci_device(root, name, vendor, device, pci_class):
    path = root / name
    path.mkdir(parents=True)
    for key, value in (("vendor", vendor), ("device", device), ("class", pci_class)):
        (path / key).write_text(f"0x{value:0{6 if key == 'class' else 4}x}\n")


def ohio_offers(tmp_path, released):
    """The shipped offers, with ohio-nvidia held or released."""
    with open(ROOT_CATALOG, encoding="utf-8") as fh:
        data = json.load(fh)
    entry = next(e for e in data["entries"] if e["id"] == "ohio-nvidia")
    entry.pop("held", None)
    if not released:
        entry["held"] = "no tag yet"
    path = tmp_path / "catalog.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return str(path)


def test_nvidia_gpus_reads_the_display_controllers(tmp_path):
    pci_device(tmp_path, "0000:00:02.0", 0x8086, 0xA7A0, 0x030000)  # Intel graphics
    pci_device(tmp_path, "0000:01:00.0", 0x10DE, RTX_4090, 0x030000)  # VGA
    pci_device(tmp_path, "0000:01:00.1", 0x10DE, 0x22BA, 0x040300)  # the card's own audio
    pci_device(tmp_path, "0000:02:00.0", 0x10DE, GTX_1080, 0x030200)  # 3D controller (a laptop)
    (tmp_path / "0000:03:00.0").mkdir()  # nothing readable
    pci_device(tmp_path, "0000:04:00.0", 0x10DE, GTX_1650, 0x030000)
    (tmp_path / "0000:04:00.0" / "device").write_text("garbage")
    assert nvidia_gpus(str(tmp_path)) == (RTX_4090, GTX_1080)
    assert nvidia_gpus(str(tmp_path / "missing")) == ()


@pytest.mark.skipif(not os.path.exists(FLATPAK_INFO), reason="only the Flatpak sandbox can hide /sys")
def test_the_sandbox_shows_the_pci_devices():
    os.listdir(PCI_DEVICES)


@pytest.mark.parametrize("gpus, released, warned, nvidia_first, nvidia_warned", [
    ((), True, False, False, False),
    ((RTX_4090,), True, True, True, False),
    ((GTX_1650,), True, True, True, False),
    ((GTX_1080,), True, True, False, True),
    ((RTX_4090, GTX_1080), True, True, False, True),
    ((RTX_4090,), False, True, None, None),
], ids=["no-nvidia", "rtx", "gtx-16", "older", "mixed", "held"])
def test_nvidia_computer_is_steered_from_ohio(tmp_path, gpus, released, warned, nvidia_first, nvidia_warned):
    flow = MigrateFlow()
    flow.probed(BLUEFIN, load_offers(ohio_offers(tmp_path, released)), nvidia_gpus=gpus)
    offers = {o.image_ref: o for o in flow.visible_offers}
    refs = list(offers)
    warning = flow.gpu_warning(offers[OHIO])
    assert bool(warning) is warned
    # Only an Ohio system gets a warning.
    assert not [ref for ref in refs if ref not in (OHIO, OHIO_NVIDIA) and flow.gpu_warning(offers[ref])]
    if not released:
        assert OHIO_NVIDIA not in offers
        assert "(NVIDIA)" not in warning  # never point at a system that is not in the list
        return
    nvidia = offers[OHIO_NVIDIA]
    assert (refs.index(OHIO_NVIDIA) < refs.index(OHIO)) is nvidia_first
    assert bool(flow.gpu_warning(nvidia)) is nvidia_warned
    assert (nvidia.title in warning) is nvidia_first
    experimental = [flow.experimental(o) for o in flow.visible_offers]
    assert experimental == sorted(experimental)


def test_ohio_warning_does_not_name_the_system_that_runs(tmp_path):
    """Ohio (NVIDIA) is booted, so it is not in the list."""
    flow = MigrateFlow()
    flow.probed(OHIO_NVIDIA, load_offers(ohio_offers(tmp_path, True)), nvidia_gpus=(RTX_4090,))
    warning = flow.gpu_warning(next(o for o in flow.visible_offers if o.image_ref == OHIO))
    assert warning and "(NVIDIA)" not in warning


def test_classify_failure():
    assert classify_failure("No space left on device (os error 28)") is Failure.NO_SPACE
    assert classify_failure("Error: failed to fetch manifest: dns error") is Failure.NETWORK
    assert classify_failure("Error: deploy failed") is Failure.OTHER
    assert classify_failure("") is Failure.OTHER


def test_failure_reason_is_the_whole_report():
    stderr = ["Warning: the first try timed out", "Error: image x is not signed by a trusted signer", "",
              "Caused by:", "    no signature"]
    reason = failure_reason(stderr)
    assert reason.splitlines() == ["Error: image x is not signed by a trusted signer", "Caused by:", "no signature"]
    assert classify_failure(reason) is Failure.SIGNATURE  # not the network warning above it
    assert failure_reason(["one", "two", ""]) == "two"
    assert failure_reason([]) == ""


def test_run_stage_follows_both_routes_markers():
    assert [run_stage(line) for line in (
        "Route: ostree -> composefs via CoreMigration (implemented)",
        "Pulling target image: ghcr.io/x...",
        "[phase2] GET blob",
        "[deploy] bootc install to-existing-root",
        "[phase4] pruned 2 dangling /etc symlink(s)",
        "[phase5] Rebuilding composefs initrd with x support...",
        "Bootloader: systemd-boot",
        "[boot-txn] none",
        "something else",
    )] == [0, 1, 1, 2, 2, 3, 3, None, None]
    assert RUN_STAGE_COUNT == len(strings.MIGRATE_STAGES)


def running_flow(flow=None, package_host=False):
    """A flow with a move running: a new one, or flow after a failed move."""
    if flow is None:
        flow = MigrateFlow()
    if flow.step is MigrateStep.FAILED:
        flow.back()
    else:
        flow.probed(None if package_host else BLUEFIN, load_offers(), package_host=package_host)
    flow.select(flow.visible_offers[0])
    flow.scanned(ScanResult(True))
    flow.planned(PlanResult("", True))
    flow.proceed()
    flow.set_backup(migrate.BackupState.WAIVED)
    flow.start(migrate.CONFIRM_WORD)
    return flow


def failed_flow(failure, *lines, flow=None, error="Error: x", package_host=False):
    flow = running_flow(flow, package_host)
    for line in lines:
        flow.output(line)
    flow.finished(False, error, failure)
    return flow


def assert_unsure(flow):
    body = flow.failure_text[1]
    assert strings.MIGRATE_OLD_SYSTEM_UNSURE in body
    assert strings.MIGRATE_OLD_SYSTEM_STARTS not in body


def assert_starts(flow):
    body = flow.failure_text[1]
    assert strings.MIGRATE_OLD_SYSTEM_STARTS in body
    assert strings.MIGRATE_OLD_SYSTEM_UNSURE not in body


SWITCHING = "Staging deployment of ghcr.io/x/y@sha256:0 via `bootc switch`..."
SWITCH_FAILED = "Error: bootc switch ghcr.io/x/y@sha256:0 failed (exit exit status: 1)"
LATE = "Staged deployment verified: ghcr.io/x/y:z"


@pytest.mark.parametrize("failure", list(migrate.Failure))
def test_a_failure_before_the_install_says_the_old_system_still_starts(failure):
    body = failed_flow(failure, "Pulling ghcr.io/x/y:z").failure_text[1]
    assert strings.MIGRATE_OLD_SYSTEM_STARTS in body
    assert strings.MIGRATE_OLD_SYSTEM_UNSURE not in body


@pytest.mark.parametrize("line", [
    "[deploy] bootc install to-existing-root",
    "=== Step 3/8 · Boot snapshot: /boot ===",  # the package route empties /boot from here
    "Staged deployment verified: ghcr.io/x/y:z",  # ostree: the new system starts next
    "Finalizing the staged deployment now (writing the bootloader entries)...",
    "[phase5] Rebuilding composefs initrd with systemd-boot support...",  # the boot menu stage
])
@pytest.mark.parametrize("failure", [migrate.Failure.NO_SPACE, migrate.Failure.OTHER])
def test_a_failure_from_the_install_on_promises_nothing(failure, line):
    body = failed_flow(failure, line).failure_text[1]
    assert strings.MIGRATE_OLD_SYSTEM_UNSURE in body
    assert strings.MIGRATE_OLD_SYSTEM_STARTS not in body


@pytest.mark.parametrize("error", [
    "Error: bootc status failed after switch: x",
    "Error: failed to execute bootc status: x",
    "Error: parsing bootc status json: x",
    "Error: bootc switch staged 'a' but the requested target was 'b'",
    "Error: no staged deployment found after bootc switch",
    "Error: waiting for bootc switch",
    "Error: writing bootc switch progress",
    "",  # the tool was killed
])
def test_a_failure_after_the_switch_began_promises_nothing(error):
    assert_unsure(failed_flow(None, SWITCHING, error=error))


def test_a_switch_that_exits_with_an_error_promises_nothing():
    # bootc can stage the new system, then fail on a later step and exit non-zero.
    assert_unsure(failed_flow(None, SWITCHING, error=SWITCH_FAILED))


def test_a_retry_that_fails_early_still_promises_nothing():
    flow = failed_flow(None, LATE)
    assert_unsure(failed_flow(None, "Pulling ghcr.io/x/y:z", flow=flow))


@pytest.mark.parametrize("lines", [[LATE], [SWITCHING]])
def test_the_app_opened_again_still_promises_nothing(tmp_path, lines):
    state = str(tmp_path / "state" / "unfinished")
    running = running_flow(MigrateFlow(state_path=state))
    for line in lines:
        running.output(line)
    # The app closes during the move, then opens and fails early.
    assert_unsure(failed_flow(None, flow=MigrateFlow(state_path=state)))


def finished_flow(state, boot_id, *lines):
    flow = running_flow(MigrateFlow(state_path=str(state), boot_id=boot_id))
    for line in lines:
        flow.output(line)
    flow.finished(True)
    return flow


@pytest.mark.parametrize("package_host", [False, True])
@pytest.mark.parametrize("failure", [migrate.Failure.PERMISSION, migrate.Failure.INCOMPLETE,
                                     migrate.Failure.NETWORK])
def test_a_finished_move_that_waits_for_a_restart_promises_nothing(tmp_path, failure, package_host):
    state = tmp_path / "state" / "unfinished"
    finished_flow(state, "boot-1")
    # Restart Later, then the app opens again and the next move fails early.
    again = MigrateFlow(state_path=str(state), boot_id="boot-1")
    assert_unsure(failed_flow(failure, flow=again, package_host=package_host))


@pytest.mark.parametrize("earlier", [[], [LATE]])
def test_after_the_restart_a_finished_move_may_promise_again(tmp_path, earlier):
    state = tmp_path / "unfinished"
    if earlier:
        failed_flow(None, *earlier, flow=MigrateFlow(state_path=str(state), boot_id="boot-1"))
    finished_flow(state, "boot-1")
    assert_starts(failed_flow(None, flow=MigrateFlow(state_path=str(state), boot_id="boot-2")))
    assert not state.exists()


def test_a_failed_move_is_remembered_across_restarts(tmp_path):
    state = str(tmp_path / "unfinished")
    failed_flow(None, LATE, flow=MigrateFlow(state_path=state, boot_id="boot-1"))
    assert_unsure(failed_flow(None, flow=MigrateFlow(state_path=state, boot_id="boot-2")))


def test_a_failed_move_after_a_finished_one_outlasts_the_restart(tmp_path):
    state = str(tmp_path / "unfinished")
    finished_flow(state, "boot-1")
    failed_flow(None, LATE, flow=MigrateFlow(state_path=state, boot_id="boot-1"))
    assert_unsure(failed_flow(None, flow=MigrateFlow(state_path=state, boot_id="boot-2")))


def test_an_unknown_boot_keeps_the_record(tmp_path):
    state = str(tmp_path / "unfinished")
    finished_flow(state, "")
    assert_unsure(failed_flow(None, flow=MigrateFlow(state_path=state, boot_id="boot-2")))


def staged_status(staged):
    def entry(ref):
        return {"image": {"image": {"image": ref}}}

    return json.dumps({"status": {"booted": entry(BLUEFIN), "staged": staged and entry(staged)}})


@pytest.mark.parametrize("staged, other", [
    (None, False),
    (BLUEFIN, False),  # an ordinary update of the same system
    ("ghcr.io/x/other:stable", True),
])
def test_a_staged_system_is_another_one_when_its_image_differs(staged, other):
    assert migrate.stages_another_system(staged_status(staged)) is other


@pytest.mark.parametrize("status", ["", "[]", "{}", '{"status": null}'])
def test_a_status_without_a_staged_system(status):
    assert migrate.stages_another_system(status) is False


def test_a_staged_system_found_at_the_start_promises_nothing(tmp_path):
    state = tmp_path / "unfinished"
    flow = MigrateFlow(state_path=str(state))
    flow.another_system_staged()
    assert_unsure(failed_flow(None, flow=flow))
    assert not state.exists()  # bootc reports it again while it is there


def queued_status(rollback, queued=True):
    def entry(ref):
        return {"image": {"image": {"image": ref}}}

    return json.dumps({"status": {"booted": entry(BLUEFIN), "staged": None,
                                  "rollback": rollback and entry(rollback), "rollbackQueued": queued}})


@pytest.mark.parametrize("rollback", [
    "ghcr.io/x/other:stable",  # a finalized re-base
    BLUEFIN,  # `bootc rollback` to an earlier version of the same image
    None,  # composefs: the first boot entry is not the booted one
])
def test_a_queued_rollback_starts_another_system(rollback):
    assert migrate.stages_another_system(queued_status(rollback)) is True
    assert migrate.stages_another_system(queued_status(rollback, queued=False)) is False


def report(route, *lines):
    return "\n".join(["Migration status", f"  Route: {route}", *lines])


@pytest.mark.parametrize("output, composefs, package_host, pending", [
    (report("ostree -> composefs via CoreMigration",
            "  State: staged, not booted yet. Reboot to start the new system."), False, False, True),
    (report("ostree -> composefs via CoreMigration", "  Commit: available"), True, False, False),
    # A dedicated /var is not copied, so the report is live: no State line.
    (report("ostree -> composefs via CoreMigration",
            "  Commit: not applicable (booted the OSTree side; reboot into the composefs entry to commit)"),
     False, False, True),
    (report("composefs -> ostree via OstreeInstall"), True, False, True),
    (report("composefs -> ostree via OstreeInstall"), False, False, False),
    (report("package -> ostree via PackageInstall"), False, True, True),
    (report("package -> ostree via PackageInstall"), False, False, False),
    ("Migration status\n  Route: no migration has been staged here", False, True, False),
])
def test_a_report_of_a_move_that_has_not_started(output, composefs, package_host, pending):
    assert migrate.reports_move_not_started(output, composefs=composefs, package_host=package_host) is pending


@pytest.mark.parametrize("booted, composefs", [
    ({"composefs": {"verity": "0"}}, True), ({"composefs": None}, False), (None, False),
])
def test_the_booted_backend(booted, composefs):
    assert migrate.booted_composefs(json.dumps({"status": {"booted": booted}})) is composefs


def way_back_flow(state):
    flow = MigrateFlow(state_path=str(state), boot_id="boot-1")
    flow.probed(BLUEFIN, load_offers(), way_back=WayBack("Ubuntu"))
    return flow


def after_restart(state):
    return failed_flow(None, flow=MigrateFlow(state_path=str(state), boot_id="boot-2"))


@pytest.mark.parametrize("start", ["go_back_started", "remove_started"])
def test_quitting_during_a_change_of_the_previous_system_is_remembered(tmp_path, start):
    state = tmp_path / "unfinished"
    getattr(way_back_flow(state), start)()
    assert_unsure(after_restart(state))


def test_quitting_before_the_install_stage_is_remembered(tmp_path):
    # pkexec goes on without the app, so the move can still install.
    state = tmp_path / "unfinished"
    running_flow(MigrateFlow(state_path=str(state), boot_id="boot-1"))
    assert_unsure(after_restart(state))


def end_change(flow, how):
    if how == "go back, tool never ran":
        flow.go_back_started()
        flow.go_back_failed("x", changed=False)
    elif how == "remove, tool never ran":
        flow.remove_started()
        flow.remove_finished(False, "x", changed=False)
    elif how == "removed":
        flow.remove_started()
        flow.remove_finished(True, "x")
    else:  # a move that failed before the install stage
        running_flow(flow).output("Pulling ghcr.io/x/y:z")
        flow.finished(False, "Error: x")


HARMLESS = ["go back, tool never ran", "remove, tool never ran", "removed", "early move failure"]


def harmless_flow(state, how):
    if how == "early move failure":
        return MigrateFlow(state_path=str(state), boot_id="boot-1")
    return way_back_flow(state)


@pytest.mark.parametrize("how", HARMLESS)
def test_a_change_without_effect_leaves_no_record(tmp_path, how):
    state = tmp_path / "unfinished"
    end_change(harmless_flow(state, how), how)
    assert not state.exists()


@pytest.mark.parametrize("earlier", ["failed", "finished"])
@pytest.mark.parametrize("how", HARMLESS)
def test_a_change_without_effect_keeps_an_earlier_record(tmp_path, how, earlier):
    state = tmp_path / "unfinished"
    if earlier == "failed":
        failed_flow(None, LATE, flow=MigrateFlow(state_path=str(state), boot_id="boot-1"))
    else:
        finished_flow(state, "boot-1")
    record = state.read_text()
    flow = harmless_flow(state, how)
    end_change(flow, how)
    assert flow.unfinished
    assert state.read_text() == record


def test_after_going_back_and_the_restart_the_page_may_promise_again(tmp_path):
    state = tmp_path / "unfinished"
    flow = way_back_flow(state)
    flow.go_back_started()
    flow.go_back_finished()
    assert_unsure(failed_flow(None, flow=MigrateFlow(state_path=str(state), boot_id="boot-1")))
    finished_flow(state, "boot-1")
    assert_starts(after_restart(state))


@pytest.mark.parametrize("changed", [True, False])
@pytest.mark.parametrize("action", ["go back", "remove"])
def test_a_failed_change_of_the_previous_system_promises_nothing(action, changed):
    flow = MigrateFlow()
    flow.probed(BLUEFIN, load_offers(), way_back=WayBack("Ubuntu"))
    if action == "go back":
        flow.go_back_started()
        flow.go_back_failed("x", changed=changed)
    else:
        flow.remove_started()
        flow.remove_finished(False, "x", changed=changed)
    flow.select(flow.visible_offers[0])
    flow.scanned(ScanResult(True))
    flow.planned(PlanResult("", True))
    flow.proceed()
    flow.set_backup(migrate.BackupState.WAIVED)
    flow.start(migrate.CONFIRM_WORD)
    flow.finished(False, "Error: x")
    (assert_unsure if changed else assert_starts)(flow)


@pytest.mark.parametrize("lines", [[], [LATE]])
def test_the_page_names_technical_details_only_when_there_are_some(lines):
    texts = (strings.MIGRATE_SEND_DETAILS, strings.MIGRATE_PHOTO_DETAILS)
    body = failed_flow(migrate.Failure.OTHER, *lines, error="").failure_text[1]
    assert not any(text in body for text in texts)
    body = failed_flow(migrate.Failure.OTHER, *lines).failure_text[1]
    assert strings.MIGRATE_SEND_DETAILS in body
    assert (strings.MIGRATE_PHOTO_DETAILS in body) is bool(lines)


def test_an_unwritable_state_still_promises_nothing_in_this_run(tmp_path):
    (tmp_path / "file").write_text("")
    flow = failed_flow(None, LATE, flow=MigrateFlow(state_path=str(tmp_path / "file" / "unfinished")))
    assert_unsure(failed_flow(None, flow=flow))


@pytest.mark.parametrize("line", [
    "Error: Pending OSTree transaction detected: staged deployment (next boot will apply).",
    "  \u26a0 Pending OSTree transaction: stale transaction temp files in OSTree repo \u2014 aborting",
    "[boot-txn] existing transaction: phase=Begun, classification=needs-repair",
    "[boot-txn] existing transaction: phase=Prepared, classification=resumable",
    "[boot-txn] startup classification: in-progress (phase Committed, target ghcr.io/x/y:z)",
])
def test_unfinished_work_that_the_tool_reports_promises_nothing(line):
    assert_unsure(failed_flow(None, line))


@pytest.mark.parametrize("classification", ["complete", "failed"])
def test_a_settled_boot_transaction_counts_on_a_package_host_only(classification):
    line = f"[boot-txn] existing transaction: phase=Committed, classification={classification}"
    assert_starts(failed_flow(None, line))
    # There /boot is already replaced, whatever the journal calls the result.
    assert_unsure(failed_flow(None, line, package_host=True))


def test_an_unknown_failure_says_what_to_do_next():
    assert strings.MIGRATE_FAILED_NEXT in failed_flow(migrate.Failure.OTHER).failure_text[1]


def test_flow_confirmation_must_match():
    flow = MigrateFlow()
    flow.probed(BLUEFIN, OFFERS)
    flow.select(OFFERS[1])
    flow.scanned(migrate.ScanResult(True))
    flow.planned(migrate.PlanResult("Route: x (implemented)", True))
    flow.proceed()
    assert not flow.confirmation_matches("")
    assert not flow.confirmation_matches("Bluefin")
    assert flow.confirmation_matches(" dakota ") and flow.confirmation_matches("MIGRATE")
    with pytest.raises(InvalidTransition):
        flow.start("yes")
    assert flow.step is MigrateStep.CONFIRM


# -- the backup answer -------------------------------------------------------
BACKUP_SCHEMA = json.loads((Path(__file__).parents[2] / "catalog" / "schema" / "preflight.v1.schema.json")
                           .read_text(encoding="utf-8"))["properties"]["backup"]


def confirm_flow(flow=None):
    flow = flow or MigrateFlow()
    if flow.step is MigrateStep.PROBING:
        flow.probed(BLUEFIN, OFFERS)
    flow.select(OFFERS[1])
    flow.scanned(migrate.ScanResult(True))
    flow.planned(migrate.PlanResult("Route: x (implemented)", True))
    flow.proceed()
    return flow


def assert_backup_schema(backup, state):
    """The parts of the schema's backup definition, without jsonschema."""
    assert backup["state"] == state and state in BACKUP_SCHEMA["properties"]["state"]["enum"]
    assert set(backup) <= set(BACKUP_SCHEMA["properties"])
    required = set(BACKUP_SCHEMA["required"])
    for rule in BACKUP_SCHEMA["allOf"]:
        if state in rule["if"]["properties"]["state"]["enum"]:
            required |= set(rule["then"]["required"])
    assert required <= set(backup)
    for key, value in backup.items():
        values = value if isinstance(value, list) else [value]
        assert values and all(isinstance(item, str) and item.strip() for item in values), key


def assert_refused(flow):
    assert not flow.backup_answered
    with pytest.raises(InvalidTransition):
        flow.start(migrate.CONFIRM_WORD)
    assert flow.step is MigrateStep.CONFIRM


def test_the_move_does_not_start_before_the_backup_answer():
    flow = confirm_flow()
    assert flow.backup_state is migrate.BackupState.NOT_ANSWERED
    assert_backup_schema(flow.backup(), "not-answered")
    assert_refused(flow)


@pytest.mark.parametrize("where, opened", [("", False), ("", True), ("  ", True), ("USB drive", False)])
def test_an_incomplete_copy_is_not_confirmed(where, opened):
    flow = confirm_flow()
    flow.set_backup(migrate.BackupState.CONFIRMED, where, opened)
    assert_backup_schema(flow.backup(), "not-answered")
    assert_refused(flow)


def test_a_confirmed_copy_starts_the_move():
    flow = confirm_flow()
    flow.set_backup(migrate.BackupState.CONFIRMED, " USB drive ", True)
    assert_backup_schema(flow.backup(), "confirmed")
    assert flow.backup()["where"] == "USB drive"
    assert flow.start(migrate.CONFIRM_WORD) and flow.step is MigrateStep.RUNNING


def test_a_waived_backup_starts_the_move():
    flow = confirm_flow()
    flow.set_backup(migrate.BackupState.WAIVED)
    assert_backup_schema(flow.backup(), "waived")
    assert flow.start(migrate.CONFIRM_WORD) and flow.step is MigrateStep.RUNNING


def test_the_backup_answer_lasts_for_one_system_and_one_move():
    flow = confirm_flow()
    flow.set_backup(migrate.BackupState.CONFIRMED, "USB drive", True)
    flow.back()  # to the review of the same system
    flow.proceed()
    assert flow.backup_answered
    flow.back()
    flow.back()
    assert_refused(confirm_flow(flow))  # selected again
    flow.set_backup(migrate.BackupState.WAIVED)
    flow.start(migrate.CONFIRM_WORD)
    flow.finished(False, "Error: x")
    flow.back()
    assert_refused(confirm_flow(flow))


# -- the migrate link ------------------------------------------------------
DIGEST = "sha256:" + "a" * 64


def test_linked_image_resolves_by_entry_id():
    assert resolve_linked_image(OFFERS, "dakota") == (OFFERS[1], DAKOTA)


def test_linked_image_resolves_by_image_ref():
    assert resolve_linked_image(OFFERS, DAKOTA) == (OFFERS[1], DAKOTA)


def test_linked_image_never_takes_a_digest():
    # The move installs the catalog's tag, so the new system keeps its updates.
    assert resolve_linked_image(OFFERS, "ghcr.io/projectbluefin/dakota@" + DIGEST) is None


def test_linked_image_refuses_what_no_offer_names():
    assert resolve_linked_image(OFFERS, "ohio") is None
    assert resolve_linked_image(OFFERS, "ghcr.io/tuna-os/ohio:stable") is None
    assert resolve_linked_image(OFFERS, "ghcr.io/evil/dakota:stable") is None
    assert resolve_linked_image(OFFERS, "ghcr.io/projectbluefin/other:stable") is None
    assert resolve_linked_image(OFFERS, "ghcr.io/projectbluefin/dakota:other") is None


def test_linked_listing_finds_the_same_system_as_its_id():
    offers = load_offers(ROOT_CATALOG)
    by_id = resolve_linked_image(offers, "bazzite")
    assert by_id is not None
    assert resolve_linked_image(offers, "ublue-os/bazzite") == by_id
    assert resolve_linked_image(offers, "ublue-os/no-such-system") is None


def test_an_empty_listing_never_matches():
    assert resolve_linked_image(OFFERS, "") is None


def test_flow_refuses_an_unknown_listing_as_it_does_an_unknown_id():
    flow = MigrateFlow()
    flow.probed(BLUEFIN, OFFERS)
    flow.set_link("ublue-os/no-such-system")
    assert flow.linked_offer is None
    assert flow.take_notice() == strings.LINK_UNKNOWN_TARGET


def test_flow_marks_the_linked_offer_once_probed():
    flow = MigrateFlow()
    flow.set_link("dakota")
    assert flow.linked_offer is None  # nothing to match before the probe
    flow.probed(BLUEFIN, OFFERS)
    assert flow.step is MigrateStep.CHOOSE
    assert flow.linked_offer is OFFERS[1]
    assert flow.effective_image_ref(OFFERS[1]) == DAKOTA
    assert flow.effective_image_ref(OFFERS[0]) == BLUEFIN


def test_flow_resolves_a_link_set_on_the_choose_step():
    flow = MigrateFlow()
    flow.probed(BLUEFIN, OFFERS)
    flow.set_link(DAKOTA)
    assert flow.linked_offer is OFFERS[1]
    assert flow.effective_image_ref(OFFERS[1]) == DAKOTA


def test_flow_refuses_an_unknown_linked_image_and_says_so():
    flow = MigrateFlow()
    flow.probed(BLUEFIN, OFFERS)
    flow.set_link("ohio")
    assert flow.linked_offer is None
    assert flow.take_notice() == strings.LINK_UNKNOWN_TARGET
    assert flow.step is MigrateStep.CHOOSE


def test_flow_link_does_not_offer_the_booted_image():
    flow = MigrateFlow()
    flow.probed(BLUEFIN, OFFERS)
    flow.set_link("bluefin")
    assert flow.linked_offer is None
    assert flow.take_notice() == strings.MIGRATE_LINK_RUNNING.format(name="Bluefin")


def test_flow_link_to_a_system_this_host_cannot_reach_says_so():
    offers = [Offer("bluefin", "Bluefin", "", BLUEFIN, backend="ostree"),
              Offer("dakota", "Dakota", "", DAKOTA, backend="composefs")]
    flow = MigrateFlow()
    flow.set_link("dakota")
    flow.probed(None, offers, package_host=True)
    assert flow.linked_offer is None
    assert flow.take_notice() == strings.MIGRATE_LINK_USB_ONLY.format(name="Dakota")


@pytest.mark.parametrize("switch, notice", [
    ("keep", None), ("try", strings.MIGRATE_LINK_KEEPS_OLD), ("replace", strings.MIGRATE_LINK_KEEPS_OLD)])
def test_flow_link_with_a_switch_mode_the_app_lacks_says_so(switch, notice):
    flow = MigrateFlow()
    flow.probed(BLUEFIN, OFFERS)
    flow.set_link("dakota", switch)
    assert flow.linked_offer is OFFERS[1]
    assert (flow.take_notice() or None) == notice


def test_flow_picking_another_system_clears_the_link():
    flow = MigrateFlow()
    flow.probed(BLUEFIN, OFFERS)
    flow.set_link("dakota")
    assert flow.linked_offer is OFFERS[1]
    flow.select(OFFERS[0])
    assert flow.linked_offer is None
    assert flow.effective_image_ref(OFFERS[0]) == BLUEFIN


# -- the controller against a fake host ----------------------------------
@pytest.fixture
def host(tmp_path, monkeypatch):
    info = fake_host.install(str(tmp_path / "host"))
    monkeypatch.setenv("PATH", f"{tmp_path / 'host' / 'bin'}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_HOST_LOG", str(tmp_path / "host.log"))
    for name in ("BOOTC", "BOOTED", "PKEXEC", "SCAN", "REBASE", "REBOOT", "DELAY", "ROOT", "WAY_BACK", "UNDO", "COMMIT",
                 "CHANGES", "SOURCE", "READY", "STATUS", "PREFLIGHT", "PREVIOUS", "ROLLBACK", "DROP_STATE", "LEFTOVER"):
        monkeypatch.delenv(f"FAKE_HOST_{name}", raising=False)
    pci = tmp_path / "pci"
    pci.mkdir()
    host = Host(flatpak_info=info, pci_devices=str(pci))
    host.calls = lambda: [json.loads(line)["argv"] for line in (tmp_path / "host.log").read_text().splitlines()]
    return host


def probed(host, run_until):
    flow = MigrateFlow()
    ctl = MigrateController(flow, host)
    ctl.enter()
    run_until(lambda: flow.step is not MigrateStep.PROBING)
    return flow, ctl


def reviewed(host, run_until, image=DAKOTA):
    flow, ctl = probed(host, run_until)
    assert flow.step is MigrateStep.CHOOSE, ctl.details
    ctl.select(next(o for o in flow.visible_offers if o.image_ref == image))
    run_until(lambda: flow.step is not MigrateStep.CHECKING)
    assert flow.step is MigrateStep.REVIEW
    return flow, ctl


def test_host_paths_inside_flatpak(host, tmp_path):
    assert host.in_flatpak and host.app_path == str(tmp_path / "host" / "app")
    assert host.rebase_binary() == str(tmp_path / "host" / "app" / "libexec" / "bootc-rebase")
    assert host.argv(["bootc", "status"], privileged=True) == ["flatpak-spawn", "--host", "pkexec", "bootc", "status"]


def test_host_paths_outside_flatpak(tmp_path, monkeypatch):
    monkeypatch.setenv("TUNAOS_BOOTC_REBASE", "/opt/bootc-rebase")
    host = Host(flatpak_info=str(tmp_path / "absent"))
    assert host.argv(["bootc", "status"], privileged=True) == ["pkexec", "bootc", "status"]
    assert host.rebase_binary() == "/opt/bootc-rebase"


@pytest.mark.parametrize("mode", ["missing", "package"])
def test_not_a_bootc_host_cannot_migrate(host, run_until, monkeypatch, mode):
    monkeypatch.setenv("FAKE_HOST_BOOTC", mode)
    flow, ctl = probed(host, run_until)
    assert flow.step is MigrateStep.UNAVAILABLE
    assert flow.unavailable is Unavailable.NOT_BOOTC
    assert flow.unavailable_message == strings.MIGRATE_NOT_BOOTC
    assert flow.visible_offers == []
    if mode == "package":
        # bootc answers without root here: no password prompt for a "no".
        assert ["pkexec", "bootc", "status", "--json"] not in host.calls()


def test_bootc_host_probes_with_root_and_hides_the_booted_image(host, run_until):
    flow, ctl = probed(host, run_until)
    assert flow.step is MigrateStep.CHOOSE, ctl.details
    assert host.calls()[:4] == [
        ["flatpak-spawn", "--host", "bootc", "status", "--json"],
        ["bootc", "status", "--json"],
        ["flatpak-spawn", "--host", "pkexec", "bootc", "status", "--json"],
        ["pkexec", "bootc", "status", "--json"],
    ]
    images = [o.image_ref for o in flow.visible_offers]
    assert BLUEFIN not in images and DAKOTA in images
    assert len(images) == len(load_offers()) - 1


def test_probe_reads_the_graphics_card(host, run_until, tmp_path):
    pci_device(tmp_path / "pci", "0000:01:00.0", 0x10DE, RTX_4090, 0x030000)
    flow, _ctl = probed(host, run_until)
    assert flow.nvidia_gpus == (RTX_4090,)
    assert flow.gpu_warning(next(o for o in flow.visible_offers if o.image_ref == OHIO))


def test_dismissed_password_prompt_can_be_retried(host, run_until, monkeypatch):
    monkeypatch.setenv("FAKE_HOST_PKEXEC", "dismiss")
    flow, ctl = probed(host, run_until)
    assert (flow.step, flow.unavailable) == (MigrateStep.UNAVAILABLE, Unavailable.PERMISSION)
    assert flow.unavailable_message == strings.MIGRATE_PROBE_PERMISSION
    monkeypatch.delenv("FAKE_HOST_PKEXEC")
    ctl.probe()
    run_until(lambda: flow.step is not MigrateStep.PROBING)
    assert flow.step is MigrateStep.CHOOSE


def test_incompatible_image_disables_continue(host, run_until, monkeypatch):
    monkeypatch.setenv("FAKE_HOST_SCAN", "no")
    flow, _ctl = reviewed(host, run_until)
    assert flow.scan.compatible is False
    assert flow.scan.reasons == ("no usr/lib/ostree/prepare-root.conf found — not an ostree/bootc image",)
    assert flow.plan.ok
    assert not flow.can_continue
    with pytest.raises(InvalidTransition):
        flow.proceed()


def test_failed_scan_shows_why_and_disables_continue(host, run_until, monkeypatch):
    monkeypatch.setenv("FAKE_HOST_SCAN", "fail")
    flow, _ctl = reviewed(host, run_until)
    assert flow.scan.compatible is None
    assert flow.scan.error == "Error: failed to fetch manifest: 404 Not Found"
    assert not flow.can_continue


def test_review_shows_scan_and_plan(host, run_until, tmp_path):
    flow, _ctl = reviewed(host, run_until)
    assert flow.scan.compatible is True and flow.can_continue
    assert flow.plan.text.splitlines()[0] == "Route: ostree -> composefs via CoreMigration (implemented)"
    binary = str(tmp_path / "host" / "app" / "libexec" / "bootc-rebase")
    calls = host.calls()
    assert ["flatpak-spawn", "--host", binary, "scan", "--json", DAKOTA] in calls
    assert ["flatpak-spawn", "--host", binary, "rebase", "--target-image", DAKOTA, "--target-backend", "composefs",
            "--plan"] in calls
    assert flow.scan_percent == 100


@pytest.mark.parametrize("offer_id, route", [("aurora", ("ostree", "ostree")), ("dakota", ("ostree", "composefs"))])
def test_the_picked_system_decides_the_backend(host, run_until, offer_id, route):
    image = next(o.image_ref for o in load_offers() if o.id == offer_id)
    flow, ctl = reviewed(host, run_until, image=image)
    assert flow.plan.route == route
    flow.proceed()
    flow.set_backup(migrate.BackupState.WAIVED)
    ctl.start("migrate")
    run_until(lambda: flow.step is not MigrateStep.RUNNING)
    assert flow.step is MigrateStep.DONE, ctl.details
    assert any(line.startswith(f"Route: {route[0]} -> {route[1]} ") for line in flow.log)


def test_every_offer_names_its_backend():
    assert {offer.backend for offer in load_offers()} == {"ostree", "composefs"}


def rebase_call(host):
    return next(call for call in host.calls() if call[:1] == ["pkexec"] and "rebase" in call)


def test_another_base_is_accepted_after_the_review(host, run_until, monkeypatch):
    monkeypatch.setenv("FAKE_HOST_CHANGES", "base")
    flow, _ctl, _lines = start_migration(host, run_until)
    assert flow.step is MigrateStep.DONE, flow.error
    assert "--accept-cross-base" in rebase_call(host)


def test_lost_hardware_stops_the_move_until_the_user_accepts(host, run_until, monkeypatch):
    monkeypatch.setenv("FAKE_HOST_CHANGES", "hardware")
    flow, ctl = reviewed(host, run_until)
    assert flow.scan.hardware and not flow.can_continue
    flow.set_accept_hardware(True)
    assert flow.can_continue
    flow.proceed()
    flow.set_backup(migrate.BackupState.WAIVED)
    ctl.start("migrate")
    run_until(lambda: flow.step is not MigrateStep.RUNNING)
    assert flow.step is MigrateStep.DONE, flow.error
    assert "--accept-hardware-gaps" in rebase_call(host)
    # The next system asks again.
    flow.step = MigrateStep.CHOOSE
    ctl.select(flow.visible_offers[0])
    assert not flow.accept_hardware
    ctl.shutdown()


@pytest.mark.parametrize("reset", [False, True])
def test_the_user_decides_about_the_old_desktops_settings(host, run_until, monkeypatch, reset):
    monkeypatch.setenv("FAKE_HOST_CHANGES", "desktop")
    flow, ctl = reviewed(host, run_until)
    assert flow.can_reset_desktop and not flow.reset_desktop
    flow.set_reset_desktop(reset)
    flow.proceed()
    flow.set_backup(migrate.BackupState.WAIVED)
    ctl.start("migrate")
    run_until(lambda: flow.step is not MigrateStep.RUNNING)
    assert flow.step is MigrateStep.DONE, flow.error
    assert ("--de-migrate" in rebase_call(host)) is reset


def test_a_route_that_keeps_the_settings_offers_no_reset():
    flow = MigrateFlow()
    flow.probed(DAKOTA, OFFERS)
    flow.select(OFFERS[0])
    flow.scanned(ScanResult(True, desktop_change=DesktopChange("GNOME", "KDE Plasma")))
    flow.planned(PlanResult("", True, route=("composefs", "ostree")))
    assert not flow.can_reset_desktop and flow.move_flags == ()


def test_a_link_leaves_the_pages_of_another_system(host, run_until):
    flow, ctl = reviewed(host, run_until)
    flow.proceed()
    ctl.open_link("aurora", "keep")
    assert flow.step is MigrateStep.CHOOSE and flow.linked_offer.id == "aurora"


def test_a_link_after_the_move_asks_for_the_restart(host, run_until):
    flow, ctl, _lines = start_migration(host, run_until)
    ctl.open_link("aurora", "keep")
    assert flow.step is MigrateStep.DONE and flow.linked_offer is None
    assert flow.take_notice() == strings.MIGRATE_LINK_AFTER_MOVE


def test_an_unsigned_system_says_so(host, run_until, monkeypatch):
    monkeypatch.setenv("FAKE_HOST_REBASE", "unsigned")
    flow, _ctl, _lines = start_migration(host, run_until)
    assert flow.failure is Failure.SIGNATURE
    assert flow.failure_text[1].startswith(strings.MIGRATE_SIGNATURE.format(name=flow.selected.title))


def test_changed_backend_offers_the_way_back(host, run_until, monkeypatch):
    monkeypatch.setenv("FAKE_HOST_WAY_BACK", "composefs")
    flow, ctl = probed(host, run_until)
    assert flow.way_back_to is not None and not flow.way_back_to.removable
    ctl.go_back()
    run_until(lambda: any(call[:1] == ["pkexec"] and call[2:] == ["rollback", "--reboot"] for call in host.calls()))
    monkeypatch.setenv("FAKE_HOST_UNDO", "fail")
    flow, ctl = probed(host, run_until)
    ctl.go_back()
    run_until(lambda: not flow.going_back)
    assert flow.take_notice() == strings.MIGRATE_ROLLBACK_FAILED


def test_no_way_back_before_the_new_system_started(host, run_until, monkeypatch):
    monkeypatch.setenv("FAKE_HOST_WAY_BACK", "composefs-staged")
    flow, _ctl = probed(host, run_until)
    assert flow.way_back_to is None


def test_going_back_while_checking_drops_the_results(host, run_until, monkeypatch):
    flow, ctl = probed(host, run_until)
    monkeypatch.setenv("FAKE_HOST_DELAY", "0.3")
    ctl.select(flow.visible_offers[0])
    procs = list(ctl._checks)
    assert any(proc.argv[-2:] == ["preflight", "--json"] for proc in procs)
    ctl.back()
    assert flow.step is MigrateStep.CHOOSE
    run_until(lambda: all(p.exit_code is not None for p in procs), timeout=10)
    settled = []
    GLib.timeout_add(200, lambda: settled.append(True))
    run_until(lambda: settled)
    assert flow.step is MigrateStep.CHOOSE and flow.scan is None and flow.plan is None
    assert flow.preflight is None and not flow.preflight_error


# -- the computer check (`preflight --json`) -----------------------------
REPORT = {"host": "composefs", "distro": "Dakota", "root_fs": "ext4", "luks": True, "lvm": None,
          "esp": "/efi", "decision": "warning", "refusals": [], "warnings": ["a", "b"]}


def test_parse_host_report():
    report = parse_host_report(json.dumps(REPORT))
    assert (report.host, report.distro, report.root_fs, report.esp) == ("composefs", "Dakota", "ext4", "/efi")
    assert (report.luks, report.lvm, report.decision) == (True, None, "warning")
    assert (report.refusals, report.warnings) == ((), ("a", "b"))


def test_a_value_the_report_does_not_have_is_unknown_not_no():
    report = parse_host_report(json.dumps({"decision": "ready", "luks": "no", "distro": ""}))
    assert (report.luks, report.lvm) == (None, None)
    assert {report.host, report.distro, report.root_fs, report.esp} == {"unknown"}


@pytest.mark.parametrize("output", ["", "not a report", "[]", "{}", '{"decision": "maybe"}', '{"decision": []}'])
def test_an_unreadable_host_report(output):
    assert parse_host_report(output) is None


def preflight_call(host):
    return ["flatpak-spawn", "--host", host.rebase_binary(), "preflight", "--json"]


@pytest.mark.parametrize("mode", ["ready", "warning"])
def test_the_computer_check_does_not_block(host, run_until, monkeypatch, mode):
    monkeypatch.setenv("FAKE_HOST_PREFLIGHT", mode)
    flow, _ctl = reviewed(host, run_until)
    assert preflight_call(host) in host.calls()  # unprivileged: no pkexec
    assert flow.preflight.decision == mode and not flow.preflight_error
    assert bool(flow.preflight.warnings) is (mode == "warning")
    assert flow.can_continue


def test_a_refused_computer_cannot_continue(host, run_until, monkeypatch):
    monkeypatch.setenv("FAKE_HOST_PREFLIGHT", "refused")
    flow, _ctl = reviewed(host, run_until)
    assert flow.scan.compatible is True and flow.plan.ok
    assert flow.preflight.refusals and not flow.can_continue
    with pytest.raises(InvalidTransition):
        flow.proceed()


@pytest.mark.parametrize("mode", ["failed", "garbage"])
def test_a_computer_check_that_cannot_be_read_does_not_block(host, run_until, monkeypatch, mode):
    monkeypatch.setenv("FAKE_HOST_PREFLIGHT", mode)
    flow, _ctl = reviewed(host, run_until)
    assert flow.preflight is None and flow.preflight_error
    assert flow.can_continue


def test_a_package_host_keeps_its_readiness_report(host, run_until, monkeypatch):
    monkeypatch.setenv("FAKE_HOST_BOOTC", "missing")
    monkeypatch.setenv("FAKE_HOST_SOURCE", "package")
    flow, ctl = probed(host, run_until)
    ctl.select(flow.visible_offers[0])
    run_until(lambda: flow.step is not MigrateStep.CHECKING)
    assert flow.can_continue and flow.preflight is None and not flow.preflight_error
    assert not any("preflight" in call for call in host.calls())


def test_the_review_waits_for_the_computer_check():
    flow = MigrateFlow()
    flow.probed(BLUEFIN, OFFERS)
    flow.select(OFFERS[0])
    flow.preflight_started()
    flow.scanned(ScanResult(True))
    flow.planned(PlanResult("", True))
    assert flow.step is MigrateStep.CHECKING and not flow.can_continue
    flow.preflighted(parse_host_report(json.dumps(REPORT)))
    assert flow.step is MigrateStep.REVIEW and flow.can_continue
    flow.back()
    flow.select(OFFERS[0])
    assert flow.preflight is None


def start_migration(host, run_until):
    flow, ctl = reviewed(host, run_until)
    flow.proceed()
    lines = []
    flow.connect_log(lines.append)
    flow.set_backup(migrate.BackupState.WAIVED)
    ctl.start("migrate")
    assert flow.step is MigrateStep.RUNNING
    run_until(lambda: flow.step is not MigrateStep.RUNNING)
    return flow, ctl, lines


def test_successful_migration_offers_reboot(host, run_until, tmp_path):
    flow, ctl, lines = start_migration(host, run_until)
    assert flow.step is MigrateStep.DONE, ctl.details
    binary = str(tmp_path / "host" / "app" / "libexec" / "bootc-rebase")
    assert ["flatpak-spawn", "--host", "pkexec", binary, "rebase", "--target-image", DAKOTA,
            "--target-backend", "composefs"] in host.calls()
    # stdout and stderr both stream into the log view (two pipes: no
    # order between them).
    assert {"phase 1/4: import", "Migration staged. Reboot to finish."} <= set(lines)
    assert flow.run_stage == RUN_STAGE_COUNT - 1  # the stages followed the output
    ctl.reboot()
    run_until(lambda: ["systemctl", "reboot"] in host.calls())
    assert ["flatpak-spawn", "--host", "systemctl", "reboot"] in host.calls()


def test_failed_reboot_says_so(host, run_until, monkeypatch):
    flow, ctl, _lines = start_migration(host, run_until)
    monkeypatch.setenv("FAKE_HOST_REBOOT", "1")
    ctl.reboot()
    notices = []
    flow.connect(lambda f: notices.append(f.take_notice()))
    run_until(lambda: notices)
    assert notices == [strings.MIGRATE_REBOOT_FAILED] and flow.step is MigrateStep.DONE


def test_failed_migration_says_what_to_do_and_can_retry(host, run_until, monkeypatch):
    monkeypatch.setenv("FAKE_HOST_REBASE", "fail")
    flow, ctl, lines = start_migration(host, run_until)
    assert flow.step is MigrateStep.FAILED
    assert flow.error.splitlines()[-1] == "No space left on device (os error 28)"
    name = flow.selected.title
    assert flow.failure_text[0] == strings.MIGRATE_NO_SPACE_TITLE
    assert flow.failure_text[1].startswith(strings.MIGRATE_NO_SPACE.format(name=name))
    assert flow.failure is Failure.NO_SPACE and flow.can_retry
    assert "Error: deploy failed" in lines
    ctl.retry()  # checks the same system again
    assert flow.step is MigrateStep.CHECKING and flow.selected.image_ref == DAKOTA
    run_until(lambda: flow.step is not MigrateStep.CHECKING)
    assert flow.step is MigrateStep.REVIEW
    ctl.back()
    assert flow.step is MigrateStep.CHOOSE


def test_dismissed_password_for_migration(host, run_until, monkeypatch):
    flow, ctl = reviewed(host, run_until)
    flow.proceed()
    monkeypatch.setenv("FAKE_HOST_PKEXEC", "dismiss")
    flow.set_backup(migrate.BackupState.WAIVED)
    ctl.start("Bluefin")
    run_until(lambda: flow.step is not MigrateStep.RUNNING)
    assert (flow.step, flow.failure) == (MigrateStep.FAILED, Failure.PERMISSION)
    assert flow.failure_text[1].startswith(strings.MIGRATE_PERMISSION)


# -- a package host: the direct switch ("Switch now, keep") -------------
def test_package_source_reads_the_json_after_the_source_line():
    out = 'Source: package-managed host (dpkg database), not a bootc deployment\n{"from": "package", "to": "ostree"}'
    assert package_source(out)
    assert not package_source('{"from": "ostree", "to": "composefs"}')
    assert not package_source("Error: not a bootc deployment")


def test_parse_package_readiness():
    ready = parse_package_readiness(
        "=== Package host readiness ===\n  [ok] Boot mode: UEFI\n  [WARNING] SELinux: disabled\n"
        "Package host decision: ready, with warnings\n")
    assert ready.compatible is True and ready.reasons == ("SELinux: disabled",)
    refused = parse_package_readiness(
        "  [WARNING] SELinux: disabled\n  [REFUSED] Root filesystem: LVM root\n"
        "Package host decision: refused (see the REFUSED lines above)\n")
    assert refused.compatible is False and refused.reasons == ("Root filesystem: LVM root",)
    assert parse_package_readiness("Error: could not read the image").compatible is None


def test_run_stage_follows_the_package_route():
    assert run_stage("=== Step 1/8 · Scan target image ===") == 0
    assert run_stage("=== Step 2/8 · Pull: ghcr.io/x/y:z ===") == 1
    assert run_stage("=== Step 6/8 · /var: carrying the live tree into the stateroot ===") == 2
    assert run_stage("=== Step 8/8 · Bootloader: selecting the target entry ===") == 3


@pytest.fixture
def package_host(host, monkeypatch):
    monkeypatch.setenv("FAKE_HOST_BOOTC", "missing")
    monkeypatch.setenv("FAKE_HOST_SOURCE", "package")
    return host


def test_package_host_is_offered_ostree_images_only(package_host, run_until):
    flow, ctl = probed(package_host, run_until)
    assert flow.step is MigrateStep.CHOOSE, ctl.details
    assert flow.host_kind is HostKind.PACKAGE and flow.booted == ""
    offers = flow.visible_offers
    assert offers and all(offer.backend == "ostree" for offer in offers)
    assert DAKOTA not in [offer.image_ref for offer in offers]  # composefs
    # The route check is unprivileged.
    assert any(call[-1] == "--plan-json" for call in package_host.calls())
    assert not any(call[:1] == ["pkexec"] and "--plan-json" in call for call in package_host.calls())
    assert flow.summary == strings.MIGRATE_SUMMARY_PACKAGE


def test_package_host_review_uses_the_readiness_report(package_host, run_until):
    flow, ctl = reviewed(package_host, run_until, image=BLUEFIN)
    assert flow.scan.compatible is True and flow.plan.ok, ctl.details
    assert flow.can_continue
    assert any("--dry-run" in call and "--accept-cross-base" in call for call in package_host.calls())
    assert not any(call[:2] == ["bootc-rebase", "scan"] for call in package_host.calls())


def test_refused_package_host_cannot_continue(package_host, run_until, monkeypatch):
    monkeypatch.setenv("FAKE_HOST_READY", "refused")
    flow, _ctl = reviewed(package_host, run_until, image=BLUEFIN)
    assert flow.scan.compatible is False and not flow.can_continue
    assert flow.scan.reasons == ("Root filesystem: LVM root is not supported",)


def test_package_host_switches_directly_and_keeps_the_previous_system(package_host, run_until, tmp_path):
    flow, ctl = reviewed(package_host, run_until, image=BLUEFIN)
    flow.proceed()
    flow.set_backup(migrate.BackupState.WAIVED)
    ctl.start("migrate")
    run_until(lambda: flow.step is not MigrateStep.RUNNING)
    assert flow.step is MigrateStep.DONE, ctl.details
    binary = str(tmp_path / "host" / "app" / "libexec" / "bootc-rebase")
    assert ["flatpak-spawn", "--host", "pkexec", binary, "rebase", "--target-image", BLUEFIN,
            "--target-backend", "ostree", "--accept-cross-base"] in package_host.calls()
    assert flow.run_stage == RUN_STAGE_COUNT - 1
    assert flow.way_back == strings.MIGRATE_WAY_BACK_PACKAGE


def test_package_host_accepts_lost_hardware_too(package_host, run_until, monkeypatch):
    monkeypatch.setenv("FAKE_HOST_CHANGES", "hardware")
    flow, ctl = reviewed(package_host, run_until, image=BLUEFIN)
    assert flow.scan.hardware and not flow.can_continue
    flow.set_accept_hardware(True)
    flow.proceed()
    flow.set_backup(migrate.BackupState.WAIVED)
    ctl.start("migrate")
    run_until(lambda: flow.step is not MigrateStep.RUNNING)
    assert flow.step is MigrateStep.DONE, flow.error


# -- the way back after a package host switched --------------------------
def test_parse_way_back():
    assert parse_way_back("Migration status\n  Route: no migration has been staged here\n") is None
    status = "  Migrated from: Fedora Linux 43 (Cloud Edition)\n  Rollback entry: Previous system\n"
    assert parse_way_back(status) == WayBack("Fedora Linux 43 (Cloud Edition)")
    assert parse_way_back("  Rollback entry: Previous system\n") == WayBack("")


@pytest.mark.parametrize("extra", [
    "  State: staged, not booted yet. Reboot to start the new system.\n",  # before the first restart
    "  Commit: not applicable (booted the rollback entry; boot the new deployment to commit)\n",  # after Go back
    "  Commit: done, nothing legacy remains\n",  # the old system is already removed
])
def test_the_old_package_system_has_no_way_back_to_offer(extra):
    """`Rollback entry:` stays in the report while the old system runs, and
    after the commit. Only a running new system can go back."""
    status = "  Route: package -> ostree via PackageInstall\n  Rollback entry: Previous system\n" + extra
    assert parse_way_back(status) is None


def test_a_new_system_that_can_still_commit_has_a_way_back():
    status = ("  Route: package -> ostree via PackageInstall\n  Migrated from: Ubuntu\n"
              "  Rollback entry: Previous system\n  Commit: available — run `bootc-rebase commit` when ready\n")
    assert parse_way_back(status) == WayBack("Ubuntu")


# -- the way back after a move from ostree to ostree ---------------------
def recorded(name):
    """A `bootc status --json` of a host, as bootc prints it."""
    return (Path(HERE) / "fixtures" / f"bootc-status-{name}.json").read_text(encoding="utf-8")


def test_a_previous_deployment_of_another_system_is_the_way_back():
    way_back = parse_bootc_way_back(recorded("after-move"), load_offers())
    assert way_back == WayBack(BLUEFIN_TITLE, command=migrate.BOOTC_ROLLBACK, removable=False)


def test_the_old_system_is_named_only_when_it_is_known():
    way_back = parse_bootc_way_back(recorded("after-move-unknown-system"), load_offers())
    assert way_back == WayBack("", command=migrate.BOOTC_ROLLBACK, removable=False)
    assert parse_bootc_way_back(recorded("after-move-unknown-system"), []) == way_back


@pytest.mark.parametrize("status", [
    recorded("no-previous"),
    recorded("after-update"),  # the update replaced the old system: same image twice
    recorded("rollback-queued"),  # the old system already starts next
    "",
    "not json",
    "[]",
    '{"status": null}',
    '{"status": {"booted": {"image": null}, "rollback": {"image": null}}}',
    '{"status": {"booted": {"image": {"image": {"image": 7}}}, "rollback": {"image": {"image": {"image": 8}}}}}',
])
def test_no_way_back_without_a_previous_system(status):
    assert parse_bootc_way_back(status, load_offers()) is None


def test_a_composefs_host_keeps_its_own_way_back():
    status = json.loads(recorded("after-move"))
    status["status"]["booted"]["composefs"] = {"verity": "0"}
    assert parse_bootc_way_back(json.dumps(status), load_offers()) is None


def moved_host(host, monkeypatch, previous=BLUEFIN, booted="ghcr.io/tuna-os/bonito:gnome"):
    monkeypatch.setenv("FAKE_HOST_BOOTED", booted)
    if previous:
        monkeypatch.setenv("FAKE_HOST_PREVIOUS", previous)


def test_a_moved_bootc_host_shows_go_back(host, run_until, monkeypatch):
    moved_host(host, monkeypatch)
    flow, _ctl = probed(host, run_until)
    assert flow.way_back_to == WayBack(BLUEFIN_TITLE, command=migrate.BOOTC_ROLLBACK, removable=False)
    assert flow.go_back_title == strings.GO_BACK
    assert flow.go_back_heading == strings.MIGRATE_GO_BACK.format(name=BLUEFIN_TITLE)
    assert not flow.way_back_to.removable  # "Remove the old system" is #1165


@pytest.mark.parametrize("previous, booted", [
    (None, "ghcr.io/tuna-os/bonito:gnome"),  # no previous deployment
    ("ghcr.io/tuna-os/bonito:gnome", "ghcr.io/tuna-os/bonito:gnome"),  # a later update replaced it
])
def test_a_bootc_host_without_the_old_system_shows_no_go_back(host, run_until, monkeypatch, previous, booted):
    moved_host(host, monkeypatch, previous, booted)
    flow, _ctl = probed(host, run_until)
    assert flow.step is MigrateStep.CHOOSE and flow.way_back_to is None and flow.go_back_title == ""


def test_no_go_back_when_the_status_cannot_be_read(host, run_until, monkeypatch):
    moved_host(host, monkeypatch)
    monkeypatch.setenv("FAKE_HOST_STATUS", "fail")
    flow, _ctl = probed(host, run_until)
    assert flow.step is MigrateStep.CHOOSE and flow.way_back_to is None


def test_no_go_back_while_a_move_has_not_started(host, run_until, monkeypatch):
    moved_host(host, monkeypatch)
    monkeypatch.setenv("FAKE_HOST_WAY_BACK", "composefs-staged")
    flow, _ctl = probed(host, run_until)
    assert flow.way_back_to is None


def test_going_back_sets_the_previous_system_and_restarts(host, run_until, monkeypatch):
    moved_host(host, monkeypatch)
    flow, ctl = probed(host, run_until)
    ctl.go_back()
    assert flow.busy
    run_until(lambda: ["systemctl", "reboot"] in host.calls())
    calls = host.calls()
    assert ["flatpak-spawn", "--host", "pkexec", "bootc", "rollback"] in calls
    assert calls.index(["systemctl", "reboot"]) > calls.index(["pkexec", "bootc", "rollback"])
    assert flow.unfinished  # another system starts next


@pytest.mark.parametrize("env, notice, restarts", [
    ({"FAKE_HOST_ROLLBACK": "1"}, strings.MIGRATE_BOOTC_ROLLBACK_FAILED, False),
    ({"FAKE_HOST_PKEXEC": "dismiss"}, strings.MIGRATE_GO_BACK_PERMISSION, False),
    ({"FAKE_HOST_REBOOT": "1"}, strings.MIGRATE_BOOTC_ROLLBACK_NOT_RESTARTED.format(name=BLUEFIN_TITLE), True),
])
def test_a_failed_rollback_says_which_system_starts_next(host, run_until, monkeypatch, env, notice, restarts):
    moved_host(host, monkeypatch)
    flow, ctl = probed(host, run_until)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    notices = []
    flow.connect(lambda f: notices.append(f.take_notice()))
    ctl.go_back()
    run_until(lambda: not flow.going_back)
    assert notice in notices and not flow.busy
    assert (["systemctl", "reboot"] in host.calls()) is restarts
    assert flow.unfinished is restarts


def test_a_failed_restart_leaves_no_go_back_and_ends_with_the_restart(host, run_until, monkeypatch, tmp_path):
    # `bootc rollback` worked: a second one would cancel it.
    moved_host(host, monkeypatch)
    state = tmp_path / "unfinished"
    flow = MigrateFlow(state_path=str(state), boot_id="boot-1")
    ctl = MigrateController(flow, host)
    ctl.enter()
    run_until(lambda: flow.step is not MigrateStep.PROBING)
    assert flow.way_back_to is not None
    monkeypatch.setenv("FAKE_HOST_REBOOT", "1")
    ctl.go_back()
    run_until(lambda: not flow.going_back)
    assert flow.way_back_to is None and flow.go_back_title == ""
    assert flow.unfinished and state.read_text() == "boot-1"
    assert host.calls().count(["pkexec", "bootc", "rollback"]) == 1
    restarted = MigrateFlow(state_path=str(state), boot_id="boot-2")
    assert not restarted.unfinished
    assert not state.exists()


def test_no_way_back_without_a_rollback_entry(host, run_until):
    flow, ctl = probed(host, run_until)
    assert flow.step is MigrateStep.CHOOSE and flow.way_back_to is None
    assert flow.go_back_title == ""
    binary = ctl.host.rebase_binary()
    # Asked without a password prompt.
    assert ["flatpak-spawn", "--host", binary, "status"] in host.calls()


@pytest.mark.parametrize("mode, heading, subtitle", [
    ("named", strings.MIGRATE_GO_BACK.format(name="Ubuntu 24.04 LTS"),
     strings.MIGRATE_GO_BACK_SUBTITLE_NAMED.format(name="Ubuntu 24.04 LTS")),
    ("unnamed", strings.MIGRATE_GO_BACK_UNNAMED, strings.MIGRATE_GO_BACK_SUBTITLE),
])
def test_switched_system_offers_the_way_back(host, run_until, monkeypatch, mode, heading, subtitle):
    monkeypatch.setenv("FAKE_HOST_WAY_BACK", mode)
    flow, _ctl = probed(host, run_until)
    assert flow.step is MigrateStep.CHOOSE and flow.way_back_to is not None
    assert flow.go_back_title == strings.GO_BACK  # the name that every app shares
    assert flow.go_back_heading == heading and flow.go_back_subtitle == subtitle
    assert flow.visible_offers  # the other systems are still offered


def test_going_back_undoes_and_restarts(host, run_until, monkeypatch):
    monkeypatch.setenv("FAKE_HOST_WAY_BACK", "named")
    flow, ctl = probed(host, run_until)
    ctl.go_back()
    assert flow.busy
    binary = ctl.host.rebase_binary()
    run_until(lambda: ["bootc-rebase", "undo", "--reboot"] in host.calls())
    assert ["flatpak-spawn", "--host", "pkexec", binary, "undo", "--reboot"] in host.calls()
    assert flow.step is MigrateStep.CHOOSE


@pytest.mark.parametrize("env, notice", [
    ({"FAKE_HOST_UNDO": "fail"}, strings.MIGRATE_GO_BACK_FAILED),
    ({"FAKE_HOST_PKEXEC": "dismiss"}, strings.MIGRATE_GO_BACK_PERMISSION),
])
def test_failed_go_back_says_what_to_do(host, run_until, monkeypatch, env, notice):
    monkeypatch.setenv("FAKE_HOST_WAY_BACK", "named")
    flow, ctl = probed(host, run_until)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    notices = []
    flow.connect(lambda f: notices.append(f.take_notice()))
    ctl.go_back()
    run_until(lambda: not flow.going_back)
    assert notice in notices and not flow.busy


@pytest.mark.parametrize("undo", ["entry-missing", "files-missing"])
def test_go_back_with_a_missing_boot_entry_is_told_plainly(host, run_until, monkeypatch, undo):
    monkeypatch.setenv("FAKE_HOST_WAY_BACK", "named")
    flow, ctl = probed(host, run_until)
    monkeypatch.setenv("FAKE_HOST_UNDO", undo)
    notices = []
    flow.connect(lambda f: notices.append(f.take_notice()))
    ctl.go_back()
    run_until(lambda: not flow.going_back)
    assert strings.MIGRATE_GO_BACK_ENTRY_MISSING in notices
    assert strings.MIGRATE_GO_BACK_FAILED not in notices
    assert not flow.busy and not flow.unfinished


@pytest.mark.parametrize("rollback, notice", [
    ("entry-missing", strings.MIGRATE_GO_BACK_ENTRY_MISSING),
    ("boot-unreadable", strings.MIGRATE_GO_BACK_ENTRY_MISSING),
    ("firmware-lost", strings.MIGRATE_GO_BACK_ENTRY_MISSING),
    ("removed", strings.MIGRATE_GO_BACK_ALREADY_REMOVED),
    ("no-uefi", strings.MIGRATE_GO_BACK_NEEDS_UEFI),
    ("already-old", strings.MIGRATE_GO_BACK_ALREADY_OLD),
    ("fail", strings.MIGRATE_ROLLBACK_FAILED),
])
def test_composefs_go_back_refusals_are_told_plainly(host, run_until, monkeypatch, rollback, notice):
    monkeypatch.setenv("FAKE_HOST_WAY_BACK", "composefs")
    flow, ctl = probed(host, run_until)
    monkeypatch.setenv("FAKE_HOST_REBASE_ROLLBACK", rollback)
    notices = []
    flow.connect(lambda f: notices.append(f.take_notice()))
    ctl.go_back()
    run_until(lambda: not flow.going_back)
    assert notice in notices
    for other in (strings.MIGRATE_GO_BACK_ENTRY_MISSING, strings.MIGRATE_GO_BACK_ALREADY_REMOVED,
                  strings.MIGRATE_GO_BACK_NEEDS_UEFI, strings.MIGRATE_GO_BACK_ALREADY_OLD,
                  strings.MIGRATE_ROLLBACK_FAILED):
        assert other == notice or other not in notices
    assert not flow.busy
    assert rollback == "fail" or not flow.unfinished


def test_package_host_has_no_way_back_to_offer():
    flow = MigrateFlow()
    flow.probed(None, [], package_host=True, way_back=WayBack("Ubuntu"))
    assert flow.way_back_to is None
    with pytest.raises(InvalidTransition):
        flow.go_back_started()


@pytest.mark.parametrize("mode, heading, subtitle", [
    ("named", strings.MIGRATE_REMOVE_PREVIOUS.format(name="Ubuntu 24.04 LTS"),
     strings.MIGRATE_REMOVE_SUBTITLE_NAMED.format(name="Ubuntu 24.04 LTS")),
    ("unnamed", strings.MIGRATE_REMOVE_PREVIOUS_UNNAMED, strings.MIGRATE_REMOVE_SUBTITLE),
])
def test_switched_system_offers_to_remove_the_previous_one(host, run_until, monkeypatch, mode, heading, subtitle):
    monkeypatch.setenv("FAKE_HOST_WAY_BACK", mode)
    flow, _ctl = probed(host, run_until)
    assert flow.remove_title == strings.REMOVE_OLD_SYSTEM  # the name that every app shares
    assert flow.remove_heading == heading and flow.remove_subtitle == subtitle


def planned(ctl, run_until):
    """Ask what Remove would delete; returns (plan, why not)."""
    answers = []
    ctl.plan_removal(lambda plan, problem: answers.append((plan, problem)))
    assert ctl.flow.planning_removal
    run_until(lambda: not ctl.flow.planning_removal)
    return answers[0] if answers else (None, "")


def applied(host):
    return [call for call in host.calls() if "--apply" in call]


def switched(host, run_until, monkeypatch):
    monkeypatch.setenv("FAKE_HOST_WAY_BACK", "named")
    flow, ctl = probed(host, run_until)
    notices = []
    flow.connect(lambda f: notices.append(f.take_notice()))
    return flow, ctl, notices


def test_remove_shows_the_plan_of_the_tool(host, run_until, monkeypatch):
    flow, ctl, _notices = switched(host, run_until, monkeypatch)
    plan, problem = planned(ctl, run_until)
    assert problem == ""
    assert plan.old_system == "Ubuntu 24.04 LTS" and plan.refusal is None
    assert plan.delete == (("/usr", 3_000_000_000), ("/srv", 100_000_000))
    assert plan.keep == (("/var", "/var/home uses it"),)
    assert plan.firmware == ("delete firmware entry Boot0003 'Ubuntu'",)
    assert plan.total_bytes == 3_100_000_000
    binary = ctl.host.rebase_binary()
    assert ["flatpak-spawn", "--host", "pkexec", binary, "commit", "--plan-json"] in host.calls()
    assert not applied(host) and flow.way_back_to is not None


def test_a_plan_without_the_name_of_the_old_system(host, run_until, monkeypatch):
    monkeypatch.setenv("FAKE_HOST_PLAN", "unnamed")
    _flow, ctl, _notices = switched(host, run_until, monkeypatch)
    plan, problem = planned(ctl, run_until)
    assert problem == "" and plan.old_system is None


def assert_nothing_removed(host, ctl, flow):
    ctl.remove_previous(loss_accepted=True, backup_answered=True)
    assert not flow.removing and not applied(host) and flow.way_back_to is not None


def test_a_refused_plan_says_why_and_applies_nothing(host, run_until, monkeypatch):
    monkeypatch.setenv("FAKE_HOST_PLAN", "refused")
    flow, ctl, _notices = switched(host, run_until, monkeypatch)
    plan, problem = planned(ctl, run_until)
    assert plan is None and "/sysroot is not mounted" in problem
    assert_nothing_removed(host, ctl, flow)


@pytest.mark.parametrize("mode, reason", [("error", "Input/output error"), ("failed", "commit refused")])
def test_a_failed_plan_says_the_reason_of_the_tool(host, run_until, monkeypatch, mode, reason):
    monkeypatch.setenv("FAKE_HOST_PLAN", mode)
    flow, ctl, _notices = switched(host, run_until, monkeypatch)
    plan, problem = planned(ctl, run_until)
    assert plan is None and reason in problem
    assert_nothing_removed(host, ctl, flow)


def test_a_plan_command_that_cannot_start_says_why(host, run_until, monkeypatch):
    flow, ctl, _notices = switched(host, run_until, monkeypatch)
    monkeypatch.setattr(ctl.host, "argv", lambda *_args, **_kwargs: ["/nonexistent/flatpak-spawn"])
    answers = []
    ctl.plan_removal(lambda plan, problem: answers.append((plan, problem)))
    assert answers[0][0] is None and "/nonexistent/flatpak-spawn" in answers[0][1]
    assert_nothing_removed(host, ctl, flow)


def test_the_confirmation_names_no_folder_that_the_plan_keeps(host, run_until, monkeypatch):
    _flow, ctl, _notices = switched(host, run_until, monkeypatch)
    plan, _problem = planned(ctl, run_until)
    assert plan.keep
    for path, _reason in plan.keep:
        assert path not in strings.MIGRATE_REMOVE_CONFIRM_BODY


@pytest.mark.parametrize("mode", ["old", "garbage", "partial", "mistyped"])
def test_an_unreadable_plan_applies_nothing(host, run_until, monkeypatch, mode):
    monkeypatch.setenv("FAKE_HOST_PLAN", mode)
    flow, ctl, _notices = switched(host, run_until, monkeypatch)
    assert planned(ctl, run_until) == (None, strings.MIGRATE_REMOVE_PLAN_UNREADABLE)
    assert_nothing_removed(host, ctl, flow)


def test_a_dismissed_prompt_for_the_plan_changes_nothing(host, run_until, monkeypatch):
    flow, ctl, notices = switched(host, run_until, monkeypatch)
    monkeypatch.setenv("FAKE_HOST_PKEXEC", "dismiss")
    assert planned(ctl, run_until) == (None, "")  # no dialog, only the notice
    assert strings.MIGRATE_REMOVE_PERMISSION in notices
    assert_nothing_removed(host, ctl, flow)


@pytest.mark.parametrize("loss_accepted, backup_answered", [(False, False), (True, False), (False, True)])
def test_nothing_is_applied_without_both_acknowledgements(host, run_until, monkeypatch, loss_accepted,
                                                          backup_answered):
    flow, ctl, _notices = switched(host, run_until, monkeypatch)
    planned(ctl, run_until)
    ctl.remove_previous(loss_accepted=loss_accepted, backup_answered=backup_answered)
    assert not flow.removing and not applied(host)


def test_no_go_back_while_the_plan_is_read():
    flow = MigrateFlow()
    flow.probed(BLUEFIN, [], way_back=WayBack("Ubuntu"))
    flow.removal_plan_started()
    for start in (flow.go_back_started, flow.removal_plan_started):
        with pytest.raises(InvalidTransition):
            start()
    assert not flow.busy  # nothing is being changed yet


def test_removing_the_previous_system_commits_and_drops_the_way_back(host, run_until, monkeypatch):
    flow, ctl, notices = switched(host, run_until, monkeypatch)
    planned(ctl, run_until)
    ctl.remove_previous(loss_accepted=True, backup_answered=True)
    assert flow.busy
    run_until(lambda: not flow.removing)
    binary = ctl.host.rebase_binary()
    assert ["flatpak-spawn", "--host", "pkexec", binary, "commit", "--apply", "--yes"] in host.calls()
    assert strings.MIGRATE_REMOVE_DONE in notices
    assert flow.way_back_to is None and flow.go_back_title == "" and not flow.busy
    with pytest.raises(InvalidTransition):
        flow.go_back_started()


@pytest.mark.parametrize("env, notice", [
    ({"FAKE_HOST_COMMIT": "fail"}, strings.MIGRATE_REMOVE_FAILED),
    ({"FAKE_HOST_PKEXEC": "dismiss"}, strings.MIGRATE_REMOVE_PERMISSION),
])
def test_failed_remove_keeps_the_way_back(host, run_until, monkeypatch, env, notice):
    flow, ctl, notices = switched(host, run_until, monkeypatch)
    planned(ctl, run_until)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    ctl.remove_previous(loss_accepted=True, backup_answered=True)
    run_until(lambda: not flow.removing)
    assert notice in notices and flow.way_back_to is not None


def test_go_back_and_remove_exclude_each_other():
    flow = MigrateFlow()
    flow.probed("ghcr.io/x:1", [], way_back=WayBack("Ubuntu"))
    flow.go_back_started()
    with pytest.raises(InvalidTransition):
        flow.remove_started()


# -- the opening page, before any probe ------------------------------------
def opening_page(host, rules=None):
    flow = MigrateFlow(rules=rules)
    return flow, MigrateController(flow, host)


def test_the_opening_page_finds_the_way_back_without_a_password(host, run_until, monkeypatch):
    monkeypatch.setenv("FAKE_HOST_WAY_BACK", "named")
    flow, ctl = opening_page(host, Rules(Policy()))
    ctl.find_way_back()
    run_until(lambda: flow.way_back_to is not None)
    assert flow.step is MigrateStep.PROBING and flow.go_back_title == strings.GO_BACK
    binary = ctl.host.rebase_binary()
    assert ["flatpak-spawn", "--host", binary, "status"] in host.calls()
    # Only `bootc-rebase status`, as the host wrapper and as the binary itself: no pkexec, no `bootc status`.
    assert all(call[-1] == "status" and call[0] in ("flatpak-spawn", os.path.basename(binary)) for call in host.calls())


def test_the_opening_page_asks_nothing_when_a_move_is_not_allowed(host, monkeypatch):
    monkeypatch.setenv("FAKE_HOST_WAY_BACK", "named")
    flow, ctl = opening_page(host, Rules())  # the policy is not loaded
    ctl.find_way_back()
    flow, ctl = opening_page(host, Rules(Policy(disable_migrate=True)))
    ctl.find_way_back()
    assert not os.path.exists(os.environ["FAKE_HOST_LOG"])


def test_a_failed_status_on_the_opening_page_offers_no_way_back(host, run_until, monkeypatch):
    monkeypatch.setenv("FAKE_HOST_WAY_BACK", "named")
    monkeypatch.setenv("FAKE_HOST_STATUS", "fail")
    flow, ctl = opening_page(host, Rules(Policy()))
    ctl.find_way_back()
    run_until(lambda: bool(ctl.details))  # the details are filled when the process has exited
    assert flow.way_back_to is None


def test_go_back_and_remove_work_from_the_opening_page():
    flow = MigrateFlow()
    flow.way_back_found(WayBack("Ubuntu"))
    assert flow.step is MigrateStep.PROBING and flow.way_back_to is not None
    flow.removal_plan_started()
    flow.removal_planned(None)
    flow.go_back_started()
    assert flow.going_back and flow.busy


def test_the_opening_page_ignores_a_way_back_once_a_probe_has_answered():
    flow = MigrateFlow()
    flow.probed(BLUEFIN, [])
    flow.way_back_found(WayBack("Ubuntu"))
    assert flow.way_back_to is None
    with pytest.raises(InvalidTransition):
        flow.go_back_started()


# -- the way to a USB stick ------------------------------------------------
USB_OFFERS = [Offer("bluefin", "Bluefin", "", BLUEFIN, backend="ostree"),
              Offer("dakota", "Dakota", "", DAKOTA, backend="composefs")]


def refused(image, booted=None, package_host=True):
    flow = MigrateFlow()
    flow.set_link(image)
    flow.probed(booted, USB_OFFERS, package_host=package_host)
    return flow


def test_flow_offers_a_usb_stick_for_a_linked_system_this_host_cannot_reach():
    flow = refused("dakota")
    assert flow.usb_only_offer is USB_OFFERS[1]
    assert "Dakota" in flow.usb_only_reason


@pytest.mark.parametrize("image, booted", [("ohio", None), ("bluefin", BLUEFIN), ("bluefin", None)],
                         ids=["unknown", "already-running", "reachable"])
def test_flow_offers_no_usb_stick_without_a_usb_only_refusal(image, booted):
    assert refused(image, booted, package_host=booted is None).usb_only_offer is None


def test_flow_the_usb_offer_ends_with_the_next_link_or_pick():
    flow = refused("dakota")
    flow.set_link("ohio")
    assert flow.usb_only_offer is None
    flow.set_link("dakota")
    assert flow.usb_only_offer is USB_OFFERS[1]
    flow.select(USB_OFFERS[0])
    assert flow.usb_only_offer is None and flow.usb_only_reason == ""


def test_the_probe_reports_a_staged_system(host, run_until, monkeypatch):
    monkeypatch.setenv("FAKE_HOST_STAGED", "ghcr.io/x/other:stable")
    flow, _ctl = probed(host, run_until)
    assert flow.unfinished


@pytest.mark.parametrize("env, unsure", [
    ({"FAKE_HOST_UNDO": "fail"}, True),
    ({"FAKE_HOST_PKEXEC": "dismiss"}, False),
])
def test_a_failed_go_back_counts_only_when_the_tool_ran(host, run_until, monkeypatch, env, unsure):
    monkeypatch.setenv("FAKE_HOST_WAY_BACK", "named")
    flow, ctl = probed(host, run_until)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    ctl.go_back()
    run_until(lambda: not flow.going_back)
    assert flow.unfinished is unsure


@pytest.mark.parametrize("way_back, unsure", [("composefs-staged", True), ("composefs", False), ("named", False)])
def test_the_probe_reads_a_move_that_has_not_started(host, run_until, monkeypatch, way_back, unsure):
    monkeypatch.setenv("FAKE_HOST_WAY_BACK", way_back)
    flow, _ctl = probed(host, run_until)
    assert flow.unfinished is unsure


@pytest.mark.parametrize("way_back, unsure", [("named", True), ("none", False)])
def test_a_package_host_reports_a_move_that_has_not_started(host, run_until, monkeypatch, way_back, unsure):
    monkeypatch.setenv("FAKE_HOST_BOOTC", "missing")
    monkeypatch.setenv("FAKE_HOST_SOURCE", "package")
    monkeypatch.setenv("FAKE_HOST_WAY_BACK", way_back)
    flow, _ctl = probed(host, run_until)
    assert flow.host_kind is migrate.HostKind.PACKAGE
    assert flow.unfinished is unsure


def dismissed_move(host, run_until, monkeypatch, package):
    """Probe, review, then dismiss the password of the move."""
    if package:
        monkeypatch.setenv("FAKE_HOST_BOOTC", "missing")
        monkeypatch.setenv("FAKE_HOST_SOURCE", "package")
    offers = load_offers()
    image = next(o.image_ref for o in offers if o.backend == "ostree" and o.image_ref != BLUEFIN) if package else DAKOTA
    flow, ctl = reviewed(host, run_until, image)
    assert flow.way_back_to is None
    flow.proceed()
    monkeypatch.setenv("FAKE_HOST_PKEXEC", "dismiss")
    flow.set_backup(migrate.BackupState.WAIVED)
    ctl.start(flow.selected.title)
    run_until(lambda: flow.step is not MigrateStep.RUNNING)
    assert (flow.step, flow.failure) == (MigrateStep.FAILED, Failure.PERMISSION)
    return flow


@pytest.mark.parametrize("package", [False, True], ids=["bootc", "package"])
@pytest.mark.parametrize("status", ["boot-txn", "fail"])
def test_a_status_that_cannot_rule_out_another_system_promises_nothing(host, run_until, monkeypatch, status, package):
    monkeypatch.setenv("FAKE_HOST_STATUS", status)
    assert_unsure(dismissed_move(host, run_until, monkeypatch, package))


@pytest.mark.parametrize("package", [False, True], ids=["bootc", "package"])
def test_a_status_that_cannot_start_promises_nothing(host, run_until, monkeypatch, package):
    run = MigrateController._run

    def no_status(self, argv, *args):
        return None if argv[-1] == "status" else run(self, argv, *args)

    monkeypatch.setattr(MigrateController, "_run", no_status)
    assert_unsure(dismissed_move(host, run_until, monkeypatch, package))


@pytest.mark.parametrize("package", [False, True], ids=["bootc", "package"])
def test_a_quiet_status_keeps_the_promise(host, run_until, monkeypatch, package):
    assert_starts(dismissed_move(host, run_until, monkeypatch, package))


@pytest.mark.parametrize("package, unsure", [(False, False), (True, True)], ids=["bootc", "package"])
def test_status_with_a_settled_boot_transaction(host, run_until, monkeypatch, package, unsure):
    monkeypatch.setenv("FAKE_HOST_STATUS", "boot-txn-settled")
    flow = dismissed_move(host, run_until, monkeypatch, package)
    (assert_unsure if unsure else assert_starts)(flow)


def test_a_successful_go_back_is_recorded_until_the_restart(host, run_until, monkeypatch, tmp_path):
    monkeypatch.setenv("FAKE_HOST_WAY_BACK", "named")
    state = tmp_path / "unfinished"
    flow = MigrateFlow(state_path=str(state), boot_id="boot-1")
    ctl = MigrateController(flow, host)
    ctl.enter()
    run_until(lambda: flow.step is not MigrateStep.PROBING)
    ctl.go_back()
    run_until(lambda: state.read_text() == "boot-1")


# -- what the review says is kept (docs/data-contract.json) ---------------
CONTRACT = json.loads((Path(__file__).parents[2] / "docs" / "data-contract.json").read_text(encoding="utf-8"))
# The one case that the "linux-keep" evidence covers.
PROVEN = {"host": "ostree", "distro": "Bluefin (Version: 42.20261201)", "root_fs": "btrfs", "luks": True,
          "decision": "ready"}


def kept_review(report=PROVEN, target=1):
    flow = MigrateFlow()
    flow.probed(BLUEFIN if target else DAKOTA, OFFERS)
    flow.select(OFFERS[target])
    flow.preflight_started()
    flow.scanned(ScanResult(True))
    flow.planned(PlanResult("", True))
    flow.preflighted(None if report is None else parse_host_report(json.dumps(report)))
    return flow


def all_unproven(flow):
    assert flow.keep_statuses == {item["id"]: "unproven" for item in CONTRACT["classes"]}
    assert not flow.keep_proven and flow.can_continue


def test_the_kept_statuses_are_those_of_the_contract():
    cells = CONTRACT["cells"]["linux-keep"]
    expected = {item["id"]: cells[item["id"]]["status"] for item in CONTRACT["classes"]}
    assert migrate.LINUX_KEEP == expected
    assert set(strings.MIGRATE_KEEP_CLASSES) == set(expected)


def test_bluefin_to_dakota_on_btrfs_on_luks_shows_the_contract():
    flow = kept_review()
    assert flow.keep_proven and flow.keep_statuses == migrate.LINUX_KEEP


@pytest.mark.parametrize("change", [
    {"host": "composefs"}, {"host": "unknown"}, {"distro": "Bluefin LTS (Version: 10)"}, {"distro": "Aurora"},
    {"distro": "unknown"}, {"root_fs": "ext4"}, {"root_fs": "unknown"}, {"luks": False}, {"luks": None},
])
def test_another_computer_shows_nothing_as_kept(change):
    all_unproven(kept_review({**PROVEN, **change}))


def test_another_bootc_route_shows_nothing_as_kept():
    all_unproven(kept_review({**PROVEN, "host": "composefs", "distro": "Dakota"}, target=0))
    flow = MigrateFlow()
    other = Offer("aurora", "Aurora", "", "ghcr.io/ublue-os/aurora:stable")
    flow.probed(BLUEFIN, [other])
    flow.select(other)
    flow.preflighted(parse_host_report(json.dumps(PROVEN)))
    flow.scanned(ScanResult(True))
    flow.planned(PlanResult("", True))
    all_unproven(flow)


def test_a_package_host_shows_nothing_as_kept():
    flow = MigrateFlow()
    flow.probed(None, OFFERS, package_host=True)
    flow.select(OFFERS[1])
    flow.scanned(ScanResult(True))
    flow.planned(PlanResult("", True))
    all_unproven(flow)


def test_the_not_kept_programs_are_those_of_the_kind_of_host():
    assert kept_review().lost_programs == strings.MIGRATE_KEEP_LAYERED
    flow = MigrateFlow()
    flow.probed(None, OFFERS, package_host=True)
    assert flow.lost_programs == strings.MIGRATE_KEEP_PACKAGES


def test_an_unreadable_computer_check_shows_nothing_as_kept():
    all_unproven(kept_review(None))


def test_no_probe_while_the_old_system_is_being_changed(host):
    flow = MigrateFlow()
    flow.way_back_found(WayBack("Ubuntu"))
    ctl = MigrateController(flow, host)
    flow.removal_plan_started()
    ctl.probe()
    with pytest.raises(InvalidTransition):
        flow.probe_started()
    assert flow.step is MigrateStep.PROBING and flow.way_back_to is not None
    assert not os.path.exists(os.environ["FAKE_HOST_LOG"])
    flow.removal_planned(None)
    flow.go_back_started()
    ctl.probe()
    assert flow.going_back and not os.path.exists(os.environ["FAKE_HOST_LOG"])


def test_a_probe_in_flight_takes_no_way_back_action(host):
    flow = MigrateFlow()
    flow.way_back_found(WayBack("Ubuntu"))
    flow.probe_started()
    for start in (flow.go_back_started, flow.removal_plan_started, flow.remove_started):
        with pytest.raises(InvalidTransition):
            start()
    flow.way_back_found(None)
    assert flow.way_back_to is not None
    flow.probed("ghcr.io/x/y:latest", [], way_back=WayBack("Ubuntu"))
    assert not flow.probing and flow.step is MigrateStep.CHOOSE
    flow.go_back_started()


def test_a_probe_answer_keeps_the_state_of_a_change_under_way(host):
    flow = MigrateFlow()
    flow.way_back_found(WayBack("Ubuntu"))
    flow.removal_plan_started()
    with pytest.raises(InvalidTransition):
        flow.probed("ghcr.io/x/y:latest", [], permission_denied=True)
    assert flow.step is MigrateStep.PROBING and flow.way_back_to is not None


@pytest.mark.parametrize("change", ["planning_removal", "going_back", "removing"])
def test_no_offer_is_picked_while_the_old_system_is_being_changed(host, change):
    flow = MigrateFlow()
    flow.probed("ghcr.io/x/y:latest", [OFFERS[0]], way_back=WayBack("Ubuntu"))
    setattr(flow, change, True)
    with pytest.raises(InvalidTransition):
        flow.select(OFFERS[0])
    ctl = MigrateController(flow, host)
    ctl.select(OFFERS[0])
    assert flow.step is MigrateStep.CHOOSE


# -- a failed move on a package host: remove the failed attempt (#1298) --
DROP_STATE_SOURCE = os.path.join(REPO, "bootc-migrate", "crates", "bootc-migrate-core", "src", "drop_state.rs")


def test_the_drop_state_phrase_is_the_one_of_the_engine():
    match = re.search(r'pub const CONFIRMATION: &str = "([^"]+)"', Path(DROP_STATE_SOURCE).read_text(encoding="utf-8"))
    assert match and match.group(1) == migrate.DROP_STATE_CONFIRMATION


def test_parse_drop_state_plan():
    plan = migrate.parse_drop_state_plan(
        "Drop state would permanently remove:\n  /state\n  /composefs\nLeft untouched: /home\n=== Package host readiness ===")
    assert plan == migrate.DropStatePlan(("/state", "/composefs"), None)
    refused = migrate.parse_drop_state_plan("Drop state refused: the boot transaction is prepared\n")
    assert refused == migrate.DropStatePlan((), "the boot transaction is prepared")
    assert migrate.parse_drop_state_plan("Drop state: no leftover state found; nothing to remove.\n") == \
        migrate.DropStatePlan((), None)
    assert migrate.parse_drop_state_plan("Package host decision: ready") is None
    assert migrate.parse_drop_state_plan("Drop state would permanently remove:\nLeft untouched: /home") is None


@pytest.mark.parametrize("typed,accepted", [
    (migrate.DROP_STATE_CONFIRMATION, True),
    (f"  {migrate.DROP_STATE_CONFIRMATION.upper()}\n", True),
    ("", False),
    (migrate.DROP_STATE_CONFIRMATION[:-1], False),
    (migrate.CONFIRM_WORD, False),
])
def test_removal_needs_the_typed_phrase(typed, accepted):
    assert migrate.drop_state_confirmed(typed) is accepted


@pytest.mark.parametrize("package,failure,offered", [
    (True, Failure.NO_SPACE, True),
    (True, None, True),
    (True, Failure.INCOMPLETE, False),
    (False, Failure.NO_SPACE, False),
])
def test_removing_the_failed_attempt_is_offered_after_a_failed_package_move_only(package, failure, offered):
    flow = failed_flow(failure, package_host=package)
    assert flow.can_drop_state is offered
    assert flow.can_retry or not offered  # the normal retry comes with it


def test_removing_the_failed_attempt_is_not_offered_elsewhere():
    flow = running_flow(package_host=True)
    assert not flow.can_drop_state
    with pytest.raises(InvalidTransition):
        flow.restart_dropping_state()
    flow.finished(True)
    assert not flow.can_drop_state


def failed_package_move(package_host, run_until, monkeypatch, tmp_path):
    leftover = tmp_path / "leftover"
    leftover.write_text("partial install")
    monkeypatch.setenv("FAKE_HOST_LEFTOVER", str(leftover))
    flow, ctl = reviewed(package_host, run_until, image=BLUEFIN)
    flow.proceed()
    flow.set_backup(migrate.BackupState.WAIVED)
    ctl.start(migrate.CONFIRM_WORD)
    run_until(lambda: flow.step is not MigrateStep.RUNNING)
    assert flow.step is MigrateStep.FAILED and flow.can_drop_state, ctl.details
    return flow, ctl, leftover


def planned_removal(ctl, run_until):
    answers = []
    ctl.plan_drop_state(lambda plan, problem: answers.append((plan, problem)))
    run_until(lambda: answers)
    return answers[0]


def privileged_drop_state_calls(host):
    return [call for call in host.calls() if "--drop-state" in call and "--dry-run" not in call and "pkexec" in call]


def test_a_failed_package_move_is_retried_after_removing_its_state(package_host, run_until, monkeypatch, tmp_path):
    flow, ctl, leftover = failed_package_move(package_host, run_until, monkeypatch, tmp_path)
    plan, problem = planned_removal(ctl, run_until)
    assert problem == "" and plan.paths == (str(leftover),)
    # The listing needs no password and removes nothing.
    assert leftover.exists() and not privileged_drop_state_calls(package_host)
    assert ["flatpak-spawn", "--host", package_host.rebase_binary(), "rebase", "--target-image", BLUEFIN,
            "--target-backend", "ostree", "--drop-state", "--dry-run"] in package_host.calls()
    ctl.drop_state_and_retry(migrate.DROP_STATE_CONFIRMATION)
    assert flow.step is MigrateStep.RUNNING
    run_until(lambda: flow.step is not MigrateStep.RUNNING)
    # The fake tool exits 0 only when it read the phrase from stdin.
    assert flow.step is MigrateStep.DONE, ctl.details
    assert not leftover.exists()
    assert ["flatpak-spawn", "--host", "pkexec", package_host.rebase_binary(), "rebase", "--target-image", BLUEFIN,
            "--target-backend", "ostree", "--accept-cross-base", "--drop-state"] in package_host.calls()


def test_a_cancelled_removal_runs_nothing_privileged(package_host, run_until, monkeypatch, tmp_path):
    flow, ctl, leftover = failed_package_move(package_host, run_until, monkeypatch, tmp_path)
    before = len(package_host.calls())
    plan, _problem = planned_removal(ctl, run_until)
    assert plan is not None
    assert not any(call[:1] == ["pkexec"] or "pkexec" in call for call in package_host.calls()[before:])
    assert flow.step is MigrateStep.FAILED and leftover.exists()


@pytest.mark.parametrize("typed", ["", "drop", "migrate"])
def test_a_removal_without_the_phrase_runs_nothing(package_host, run_until, monkeypatch, tmp_path, typed):
    flow, ctl, leftover = failed_package_move(package_host, run_until, monkeypatch, tmp_path)
    before = len(package_host.calls())
    ctl.drop_state_and_retry(typed)
    assert flow.step is MigrateStep.FAILED and leftover.exists()
    assert len(package_host.calls()) == before


def test_a_refused_removal_is_shown_and_offers_nothing(package_host, run_until, monkeypatch, tmp_path):
    flow, ctl, leftover = failed_package_move(package_host, run_until, monkeypatch, tmp_path)
    monkeypatch.setenv("FAKE_HOST_DROP_STATE", "refused")
    plan, problem = planned_removal(ctl, run_until)
    assert plan is None and "boot transaction" in problem
    assert flow.step is MigrateStep.FAILED and leftover.exists()
    assert not privileged_drop_state_calls(package_host)


def test_nothing_to_remove_is_said_and_offers_nothing(package_host, run_until, monkeypatch, tmp_path):
    flow, ctl, _leftover = failed_package_move(package_host, run_until, monkeypatch, tmp_path)
    monkeypatch.setenv("FAKE_HOST_DROP_STATE", "empty")
    plan, problem = planned_removal(ctl, run_until)
    assert plan is None and problem == strings.MIGRATE_DROP_STATE_NOTHING


def test_a_dismissed_password_for_the_removal_is_a_permission_failure(package_host, run_until, monkeypatch, tmp_path):
    flow, ctl, leftover = failed_package_move(package_host, run_until, monkeypatch, tmp_path)
    monkeypatch.setenv("FAKE_HOST_PKEXEC", "dismiss")
    ctl.drop_state_and_retry(migrate.DROP_STATE_CONFIRMATION)
    run_until(lambda: flow.step is not MigrateStep.RUNNING)
    assert (flow.step, flow.failure) == (MigrateStep.FAILED, Failure.PERMISSION)
    assert leftover.exists()

