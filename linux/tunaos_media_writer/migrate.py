""""Move this computer to a new system" as a pure state machine, plus the parsers
for what the host tools print. No GTK and no processes here; the
MigrateController runs `bootc status` and `bootc-rebase` and feeds this.

probing → (unavailable | choose) → checking → review → confirm → running
→ (done | failed)

A system that a package host switched to keeps a way back: `bootc-rebase
status` names the old system and its "Previous system" entry, and the
choose page then also offers to go back to it (`bootc-rebase undo`), or
to remove it for good (`bootc-rebase commit`). A system that changed from
ostree to composefs offers the way back too (`bootc-rebase rollback`).

The check finds everything that the engine would refuse, so the review asks
for it: another base, hardware that stops working (the user must accept it),
and another desktop (the user can put the old desktop's settings aside).

Two kinds of host can move. A booted bootc system re-bases. A package host
(Fedora, Ubuntu, Arch: no bootc deployment, a package database) switches
directly with `bootc install to-existing-root`; its old system stays in the
boot menu as "Previous system" (docs/migrators.md, "Switch now, keep").
"""

from __future__ import annotations

import enum
import json
import os
import re
from collections import Counter
from dataclasses import dataclass, replace
from typing import Callable

from . import logos, protocol, strings
from .policy import Policy
from .rules import CATALOG_PATH, Rules

CONFIRM_WORD = "migrate"
# drop_state::CONFIRMATION of bootc-migrate-core: the phrase that the engine
# reads from stdin before `bootc-rebase --drop-state` removes anything.
DROP_STATE_CONFIRMATION = "drop state"
PREFLIGHT_FILE = "preflight.json"  # beside the state file

# The "linux-keep" column of docs/data-contract.json (tests/test_migrate.py
# fails when they differ). Its evidence covers one case only: see keep_proven.
LINUX_KEEP = {
    "files": "carried",
    "account": "carried",
    "password": "carried",
    "wifi": "carried",
    "wallpaper": "unproven",
    "browser": "unproven",
    "apps": "unproven",
    "dotfiles": "carried",
    "ssh": "unproven",
}
# PRETTY_NAME of Bluefin, "Bluefin (Version: …)". Not "Bluefin LTS".
_BLUEFIN = re.compile(r"Bluefin( \(.*)?")


class MigrateStep(enum.Enum):
    PROBING = "probing"
    UNAVAILABLE = "unavailable"
    CHOOSE = "choose"
    CHECKING = "checking"
    REVIEW = "review"
    CONFIRM = "confirm"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"


# The steps on which the way back works: the opening page (before any probe)
# and the list of systems.
WAY_BACK_STEPS = (MigrateStep.PROBING, MigrateStep.CHOOSE)


class HostKind(enum.Enum):
    BOOTC = "bootc"  # a booted bootc deployment: re-base
    PACKAGE = "package"  # a package-managed host: direct install beside it


class Route(enum.Enum):
    """The kind of move, as far as the way back differs."""

    PACKAGE = "package"  # a package host: "Previous system" in the boot menu
    COMPOSEFS = "composefs"  # ostree to composefs: the firmware starts the old one
    OSTREE = "ostree"  # composefs to ostree: BootNext, or the menu with an encrypted /boot
    BOOTC = "bootc"  # ostree to ostree: the app runs `bootc rollback`
    OTHER = "other"  # the previous entry of the boot menu


class Unavailable(enum.Enum):
    NOT_BOOTC = "not-bootc"
    PERMISSION = "permission"


class BackupState(enum.Enum):
    """The answer to the backup question, as in the preflight result
    (catalog/schema/preflight.v1.schema.json, docs/adr/0003)."""

    NOT_ANSWERED = "not-answered"
    CONFIRMED = "confirmed"  # the person has a copy
    WAIVED = "waived"  # they continue without one


class InvalidTransition(RuntimeError):
    pass


def proven_hosts(linux: dict) -> frozenset[HostKind]:
    """The kinds of computer that a run from this app proved, from the
    `proven` list of a `linux` block. Results on Windows and macOS say
    nothing about a move from Linux."""
    results = linux.get("proven")
    hosts = [result.get("host") for result in results if isinstance(result, dict)] if isinstance(results, list) else []
    return frozenset(kind for kind in HostKind if kind.value in hosts)


class Failure(enum.Enum):
    """Why a move failed, for the plain sentence and the next step."""

    NO_SPACE = "no-space"
    NETWORK = "network"
    PERMISSION = "permission"
    INCOMPLETE = "incomplete"  # the bundled tool is missing
    SIGNATURE = "signature"  # nobody that the tool trusts signed the image
    OTHER = "other"


_NO_SPACE = re.compile(r"no space left on device|os error 28|not enough (free )?space|ENOSPC", re.IGNORECASE)
_NETWORK = re.compile(
    r"failed to fetch|error sending request|dns error|name resolution|could not resolve|connection refused"
    r"|connection reset|network is unreachable|timed out|tls handshake",
    re.IGNORECASE,
)


_SIGNATURE = re.compile(r"is not signed by a trusted signer", re.IGNORECASE)


def failure_reason(stderr: list[str]) -> str:
    """The tool's own report of a failure: from its last "Error:" line to the
    end. The lines after it name the causes, the deepest last, so one line
    alone can miss the point. Without an "Error:" line: the last line."""
    for index in reversed(range(len(stderr))):
        if stderr[index].startswith("Error:"):
            return "\n".join(line.strip() for line in stderr[index:] if line.strip())
    return last_line(stderr)


def classify_failure(error: str) -> Failure:
    """The kind of a failed move, from failure_reason()."""
    if _SIGNATURE.search(error):
        return Failure.SIGNATURE
    if _NO_SPACE.search(error):
        return Failure.NO_SPACE
    if _NETWORK.search(error):
        return Failure.NETWORK
    return Failure.OTHER


# The stages of a running move (strings.MIGRATE_STAGES), and the output
# lines of bootc-rebase that start each one. Its routes print different
# markers: `[phaseN]` / `=== Phase N` (composefs), `[pull]` / `[deploy]` /
# `Bootloader:` (ostree), and `=== Step N/8 · …` (the alongside install of
# a package host).
_RUN_STAGE_MARKERS = (
    re.compile(r"^Route:|=== Phase 0|\[preflight\]|^phase \d+/\d+: preflight|=== Step 1/", re.IGNORECASE),
    re.compile(r"^Pulling|=== Pull:|=== Phase [12]\b|\[phase[12]\]|\[pull\]|^phase \d+/\d+: (import|pull)"
               r"|=== Step 2/", re.IGNORECASE),
    re.compile(r"\[deploy\]|=== Phase [34]\b|\[phase[34]\]|/etc: 3-way merge|^phase \d+/\d+: deploy"
               r"|=== Step [3-7]/|^Staged deployment verified", re.IGNORECASE),
    re.compile(r"\[phase5\]|^Bootloader:|^phase \d+/\d+: bootloader|=== Step 8/|^Finalizing the staged deployment",
               re.IGNORECASE),
)
RUN_STAGE_COUNT = len(_RUN_STAGE_MARKERS)
# From this stage on the move changes what the computer starts: the package
# route empties /boot, and `bootc switch` has staged the new system.
INSTALL_STAGE = 2

# From this line on nothing proves that no new system is staged: `bootc switch`
# can stage it and then exit with an error.
_SWITCH_STARTED = re.compile(r"^Staging deployment of .* via `bootc switch`")

BOOT_ID_PATH = "/proc/sys/kernel/random/boot_id"  # new after every restart

# What the tool says about earlier work that did not finish.
_PENDING = re.compile(r"Pending OSTree transaction")
_BOOT_TXN = re.compile(r"\[boot-txn\] (?:existing transaction|startup classification):.*")
_BOOT_TXN_SETTLED = re.compile(r"classification[=:] ?(?:complete|failed)\b")


def read_boot_id(path: str = BOOT_ID_PATH) -> str:
    """The id of the running boot, or "" when it cannot be read."""
    try:
        with open(path, encoding="ascii") as fh:
            return fh.read().strip()
    except (OSError, ValueError):
        return ""


def reports_unfinished_work(line: str, host: HostKind) -> bool:
    """This output line of bootc-rebase reports an earlier install that can
    still change what the computer starts. On a package host every boot
    journal counts: there /boot is replaced, however the journal ended."""
    if _PENDING.search(line):
        return True
    journal = _BOOT_TXN.search(line)
    return bool(journal) and (host is HostKind.PACKAGE or not _BOOT_TXN_SETTLED.search(journal.group()))


def run_stage(line: str) -> int | None:
    """The stage (0-based) that this output line starts, or None."""
    text = line.strip()
    for index in reversed(range(RUN_STAGE_COUNT)):
        if _RUN_STAGE_MARKERS[index].search(text):
            return index
    return None


_SCAN_PROGRESS = re.compile(r"\[scan\] ([0-9]{1,3})%")


def scan_progress(line: str) -> int | None:
    """The percentage of a `[scan] 42%` line: how much of the image the tool
    has read. None for any other line."""
    match = _SCAN_PROGRESS.fullmatch(line.strip())
    return min(int(match.group(1)), 100) if match else None


# The names of the desktops that bootc-rebase detects.
DESKTOP_NAMES = {"gnome": "GNOME", "kde": "KDE Plasma", "cosmic": "COSMIC", "niri": "Niri", "xfce": "XFCE"}

TUNAOS_REGISTRY = "ghcr.io/tuna-os/"
OHIO_REPO = "ghcr.io/tuna-os/ohio"  # no NVIDIA driver
OHIO_NVIDIA_REPO = "ghcr.io/tuna-os/ohio-nvidia"  # the open driver: Turing and newer


@dataclass(frozen=True)
class Offer:
    """A catalog entry with a `linux` platform block."""

    id: str
    name: str
    description: str
    image_ref: str
    desktop_name: str = ""
    base: str = ""
    proven: frozenset[HostKind] = frozenset()  # see proven_hosts()
    distinguisher: str = ""  # "Fedora" when another TunaOS image has the same desktop
    backend: str = ""  # "ostree" or "composefs"; a package host can move to ostree only
    logo: str = ""  # a link; logos.py checks and loads it
    logo_dark: str = ""  # for a dark background, when the logo is dark itself
    color: str = ""  # the brand colour, "#rrggbb"
    listing: str = ""  # the Bootables OWNER/ID; works where the id does
    display_name: str = ""  # the Bootables name, see with_listed()
    preview: bool = False  # its own project calls it a preview

    @property
    def repo(self) -> str:
        """The image without its tag or digest."""
        parts = _oci_parts(self.image_ref)
        return parts[0] + parts[1] if parts else self.image_ref

    @property
    def tunaos(self) -> bool:
        return self.image_ref.startswith(TUNAOS_REGISTRY)

    @property
    def title(self) -> str:
        """The display rule in catalog/README.md: "TunaOS GNOME (Fedora
        base)" for a TunaOS image, the product name ("Bluefin") for any
        other. The code name is never part of it."""
        if not self.tunaos:
            return self.display_name or self.name
        desktop = self.desktop_name or self.name
        if self.distinguisher:
            return strings.OFFER_TITLE_TUNAOS_DISTINCT.format(desktop=desktop, base=self.distinguisher)
        return strings.OFFER_TITLE_TUNAOS.format(desktop=desktop)

    @property
    def subtitle(self) -> str:
        """"Based on Fedora 44" for a TunaOS image, "GNOME, based on
        Universal Blue (Fedora)" for any other."""
        based_on = strings.OFFER_BASED_ON.format(base=self.base) if self.base else ""
        if self.tunaos:
            return based_on
        if self.desktop_name and self.base:
            return strings.OFFER_PRODUCT_SUBTITLE.format(desktop=self.desktop_name, base=self.base)
        return self.desktop_name or based_on

    @property
    def code_name(self) -> str:
        """Small print under a TunaOS entry: "Code name: Bonito". Empty when
        the title already shows the name."""
        if self.tunaos and self.desktop_name and self.name:
            return strings.OFFER_CODE_NAME.format(name=self.name)
        return ""


@dataclass(frozen=True)
class DesktopChange:
    """The desktops that a move changes between, by their shown names."""

    old: str
    new: str


@dataclass(frozen=True)
class ScanResult:
    """`bootc-rebase scan --json IMAGE`: compatible is None when no verdict
    was printed (the scan failed); error is then the last stderr line."""

    compatible: bool | None
    reasons: tuple[str, ...] = ()
    error: str = ""
    base_change: bool = False  # another base: the run needs --accept-cross-base
    desktop_change: DesktopChange | None = None
    hardware: tuple[str, ...] = ()  # hardware that stops working: needs --accept-hardware-gaps


@dataclass(frozen=True)
class PlanResult:
    """`bootc-rebase rebase --target-image IMAGE --plan`."""

    text: str
    ok: bool
    error: str = ""  # a plain sentence when not ok
    detail: str = ""  # the tool's own reason (last stderr line) for "Technical details"
    route: tuple[str, str] | None = None  # plan_route()


@dataclass(frozen=True)
class HostReport:
    """`bootc-rebase preflight --json`: what this computer starts from
    (bootc-migrate-core's host_report.rs). "unknown" and None are values
    that could not be read."""

    host: str  # "ostree", "composefs", "package" or "unknown"
    distro: str
    root_fs: str
    luks: bool | None
    lvm: bool | None
    esp: str  # where the EFI system partition is mounted
    decision: str  # "ready", "warning" or "refused"
    refusals: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()


# -- parsers ---------------------------------------------------------
def load_offers(path: str = CATALOG_PATH) -> list[Offer]:
    """Every catalog entry that has a `linux` platform block and is not
    `held`, in catalog order. Raises OSError/ValueError when the file is
    missing or malformed."""
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    entries = data.get("entries") if isinstance(data, dict) else None
    if not isinstance(entries, list):
        raise ValueError("catalog has no entries")
    offers = []
    for entry in entries:
        linux = entry.get("platforms", {}).get("linux") if isinstance(entry, dict) else None
        if not isinstance(linux, dict) or not isinstance(linux.get("imageRef"), str) or "held" in entry:
            continue
        offers.append(Offer(
            id=str(entry.get("id", "")),
            name=str(entry.get("name", "")),
            description=str(entry.get("description", "")),
            image_ref=linux["imageRef"],
            desktop_name=str(entry.get("desktopName", "")),
            base=str(entry.get("base", "")),
            proven=proven_hosts(linux),
            backend=str(entry.get("backend", "")),
            distinguisher=str(entry.get("distinguisher", "")),
            logo=str(entry.get("logo", "")),
            logo_dark=str(entry.get("logoDark", "")),
            color=str(entry.get("color", "")),
            listing=str(entry.get("listing", "")),
        ))
    return offers


def with_listed(offers: list[Offer], listed: dict[str, protocol.Listed]) -> list[Offer]:
    """The offers with the name, look and Preview mark of their Bootables
    listings (by entry id). Only display data changes. An empty field, or a
    logo or colour that logos.py refuses, keeps the bundled one. Offers that
    would get the same title keep their catalog names."""
    result = []
    for offer in offers:
        new = listed.get(offer.id)
        if new is not None:
            offer = replace(
                offer,
                logo=logos.safe_link(new.logo) or offer.logo,
                logo_dark=logos.safe_link(new.logo_dark) or offer.logo_dark,
                color=new.color if logos.parse_color(new.color) else offer.color,
                display_name="" if offer.tunaos else new.display_name,
                preview=new.preview,
            )
        result.append(offer)
    # A name that falls back can meet another listed name, so look again.
    while True:
        titles = Counter(offer.title for offer in result)
        clashes = [i for i, offer in enumerate(result) if offer.display_name and titles[offer.title] > 1]
        if not clashes:
            return result
        for i in clashes:
            result[i] = replace(result[i], display_name="")


# An OCI ref, split for matching: registry host, /org/name path, and the
# tag or the digest pin. Same shape as the cell refs in launch.py.
_OCI_REF = re.compile(
    r"([a-z0-9.-]+(?::[0-9]{1,5})?)"
    r"((?:/[a-z0-9]+(?:[._-][a-z0-9]+)*)+)"
    r"(?::([A-Za-z0-9_][A-Za-z0-9_.-]{0,127})|@sha256:([0-9a-f]{64}))"
)


def _oci_parts(ref: str) -> tuple[str, str, str, str] | None:
    """(host, path, tag, digest) of an OCI ref, or None when it has no
    such shape. Exactly one of tag and digest is set."""
    match = _OCI_REF.fullmatch(ref)
    if match is None:
        return None
    host, path, tag, digest = match.groups()
    return host, path, tag or "", digest or ""


def resolve_linked_image(offers: list[Offer], image: str) -> tuple[Offer, str] | None:
    """The offer a migrate link names and the ref the move pulls, or None
    when no offer matches. An entry id or its Bootables listing names the
    offer; an OCI ref names
    the offer whose image it is, tag included. The move always pulls the
    offer's own catalog ref, so the new system follows that tag for its
    updates. A ref with a digest, or one that names no offered image, is
    refused: the catalog, not the link, decides what this computer may
    move to."""
    parts = _oci_parts(image)
    for offer in offers:
        if offer.id == image or (offer.listing and offer.listing == image):
            return offer, offer.image_ref
        if parts is None or parts[3] or not parts[2]:
            continue
        offer_parts = _oci_parts(offer.image_ref)
        if offer_parts is not None and parts[:3] == offer_parts[:3]:
            return offer, offer.image_ref
    return None


def booted_image(status_json: str) -> str | None:
    """The image a `bootc status --json` host booted ("" when it booted
    something other than a container image), or None when it is not a
    booted bootc system (no `status.booted`)."""
    try:
        data = json.loads(status_json)
    except ValueError:
        return None
    status = data.get("status") if isinstance(data, dict) else None
    booted = status.get("booted") if isinstance(status, dict) else None
    if not isinstance(booted, dict):
        return None
    image = booted.get("image")
    image = image.get("image") if isinstance(image, dict) else None
    ref = image.get("image") if isinstance(image, dict) else None
    return ref if isinstance(ref, str) else ""


def booted_composefs(status_json: str) -> bool:
    """The `bootc status --json` host booted a composefs deployment."""
    try:
        return isinstance(json.loads(status_json)["status"]["booted"]["composefs"], dict)
    except (ValueError, KeyError, TypeError):
        return False


def stages_another_system(status_json: str) -> bool:
    """The next restart of the `bootc status --json` host can start another
    system: a rollback is queued, or a deployment of another image than the
    booted one is staged. A staged update of the same image is not one.

    A re-base that was finalized shows as a queued rollback, not as staged,
    and so does `bootc rollback`."""
    try:
        data = json.loads(status_json)
    except ValueError:
        return False
    status = data.get("status") if isinstance(data, dict) else None
    if not isinstance(status, dict):
        return False
    if status.get("rollbackQueued") is True:
        return True
    staged = status.get("staged")
    if not isinstance(staged, dict):
        return False
    image = staged.get("image")
    image = image.get("image") if isinstance(image, dict) else None
    ref = image.get("image") if isinstance(image, dict) else None
    return ref != booted_image(status_json)


def parse_host_report(stdout: str) -> HostReport | None:
    """The report of `bootc-rebase preflight --json`, or None when it has no
    decision that the app knows."""
    try:
        data = json.loads(stdout)
    except ValueError:
        return None
    if not isinstance(data, dict) or data.get("decision") not in ("ready", "warning", "refused"):
        return None

    def text(key: str) -> str:
        value = data.get(key)
        return value if isinstance(value, str) and value else "unknown"

    def flag(key: str) -> bool | None:
        value = data.get(key)
        return value if isinstance(value, bool) else None

    def texts(key: str) -> tuple[str, ...]:
        value = data.get(key)
        return tuple(str(item) for item in value) if isinstance(value, list) else ()

    return HostReport(text("host"), text("distro"), text("root_fs"), flag("luks"), flag("lvm"), text("esp"),
                      data["decision"], texts("refusals"), texts("warnings"))


def parse_scan(stdout: str) -> ScanResult:
    """The verdict of `bootc-rebase scan --json IMAGE`, and what the move
    changes on this computer."""
    try:
        data = json.loads(stdout)
    except ValueError:
        return ScanResult(None)
    if not isinstance(data, dict) or not isinstance(data.get("compatible"), bool):
        return ScanResult(None)
    issues = data.get("issues")
    change = data.get("desktop_change")
    desktop = None
    if isinstance(change, dict) and change.get("from") and change.get("to"):
        old, new = str(change["from"]), str(change["to"])
        desktop = DesktopChange(DESKTOP_NAMES.get(old, old), DESKTOP_NAMES.get(new, new))
    hardware = data.get("hardware")
    findings = hardware.get("findings") if isinstance(hardware, dict) else None
    return ScanResult(
        data["compatible"],
        tuple(str(issue) for issue in issues) if isinstance(issues, list) else (),
        base_change=data.get("base_change") in ("base", "family"),
        desktop_change=desktop,
        hardware=tuple(f"{f.get('subject', '')}: {f.get('detail', '')}" for f in findings or []
                       if isinstance(f, dict) and f.get("severity") == "blocking"),
    )


def plan_implemented(stdout: str) -> bool:
    """The `Route:` line of `rebase --plan` names an implemented route."""
    routes = [line for line in stdout.splitlines() if line.startswith("Route:")]
    return bool(routes) and all("not yet implemented" not in line for line in routes)


_ROUTE = re.compile(r"^Route:\s+(\w+) -> (\w+)\b", re.MULTILINE)


def plan_route(stdout: str) -> tuple[str, str] | None:
    """The backends of the `Route:` line: ("ostree", "composefs")."""
    match = _ROUTE.search(stdout)
    return (match.group(1), match.group(2)) if match else None


def package_source(stdout: str) -> bool:
    """`rebase --plan-json` on this host names a package-managed source.
    The tool prints a `Source:` line before the JSON object."""
    start = stdout.find("{")
    if start < 0:
        return False
    try:
        data = json.loads(stdout[start:])
    except ValueError:
        return False
    return isinstance(data, dict) and data.get("from") == "package"


_PACKAGE_DECISION = re.compile(r"^Package host decision:\s+(ready|refused)", re.IGNORECASE)
_PACKAGE_FINDING = re.compile(r"^\s*\[(REFUSED|WARNING)\]\s+(.*)$")
_HARDWARE_FINDING = re.compile(r"^\[BLOCKING\]\s+(.*)$")


def parse_package_readiness(stdout: str) -> ScanResult:
    """The verdict of `rebase --target-image IMAGE --dry-run` on a package
    host: the `Package host decision:` line, with the REFUSED lines (or, when
    it is ready, the WARNING lines) of the readiness report as reasons."""
    decision = None
    refused: list[str] = []
    warnings: list[str] = []
    hardware: list[str] = []
    for line in stdout.splitlines():
        blocking = _HARDWARE_FINDING.match(line)
        if blocking:
            hardware.append(blocking.group(1).strip())
            continue
        finding = _PACKAGE_FINDING.match(line)
        if finding:
            (refused if finding.group(1) == "REFUSED" else warnings).append(finding.group(2).strip())
            continue
        match = _PACKAGE_DECISION.match(line.strip())
        if match:
            decision = match.group(1).lower() == "ready"
    if decision is None:
        return ScanResult(None)
    return ScanResult(decision, tuple(warnings if decision else refused), hardware=tuple(hardware))


# WayBack.command of a bootc host that kept the old system as its previous
# deployment: `bootc rollback` makes it the next start, and then the computer
# restarts.
BOOTC_ROLLBACK = "bootc-rollback"


@dataclass(frozen=True)
class WayBack:
    """The old system that this computer can go back to, from `bootc-rebase
    status`. name is "" when the status does not say what it was. command:
    the bootc-rebase command that goes back, or BOOTC_ROLLBACK for `bootc
    rollback`. removable: the app can also delete the old system."""

    name: str = ""
    command: str = "undo"
    removable: bool = True


def _status_fields(stdout: str) -> dict[str, str]:
    """The "Name: value" lines of `bootc-rebase status`."""
    fields: dict[str, str] = {}
    for line in stdout.splitlines():
        key, sep, value = line.strip().partition(":")
        if sep:
            fields.setdefault(key.strip(), value.strip())
    return fields


def reports_move_not_started(stdout: str, composefs: bool, package_host: bool) -> bool:
    """`bootc-rebase status` shows a move whose new system does not run: the
    next restart can start it. composefs and package_host say what runs now.
    bootc does not know of these moves. A CoreMigration report seen from the
    ostree side has no "State:" line when /var is a filesystem of its own."""
    fields = _status_fields(stdout)
    route = fields.get("Route", "")
    return ("State" in fields  # "staged, not booted yet"
            or (not composefs and route.endswith("composefs via CoreMigration"))
            or (composefs and route.endswith("via OstreeInstall"))
            or (package_host and route.endswith("via PackageInstall")))


@dataclass(frozen=True)
class RemovalPlan:
    """What `bootc-rebase commit --plan-json` says Remove would do. refusal
    set means it would do nothing."""

    old_system: str | None
    refusal: str | None
    delete: tuple[tuple[str, int], ...]  # (path, bytes)
    keep: tuple[tuple[str, str], ...]  # (path, reason)
    firmware: tuple[str, ...]
    total_bytes: int


def parse_removal_plan(stdout: str) -> RemovalPlan | None:
    """The plan object among the lines of the tool; None when there is none,
    or a field is missing or has the wrong type."""

    def typed(value: object, *types: type):
        if type(value) not in types:  # exact: a bool is not a size
            raise TypeError(value)
        return value

    for line in stdout.splitlines():
        try:
            data = json.loads(line)
            typed(data, dict)
        except (ValueError, TypeError):
            continue  # a warning or another line
        try:
            return RemovalPlan(
                old_system=typed(data["old_system"], str, type(None)),
                refusal=typed(data["refusal"], str, type(None)),
                delete=tuple((typed(t["path"], str), typed(t["bytes"], int))
                             for t in typed(data["delete"], list)),
                keep=tuple((typed(k["path"], str), typed(k["reason"], str))
                           for k in typed(data["keep"], list)),
                firmware=tuple(typed(f, str) for f in typed(data["firmware"], list)),
                total_bytes=typed(data["total_bytes"], int))
        except (KeyError, TypeError):
            return None
    return None


@dataclass(frozen=True)
class DropStatePlan:
    """What `bootc-rebase rebase --drop-state --dry-run` says a retry removes.
    refusal set means it removes nothing."""

    paths: tuple[str, ...]
    refusal: str | None


_DROP_STATE_REFUSED = re.compile(r"^Drop state refused:\s*(.+)$")


def parse_drop_state_plan(stdout: str) -> DropStatePlan | None:
    """The drop-state block among the lines of the tool (the readiness report
    may follow it); None when there is none."""
    lines = stdout.splitlines()
    for number, line in enumerate(lines):
        if refused := _DROP_STATE_REFUSED.match(line):
            return DropStatePlan((), refused.group(1).strip())
        if line.startswith("Drop state: no leftover state"):
            return DropStatePlan((), None)
        if line.startswith("Drop state would permanently remove"):
            paths = []
            for path in lines[number + 1:]:
                if not path.startswith("  /"):
                    break
                paths.append(path.strip())
            return DropStatePlan(tuple(paths), None) if paths else None
    return None


def drop_state_confirmed(text: str) -> bool:
    """Whether what the person typed is the phrase that authorizes the removal."""
    return text.strip().casefold() == DROP_STATE_CONFIRMATION


def parse_way_back(stdout: str) -> WayBack | None:
    """`bootc-rebase status`: a package host that switched reports a
    `Rollback entry:`, and `Migrated from:` names the old system. After a
    change from ostree to composefs, the old system is there until the
    `Commit:` step removed it."""
    fields = _status_fields(stdout)
    name = fields.get("Migrated from", "")
    # Not booted yet, or the old system runs: `State:` or `Commit: not
    # applicable`. Already removed: `Commit: done`. The report of a package
    # move stays after all of these, so it alone does not make a way back.
    available = fields.get("Commit", "").startswith("available") and "State" not in fields
    if fields.get("Route", "").endswith("composefs via CoreMigration"):
        return WayBack(name, command="rollback", removable=False) if available else None
    if not fields.get("Rollback entry"):
        return None
    # An older tool prints no `Commit:` line: the report alone says it.
    return WayBack(name) if available or ("Commit" not in fields and "State" not in fields) else None


def _deployment_image(deployment: object) -> str:
    """The image ref of a deployment in `bootc status --json`, or "" when it
    has none."""
    image = deployment.get("image") if isinstance(deployment, dict) else None
    image = image.get("image") if isinstance(image, dict) else None
    ref = image.get("image") if isinstance(image, dict) else None
    return ref if isinstance(ref, str) else ""


def parse_bootc_way_back(status_json: str, offers: list[Offer]) -> WayBack | None:
    """The way back of a booted ostree host from `bootc status --json`: the
    previous deployment, when it is another system than the one that runs.
    `bootc rollback` makes it the next start.

    None when it cannot be said that the previous deployment is the system
    from before a move: there is none, it is the same image as the running
    one (a later update replaced the old system), the old system already
    starts next, the host runs composefs, or the status cannot be read.
    The name is the title of the offer with the same image, else ""."""
    try:
        status = json.loads(status_json)["status"]
        booted, rollback = status["booted"], status["rollback"]
        queued = status.get("rollbackQueued") is True
    except (ValueError, KeyError, TypeError):
        return None
    current, previous = _deployment_image(booted), _deployment_image(rollback)
    if (not current or not previous or current == previous or queued
            or any(isinstance(d.get("composefs"), dict) for d in (booted, rollback))):
        return None
    named = next((offer for offer in offers if offer.image_ref == previous), None)
    return WayBack(named.title if named else "", command=BOOTC_ROLLBACK, removable=False)


PCI_VENDOR_NVIDIA = 0x10DE
PCI_CLASS_DISPLAY = 0x03
# The first PCI device id of the Turing family (RTX 20, GTX 16). The open
# kernel module supports Turing and newer; older cards are below this id.
# windows/app/gpu_steering.go and bootc-migrate's hardware.rs use the same one.
NVIDIA_OPEN_FIRST_DEVICE_ID = 0x1E00


def nvidia_gpus(pci_devices: str) -> tuple[int, ...]:
    """The PCI device ids of the NVIDIA display controllers under
    pci_devices (/sys/bus/pci/devices). Empty when nothing can be read: no
    steering is better than no list of systems."""

    def read(device: str, name: str) -> int:
        with open(os.path.join(pci_devices, device, name), encoding="ascii") as fh:
            return int(fh.read(), 16)

    ids = []
    try:
        devices = sorted(os.listdir(pci_devices))
    except OSError:
        return ()
    for device in devices:
        try:
            if (read(device, "vendor") == PCI_VENDOR_NVIDIA
                    and read(device, "class") >> 16 == PCI_CLASS_DISPLAY):
                ids.append(read(device, "device"))
        except (OSError, ValueError):
            continue
    return tuple(ids)


def last_line(lines: list[str]) -> str:
    return next((line.strip() for line in reversed(lines) if line.strip()), "")


# -- the flow --------------------------------------------------------
def _check(check_id: str, status: str, reason: str = "", action: str = "stop", text: str = "", **extra) -> dict:
    check: dict = {"id": check_id, "status": status}
    if reason:
        check["reason"] = reason
    if status in ("block", "unknown"):
        check["alternative"] = {"action": action, "text": text or strings.PREFLIGHT_STOP}
    return {**check, **extra}


def preflight_result(report: HostReport | None, scan: ScanResult | None, gpu_warning: str,
                     accepted_hardware: bool, backup: dict, summary: dict) -> dict:
    """The preflight result (catalog/schema/preflight.v1.schema.json, docs/adr/0003)
    from what this app holds. A check that the app cannot read is `unknown`, never
    a pass. Report only: nothing in the app follows the verdict yet."""
    unread = strings.PREFLIGHT_UNREAD
    checks = []
    # The report has no free-space figure, so esp-space stays unknown; its
    # refusals are about the host and belong to system-state.
    checks.append(_check("esp-space", "unknown", strings.PREFLIGHT_NO_REPORT if report is None
                         else strings.PREFLIGHT_ESP_NOT_MEASURED))
    if report is None:
        checks.append(_check("encryption", "unknown", strings.PREFLIGHT_NO_REPORT))
        checks.append(_check("system-state", "unknown", strings.PREFLIGHT_NO_REPORT))
    else:
        if report.luks is None:
            checks.append(_check("encryption", "unknown", strings.PREFLIGHT_NO_REPORT))
        elif report.luks:
            checks.append(_check("encryption", "warn", strings.PREFLIGHT_ENCRYPTED))
        else:
            checks.append(_check("encryption", "pass"))
        if report.decision == "refused" or report.refusals:
            checks.append(_check("system-state", "block", "\n".join(report.refusals) or report.decision,
                                 "usb-try", strings.PREFLIGHT_USB_TRY))
        elif report.decision == "warning":
            checks.append(_check("system-state", "warn", "\n".join(report.warnings) or report.decision))
        elif report.decision == "ready" and report.host != "unknown":
            checks.append(_check("system-state", "pass"))
        else:
            checks.append(_check("system-state", "unknown", strings.PREFLIGHT_NO_REPORT))
    for check_id in ("disk-space", "secure-boot", "architecture", "ram", "network"):
        checks.append(_check(check_id, "unknown", unread))
    # A blocking hardware finding is not typed as Wi-Fi or GPU, so it holds both.
    if scan is None or scan.compatible is None:
        for check_id in ("wifi", "gpu"):
            checks.append(_check(check_id, "unknown", strings.PREFLIGHT_SCAN_MISSING, acknowledged=False))
    elif scan.hardware:
        for check_id in ("wifi", "gpu"):
            checks.append(_check(check_id, "unknown", "\n".join(scan.hardware), acknowledged=accepted_hardware))
    else:
        checks.append(_check("wifi", "pass"))
        checks.append(_check("gpu", "warn", gpu_warning) if gpu_warning else _check("gpu", "pass"))

    def open_check(check: dict) -> bool:
        return check["status"] == "block" or (
            check["status"] == "unknown" and not (check["id"] in ("wifi", "gpu") and check.get("acknowledged")))

    blocked = any(open_check(check) for check in checks) or backup["state"] == BackupState.NOT_ANSWERED.value
    return {"schemaVersion": 1, "platform": "linux", "checks": checks, "backup": backup, "summary": summary,
            "verdict": "blocked" if blocked else "ready"}


class MigrateFlow:
    def __init__(self, rules: Rules | None = None, state_path: str | None = None,
                 boot_id: str | None = None) -> None:
        """state_path: a file that exists while another system than the running
        one may start next, so that the app still knows it when it is opened
        again. It is written when a move or a change starts, because the tool
        goes on when the app closes. It is empty while that runs and when it
        did not finish. After a finished move or "Go back" it holds the
        boot_id of then, and counts until the computer has restarted."""
        self._state_path = state_path
        self._boot_id = read_boot_id() if boot_id is None else boot_id
        self.unfinished = False  # no page may promise that the old system starts
        self._lasting = False  # and a restart does not change that
        # What to restore when the move or change that runs had no effect.
        self._before: tuple[bool, bool, str | None] = (False, False, None)
        self._installing = False  # the move that runs reached a risky point
        self._load_state()
        self.rules = rules or Rules(Policy())
        self.step = MigrateStep.PROBING
        self.unavailable: Unavailable | None = None
        self.host_kind = HostKind.BOOTC
        self.booted: str = ""
        self.offers: list[Offer] = []
        self._bundled_offers: list[Offer] = []  # offers, without the listings
        self._listed: dict[str, protocol.Listed] = {}  # see set_listed()
        self.selected: Offer | None = None
        self.scan: ScanResult | None = None
        self.plan: PlanResult | None = None
        # The computer check of a bootc host; see preflight_started().
        self.preflight: HostReport | None = None
        self.preflight_error = ""  # why there is no report
        self._preflight_running = False
        self.log: list[str] = []
        self.run_stage = 0  # index into strings.MIGRATE_STAGES while running
        self.scan_percent: int | None = None  # how much of the image the tool has read
        self.accept_hardware = False  # the user accepts that some hardware stops working
        self.reset_desktop = False  # put the old desktop's settings aside
        self._reset_backup()  # the backup answer, see set_backup()
        self.error = ""  # the raw reason of a failure (failure_reason())
        self.failure: Failure | None = None
        self.way_back_to: WayBack | None = None  # the old system this computer can go back to
        self.planning_removal = False
        self.probing = False  # probe() is in flight
        self.removal_plan: RemovalPlan | None = None  # what Remove may now delete
        self.going_back = False  # `bootc-rebase undo` is running
        self.removing = False  # `bootc-rebase commit` is running
        self.nvidia_gpus: tuple[int, ...] = ()  # PCI device ids, see nvidia_gpus()
        self.linked_image: str = ""  # the image value of a migrate link, until it resolves
        self.linked_switch: str = "keep"  # the link's switch mode; only "keep" exists here
        self.linked_offer: Offer | None = None  # the offer the link resolved to
        self.linked_ref: str = ""  # the exact ref the move pulls for the linked offer
        self.usb_only_offer: Offer | None = None  # a linked system that only a USB stick can install here
        self._notice: str | None = None
        self._listeners: list[Callable[["MigrateFlow"], None]] = []
        self._line_listeners: list[Callable[[str], None]] = []

    # -- observation -------------------------------------------------
    def connect(self, listener: Callable[["MigrateFlow"], None]) -> None:
        self._listeners.append(listener)

    def connect_log(self, listener: Callable[[str], None]) -> None:
        """Called with every line the running migration prints."""
        self._line_listeners.append(listener)

    def _changed(self) -> None:
        for listener in list(self._listeners):
            listener(self)

    def _require(self, *steps: MigrateStep) -> None:
        if self.step not in steps:
            raise InvalidTransition(f"{self.step.value} does not accept this")

    def notify(self, message: str) -> None:
        """A one-off message for a toast (the step does not change)."""
        self._notice = message
        self._changed()

    def take_notice(self) -> str | None:
        notice, self._notice = self._notice, None
        return notice

    @property
    def unavailable_message(self) -> str:
        if self.unavailable is Unavailable.PERMISSION:
            return strings.MIGRATE_PROBE_PERMISSION
        return strings.MIGRATE_NOT_BOOTC

    @property
    def visible_offers(self) -> list[Offer]:
        """The offers, minus the image this computer already runs and the
        ones that the organization does not allow, the proven ones first
        (catalog order within each group). A package host can move to
        an ostree image only. When Ohio (NVIDIA) fits the graphics card, it
        comes before Ohio. The organization's DefaultImage comes first."""
        offers = [offer for offer in self.offers if offer.image_ref != self.booted and self._allows(offer)]
        if self.host_kind is HostKind.PACKAGE:
            offers = [offer for offer in offers if offer.backend == "ostree"]
        offers.sort(key=self.experimental)
        repos = [offer.repo for offer in offers]
        if self._ohio_nvidia_fits and OHIO_REPO in repos and OHIO_NVIDIA_REPO in repos:
            ohio, nvidia = repos.index(OHIO_REPO), repos.index(OHIO_NVIDIA_REPO)
            if ohio < nvidia and self.experimental(offers[ohio]) == self.experimental(offers[nvidia]):
                offers.insert(ohio, offers.pop(nvidia))
        offers.sort(key=lambda offer: not self.rules.preselects(offer.image_ref, offer.id))
        return offers

    def experimental(self, offer: Offer) -> bool:
        """No run from this app proved a move to offer on this kind of
        computer."""
        return self.host_kind not in offer.proven

    @property
    def none_allowed(self) -> bool:
        """The organization allows none of the systems: the limit alone
        leaves the list empty, whatever this computer runs."""
        return self.rules.limited and bool(self.offers) and not any(map(self._allows, self.offers))

    def _allows(self, offer: Offer) -> bool:
        return not self.rules.limited or self.rules.allows(offer.image_ref, offer.id)

    @property
    def default_offer(self) -> Offer | None:
        """The listed system that DefaultImage names."""
        return next((o for o in self.visible_offers if self.rules.preselects(o.image_ref, o.id)), None)

    @property
    def top_offer(self) -> Offer | None:
        """The system in a group of its own: the one a link named, else the
        organization's DefaultImage."""
        return self.linked_offer if self.linked_offer in self.visible_offers else self.default_offer

    @property
    def shows_offers_group(self) -> bool:
        """The group for the proven systems has a row: one of them below
        the top system, or the one that says the list is empty."""
        offers, top = self.visible_offers, self.top_offer
        return not offers or any(offer != top and not self.experimental(offer) for offer in offers)

    def _refusal(self, offer: Offer) -> str:
        """Why the organization does not let this computer move to offer."""
        if self.rules.migrate_off:
            return strings.TURNED_OFF
        return "" if self._allows(offer) else strings.IMAGE_NOT_ALLOWED

    @property
    def _ohio_nvidia_fits(self) -> bool:
        """This computer has NVIDIA graphics, and the driver in Ohio
        (NVIDIA) supports every card."""
        return bool(self.nvidia_gpus) and min(self.nvidia_gpus) >= NVIDIA_OPEN_FIRST_DEVICE_ID

    def gpu_warning(self, offer: Offer) -> str:
        """Why an Ohio system does not match the NVIDIA graphics of this
        computer, or "". It names Ohio (NVIDIA) only when that system is in
        the list and fits. A warning, not a refusal: the user can go on."""
        if not self.nvidia_gpus:
            return ""
        if offer.repo == OHIO_NVIDIA_REPO and not self._ohio_nvidia_fits:
            return strings.MIGRATE_NVIDIA_TOO_OLD
        if offer.repo != OHIO_REPO:
            return ""
        better = next((o for o in self.visible_offers if o.repo == OHIO_NVIDIA_REPO), None)
        if better is None or not self._ohio_nvidia_fits:
            return strings.MIGRATE_NO_NVIDIA_DRIVER
        return f"{strings.MIGRATE_NO_NVIDIA_DRIVER} {strings.MIGRATE_NVIDIA_CHOOSE.format(name=better.title)}"

    @property
    def can_reset_desktop(self) -> bool:
        """The move changes the desktop, on a route that can put the settings
        of the old one aside (`--de-migrate`)."""
        return (self.host_kind is HostKind.BOOTC and self.scan is not None and self.scan.desktop_change is not None
                and self.plan is not None and self.plan.route != ("composefs", "ostree"))

    @property
    def move_flags(self) -> tuple[str, ...]:
        """What the review settled, as `bootc-rebase rebase` flags."""
        flags = []
        # No package moves over on the package route, so another family
        # (Ubuntu to Fedora) loses nothing more.
        if self.host_kind is HostKind.PACKAGE or (self.scan is not None and self.scan.base_change):
            flags.append("--accept-cross-base")
        if self.scan is not None and self.scan.hardware and self.accept_hardware:
            flags.append("--accept-hardware-gaps")
        if self.can_reset_desktop and self.reset_desktop:
            flags.append("--de-migrate")
        return tuple(flags)

    @property
    def summary(self) -> tuple[str, ...]:
        """What happens to this computer, in plain words, for the review."""
        if self.host_kind is HostKind.PACKAGE:
            return strings.MIGRATE_SUMMARY_PACKAGE
        if self.plan is not None and self.plan.route == ("ostree", "composefs"):
            return strings.MIGRATE_SUMMARY_COMPOSEFS
        return strings.MIGRATE_SUMMARY

    @property
    def keep_proven(self) -> bool:
        """This move is the one that the contract's evidence covers: Bluefin
        to Dakota, starting from ostree, btrfs on LUKS."""
        report = self.preflight
        return (report is not None and self.selected is not None and self.selected.id == "dakota"
                and report.host == "ostree" and _BLUEFIN.fullmatch(report.distro) is not None
                and report.root_fs == "btrfs" and report.luks is True)

    @property
    def keep_statuses(self) -> dict[str, str]:
        """The status of each class of data for this move."""
        return dict(LINUX_KEEP) if self.keep_proven else dict.fromkeys(LINUX_KEEP, "unproven")

    @property
    def lost_programs(self) -> str:
        """The programs of this computer that no move carries."""
        if self.host_kind is HostKind.PACKAGE:
            return strings.MIGRATE_KEEP_PACKAGES
        return strings.MIGRATE_KEEP_LAYERED

    @property
    def route(self) -> Route:
        if self.host_kind is HostKind.PACKAGE:
            return Route.PACKAGE
        if self.plan is not None and self.plan.route == ("ostree", "composefs"):
            return Route.COMPOSEFS
        if self.plan is not None and self.plan.route == ("composefs", "ostree"):
            return Route.OSTREE
        if self.plan is not None and self.plan.route == ("ostree", "ostree"):
            return Route.BOOTC
        return Route.OTHER

    @property
    def way_back(self) -> str:
        return {Route.PACKAGE: strings.MIGRATE_WAY_BACK_PACKAGE,
                Route.COMPOSEFS: strings.MIGRATE_WAY_BACK_COMPOSEFS,
                Route.OSTREE: strings.MIGRATE_WAY_BACK_OSTREE,
                Route.BOOTC: strings.MIGRATE_WAY_BACK_BOOTC,
                Route.OTHER: strings.MIGRATE_WAY_BACK}[self.route]

    @property
    def go_back_title(self) -> str:
        """The shared name of the "go back" row, or "" when there is no way back."""
        return strings.GO_BACK if self.way_back_to is not None else ""

    @property
    def go_back_subtitle(self) -> str:
        if self.way_back_to is not None and self.way_back_to.name:
            return strings.MIGRATE_GO_BACK_SUBTITLE_NAMED.format(name=self.way_back_to.name)
        return strings.MIGRATE_GO_BACK_SUBTITLE

    @property
    def go_back_heading(self) -> str:
        """The heading of the confirmation: it names the old system."""
        if self.way_back_to is None:
            return ""
        if self.way_back_to.name:
            return strings.MIGRATE_GO_BACK.format(name=self.way_back_to.name)
        return strings.MIGRATE_GO_BACK_UNNAMED

    @property
    def go_back_confirm_body(self) -> str:
        """What the confirm dialog of "go back" says, and what goes back."""
        if self.way_back_to is not None and self.way_back_to.command == BOOTC_ROLLBACK:
            return strings.MIGRATE_GO_BACK_CONFIRM_BODY_BOOTC
        return strings.MIGRATE_GO_BACK_CONFIRM_BODY

    @property
    def remove_title(self) -> str:
        """The shared name of the "remove the old system" row."""
        return strings.REMOVE_OLD_SYSTEM if self.way_back_to is not None else ""

    @property
    def remove_subtitle(self) -> str:
        if self.way_back_to is not None and self.way_back_to.name:
            return strings.MIGRATE_REMOVE_SUBTITLE_NAMED.format(name=self.way_back_to.name)
        return strings.MIGRATE_REMOVE_SUBTITLE

    @property
    def remove_heading(self) -> str:
        """The heading of the confirmation: it names the old system."""
        if self.way_back_to is None:
            return ""
        if self.way_back_to.name:
            return strings.MIGRATE_REMOVE_PREVIOUS.format(name=self.way_back_to.name)
        return strings.MIGRATE_REMOVE_PREVIOUS_UNNAMED

    @property
    def failure_text(self) -> tuple[str, str]:
        """(title, body) of the failed page in plain words: what happened,
        what to do next, and whether the old system still starts."""
        title, body = self.failure_summary
        safety = self.failure_safety
        if self.unfinished and self.error:  # else the page has no Technical details
            safety = f"{safety} {strings.MIGRATE_PHOTO_DETAILS}"
        return title, f"{body}\n\n{safety}"

    @property
    def failure_safety(self) -> str:
        """Whether the old system still starts, as far as the app knows."""
        return strings.MIGRATE_OLD_SYSTEM_UNSURE if self.unfinished else strings.MIGRATE_OLD_SYSTEM_STARTS

    @property
    def failure_summary(self) -> tuple[str, str]:
        """(title, body): what happened and what to do next. The app's own
        words and the picked system's name, nothing that a tool printed."""
        name = self.selected.title if self.selected else ""
        title = strings.MIGRATE_FAILED_TITLE.format(name=name)
        if self.failure is Failure.NO_SPACE:
            return strings.MIGRATE_NO_SPACE_TITLE, strings.MIGRATE_NO_SPACE.format(name=name)
        if self.failure is Failure.NETWORK:
            return title, strings.MIGRATE_NETWORK.format(name=name)
        if self.failure is Failure.PERMISSION:
            return title, strings.MIGRATE_PERMISSION
        if self.failure is Failure.INCOMPLETE:
            return title, strings.ERROR_HELPER_MISSING
        if self.failure is Failure.SIGNATURE:
            return title, strings.MIGRATE_SIGNATURE.format(name=name)
        body = f"{strings.MIGRATE_FAILED_FALLBACK} {strings.MIGRATE_FAILED_NEXT}"
        if self.error:
            body = f"{body} {strings.MIGRATE_SEND_DETAILS}"
        return title, body

    @property
    def can_retry(self) -> bool:
        return self.step is MigrateStep.FAILED and self.failure is not Failure.INCOMPLETE

    @property
    def can_drop_state(self) -> bool:
        """A move failed on a package host: its partial target state may be
        what stops the next try, and can be removed. Not offered on a bootc
        host, whose state belongs to the running system."""
        return self.can_retry and self.host_kind is HostKind.PACKAGE

    @property
    def can_continue(self) -> bool:
        return (self.step is MigrateStep.REVIEW and not self.refused and self.scan is not None and self.scan.compatible is True
                and self.plan is not None and self.plan.ok and (self.accept_hardware or not self.scan.hardware))

    @property
    def refused(self) -> bool:
        """The computer check says that this computer must not move."""
        return self.preflight is not None and self.preflight.decision == "refused"

    @property
    def busy(self) -> bool:
        """The host is being changed; nothing may interrupt it."""
        return self.step is MigrateStep.RUNNING or self.going_back or self.removing

    # -- transitions -------------------------------------------------
    def probe_started(self) -> None:
        self._require(MigrateStep.PROBING, MigrateStep.UNAVAILABLE)
        if self.busy or self.planning_removal:
            raise InvalidTransition("the old system is being changed")
        self.step = MigrateStep.PROBING
        self.probing = True
        self.unavailable = None
        self._changed()

    def probed(self, booted: str | None, offers: list[Offer], permission_denied: bool = False,
               package_host: bool = False, way_back: WayBack | None = None,
               nvidia_gpus: tuple[int, ...] = ()) -> None:
        """booted: see booted_image(); None = not a bootc system.
        package_host: not a bootc system, but bootc-rebase found a package
        database, so the direct install is open. way_back: see
        parse_way_back(). nvidia_gpus: see nvidia_gpus()."""
        self._require(MigrateStep.PROBING)
        if self.busy or self.planning_removal:
            raise InvalidTransition("the old system is being changed")
        self.probing = False
        self.nvidia_gpus = nvidia_gpus
        if permission_denied or (booted is None and not package_host):
            self.unavailable = Unavailable.PERMISSION if permission_denied else Unavailable.NOT_BOOTC
            self.step = MigrateStep.UNAVAILABLE
        else:
            self.host_kind = HostKind.PACKAGE if booted is None else HostKind.BOOTC
            self.booted = booted or ""
            self._reset_backup()
            self.offers = self._bundled_offers = offers
            self._apply_listed()
            self.way_back_to = way_back if booted is not None else None
            self.step = MigrateStep.CHOOSE
        self._changed()
        self._resolve_link()

    def way_back_found(self, way_back: WayBack | None) -> None:
        """The opening page learned of a way back before any probe of the
        computer. It changes nothing when a probe or a change is under way."""
        if self.step is not MigrateStep.PROBING or self.probing or self.busy or self.planning_removal:
            return
        if way_back != self.way_back_to:
            self.way_back_to = way_back
            self._changed()

    def set_listed(self, listed: dict[str, protocol.Listed]) -> None:
        """The Bootables listings arrived (the helper's `moves`). The list
        takes them at once; a check or a move in progress keeps the names it
        started with, until the list shows again."""
        self._listed = listed
        if self.step is MigrateStep.CHOOSE:
            self._apply_listed()
            self._changed()

    def _apply_listed(self) -> None:
        if not self._listed:
            return
        self.offers = with_listed(self._bundled_offers, self._listed)
        self.linked_offer = self._current(self.linked_offer)
        self.usb_only_offer = self._current(self.usb_only_offer)

    def _current(self, offer: Offer | None) -> Offer | None:
        """The offer in the list now with the id of this one."""
        if offer is None:
            return None
        return next((o for o in self.offers if o.id == offer.id), offer)

    def set_link(self, image: str, switch: str = "keep") -> None:
        """A migrate link arrived: remember it; resolve once the offers
        are known (now, when the choose step is already showing). The
        controller leaves the pages of another system first."""
        if self.step is MigrateStep.DONE:
            self.notify(strings.MIGRATE_LINK_AFTER_MOVE)
            return
        self.linked_image = image
        self.linked_switch = switch
        self.linked_offer = None
        self.linked_ref = ""
        self.usb_only_offer = None
        if self.step is MigrateStep.CHOOSE:
            self._resolve_link()

    def _resolve_link(self) -> None:
        """Match the stored link against the offers on the choose step. No
        match: clear the link and say why; the user picks by hand."""
        if not self.linked_image or self.step is not MigrateStep.CHOOSE:
            return
        resolved = resolve_linked_image(self.visible_offers, self.linked_image)
        if resolved is None:
            reason = self._link_refusal(self.linked_image)
            self.linked_image = ""
            self.linked_switch = "keep"
            self.notify(reason)
            return
        offer, ref = resolved
        self.linked_offer = offer
        self.linked_ref = ref
        if self.linked_switch != "keep":
            # The app has one way to move: say so, a link must not promise another.
            self.linked_switch = "keep"
            self.notify(strings.MIGRATE_LINK_KEEPS_OLD)
        self._changed()

    def _link_refusal(self, image: str) -> str:
        """Why the linked system is not one to pick on this computer."""
        known = resolve_linked_image(self.offers, image)
        if known is None:
            return strings.LINK_UNKNOWN_TARGET
        offer = known[0]
        if offer.image_ref == self.booted:
            return strings.MIGRATE_LINK_RUNNING.format(name=offer.title)
        if not self._allows(offer):
            return strings.IMAGE_NOT_ALLOWED
        self.usb_only_offer = offer
        return strings.MIGRATE_LINK_USB_ONLY.format(name=offer.title)

    @property
    def usb_only_reason(self) -> str:
        """Why this computer cannot move to usb_only_offer. visible_offers
        leaves out a system that does not run here for one reason only: a
        package host moves to an ostree image only."""
        if self.usb_only_offer is None:
            return ""
        return strings.MIGRATE_PACKAGE_OSTREE_ONLY.format(name=self.usb_only_offer.title)

    def clear_link(self) -> None:
        """The user picked a different system: the link no longer marks one."""
        self.linked_image = ""
        self.linked_switch = "keep"
        self.linked_offer = None
        self.linked_ref = ""

    def effective_image_ref(self, offer: Offer) -> str:
        """The ref the move pulls for this offer: the catalog's own ref. A
        link only marks an offer (resolve_linked_image never changes it)."""
        if self.linked_offer is not None and offer.id == self.linked_offer.id:
            return self.linked_ref
        return offer.image_ref

    def select(self, offer: Offer) -> bool:
        """False: the organization does not allow it."""
        self._require(MigrateStep.CHOOSE)
        if self.busy or self.planning_removal:
            raise InvalidTransition("the old system is being changed")
        refused = self._refusal(offer)
        if refused:
            self.notify(refused)
            return False
        offer = self._current(offer)
        if self.linked_offer is None or offer.id != self.linked_offer.id:
            self.clear_link()
        self.usb_only_offer = None
        self.selected = offer
        self.scan = None
        self.plan = None
        self.preflight = None
        self.preflight_error = ""
        self._preflight_running = False
        self.scan_percent = None
        self.accept_hardware = False
        self.reset_desktop = False
        self._reset_backup()
        self.step = MigrateStep.CHECKING
        self._changed()
        return True

    def scan_progressed(self, percent: int) -> None:
        """The tool has read this much of the image, in the check or at the
        start of the move."""
        self._require(MigrateStep.CHECKING, MigrateStep.RUNNING)
        self.scan_percent = percent
        self._changed()

    def set_accept_hardware(self, accepted: bool) -> None:
        self._require(MigrateStep.REVIEW)
        self.accept_hardware = accepted
        self._changed()

    def set_reset_desktop(self, reset: bool) -> None:
        self._require(MigrateStep.REVIEW)
        self.reset_desktop = reset
        self._changed()

    def scanned(self, result: ScanResult) -> None:
        self._require(MigrateStep.CHECKING)
        self.scan = result
        self._checked()

    def planned(self, result: PlanResult) -> None:
        self._require(MigrateStep.CHECKING)
        self.plan = result
        self._checked()

    def preflight_started(self) -> None:
        """The computer check runs too: the review waits for it."""
        self._require(MigrateStep.CHECKING)
        self._preflight_running = True

    def preflighted(self, report: HostReport | None, error: str = "") -> None:
        """A report that cannot be read blocks nothing: the engine runs its
        own checks at the move."""
        self._require(MigrateStep.CHECKING)
        self.preflight = report
        self.preflight_error = error
        self._preflight_running = False
        self._checked()

    def _checked(self) -> None:
        if self.scan is not None and self.plan is not None and not self._preflight_running:
            self.step = MigrateStep.REVIEW
        self._changed()

    def proceed(self) -> None:
        """Continue from the review to the typed confirmation."""
        if not self.can_continue:
            raise InvalidTransition("the selected system is not ready to migrate to")
        self.step = MigrateStep.CONFIRM
        self._changed()

    def _reset_backup(self) -> None:
        self.backup_state = BackupState.NOT_ANSWERED
        self.backup_where = ""  # where the copy is, in the person's words
        self.backup_opened = False  # they opened a file from the copy

    def set_backup(self, state: BackupState, where: str = "", opened: bool = False) -> None:
        """A copy is recommended and never required: WAIVED needs nothing else."""
        self._require(MigrateStep.CONFIRM)
        self.backup_state, self.backup_where, self.backup_opened = state, where.strip(), opened
        self._changed()

    @property
    def backup_answered(self) -> bool:
        """The move may start: no copy is wanted, or the person says where it
        is and that a file from it opens."""
        if self.backup_state is BackupState.CONFIRMED:
            return bool(self.backup_where) and self.backup_opened
        return self.backup_state is BackupState.WAIVED

    def backup(self) -> dict:
        """The `backup` object of the preflight result. An incomplete copy is
        not an answer."""
        if not self.backup_answered:
            return {"state": BackupState.NOT_ANSWERED.value}
        if self.backup_state is BackupState.WAIVED:
            return {"state": self.backup_state.value, "consequence": strings.BACKUP_CONSEQUENCE}
        return {"state": self.backup_state.value, "what": list(strings.BACKUP_WHAT), "where": self.backup_where,
                "verification": strings.BACKUP_VERIFICATION}

    def confirmation_matches(self, text: str) -> bool:
        if self.selected is None:
            return False
        typed = text.strip().casefold()
        accepted = {CONFIRM_WORD, self.selected.name, self.selected.title, self.selected.image_ref,
                    self.effective_image_ref(self.selected)}
        return typed in {word.casefold() for word in accepted}

    def preflight_result(self) -> dict:
        """What this app knows of the computer, the backup answer and the move,
        as the preflight result. The move does not depend on it."""
        name = self.selected.title if self.selected else ""
        steps = self.summary
        summary = {"willChange": [steps[2].format(name=name)], "kept": [steps[0], steps[1]],
                   "goBack": [self.way_back], "powerLoss": strings.POWER_LOSS_BODY}
        return preflight_result(self.preflight, self.scan, self.gpu_warning(self.selected) if self.selected else "",
                                self.accept_hardware, self.backup(), summary)

    def _write_preflight_result(self) -> None:
        """Beside the state file. A failure is logged and stops nothing."""
        if self._state_path is None:
            return
        path = os.path.join(os.path.dirname(self._state_path), PREFLIGHT_FILE)
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(self.preflight_result(), fh, indent=2)
        except (OSError, ValueError, TypeError, KeyError, IndexError) as error:
            self.log.append(f"Could not write the preflight result: {error}")

    def start(self, confirmation: str) -> bool:
        """False: the organization does not allow the move."""
        self._require(MigrateStep.CONFIRM)
        if not self.confirmation_matches(confirmation):
            raise InvalidTransition("confirmation does not match")
        refused = self._refusal(self.selected)
        if refused:
            self.notify(refused)
            return False
        if not self.backup_answered:
            raise InvalidTransition("the backup question is not answered")
        self.log = []
        self._write_preflight_result()
        self._begin_run()
        return True

    def restart_dropping_state(self) -> None:
        """After a failed move on a package host: run it again with the
        leftover target state removed. The person confirmed this in the
        app's own dialog, so no other answer is asked again."""
        self._require(MigrateStep.FAILED)
        if not self.can_drop_state:
            raise InvalidTransition("the failed move has no state to drop")
        self.log = []
        self._begin_run()

    def _begin_run(self) -> None:
        self.run_stage = 0
        self.scan_percent = None
        self.error = ""
        self.failure = None
        self.step = MigrateStep.RUNNING
        self._installing = False
        self._begin_change()
        self._changed()

    def output(self, line: str) -> None:
        self._require(MigrateStep.RUNNING)
        percent = scan_progress(line)
        if percent is not None:
            self.scan_progressed(percent)
            return
        self.log.append(line)
        for listener in list(self._line_listeners):
            listener(line)
        stage = run_stage(line)
        if ((stage is not None and stage >= INSTALL_STAGE) or _SWITCH_STARTED.match(line)
                or reports_unfinished_work(line, self.host_kind)):
            self._installing = True
        if stage is not None and stage > self.run_stage:
            self.run_stage = stage
            self._changed()

    def finished(self, ok: bool, error: str = "", failure: Failure | None = None) -> None:
        """failure: the kind when the caller knows it; else it is read from
        error, the tool's own report (failure_reason())."""
        self._require(MigrateStep.RUNNING)
        if ok:
            self._mark_waiting_for_restart()
            self.step = MigrateStep.DONE
        else:
            if not self._installing:
                self._undo_change()
            self.error = error
            self.failure = failure or classify_failure(error)
            self.step = MigrateStep.FAILED
        self._changed()

    def another_system_staged(self) -> None:
        """See stages_another_system() and reports_move_not_started(). Nothing
        is saved: the tools report it again for as long as it is there."""
        self.unfinished = True

    def _begin_change(self) -> None:
        """A move or a change of the previous system starts."""
        self._before = (self.unfinished, self._lasting, self._read_state())
        self.unfinished = self._lasting = True
        self._save_state("")

    def _undo_change(self) -> None:
        """It had no effect: keep what was known before it started."""
        self.unfinished, self._lasting, saved = self._before
        if saved is not None:
            self._save_state(saved)
        else:
            self._remove_state()

    def _mark_waiting_for_restart(self) -> None:
        """A move finished. This replaces what earlier moves left."""
        self.unfinished = True
        self._lasting = not self._boot_id  # an unknown boot never ends
        self._save_state(self._boot_id)

    def _read_state(self) -> str | None:
        """The saved boot id or "", or None when there is no record."""
        if self._state_path is None:
            return None
        try:
            with open(self._state_path, encoding="ascii", errors="replace") as fh:
                return fh.read().strip()
        except (FileNotFoundError, NotADirectoryError):
            return None
        except OSError:
            return ""

    def _remove_state(self) -> None:
        if self._state_path is None:
            return
        try:
            os.remove(self._state_path)
        except OSError:
            pass

    def _load_state(self) -> None:
        boot_id = self._read_state()
        if boot_id is None:
            return
        if boot_id and self._boot_id and boot_id != self._boot_id:
            self._remove_state()  # the computer has restarted
            return
        self.unfinished = True
        self._lasting = not boot_id

    def _save_state(self, boot_id: str) -> None:
        """A file that cannot be written leaves what this run knows."""
        if self._state_path is None:
            return
        try:
            os.makedirs(os.path.dirname(self._state_path), exist_ok=True)
            with open(self._state_path, "w", encoding="ascii") as fh:
                fh.write(boot_id)
        except OSError:
            pass

    def go_back_started(self) -> None:
        """`bootc-rebase undo --reboot` runs; the computer restarts when it
        succeeds."""
        self._require(*WAY_BACK_STEPS)
        if self.probing or self.busy or self.planning_removal:
            raise InvalidTransition("the old system is being changed")
        if self.way_back_to is None or self.removing or self.planning_removal:
            raise InvalidTransition("there is no previous system to go back to")
        self.going_back = True
        self._begin_change()
        self._changed()

    def go_back_finished(self) -> None:
        """The previous system is the default; the computer restarts."""
        self._mark_waiting_for_restart()

    def go_back_not_restarted(self, message: str) -> None:
        """`bootc rollback` made the previous system the next start and only
        the restart failed. There is nothing left to go back to: the row goes,
        so that a second go back cannot undo it, and the next restart ends
        the wait."""
        self.way_back_to = None
        self.going_back = False
        self._mark_waiting_for_restart()
        self.notify(message)

    def go_back_failed(self, message: str, changed: bool = True) -> None:
        """changed: the tool ran, so it may have changed what starts next."""
        if not changed:
            self._undo_change()
        self.going_back = False
        self.notify(message)

    def removal_plan_started(self) -> None:
        """`bootc-rebase commit --plan-json` runs; it changes nothing."""
        self._require(*WAY_BACK_STEPS)
        if self.probing or self.busy or self.planning_removal:
            raise InvalidTransition("the old system is being changed")
        if self.way_back_to is None or not self.way_back_to.removable or self.busy or self.planning_removal:
            raise InvalidTransition("there is no previous system to remove now")
        self.planning_removal = True
        self.removal_plan = None
        self._changed()

    def removal_planned(self, plan: RemovalPlan | None) -> None:
        """Only a plan that the tool does not refuse allows the removal."""
        self.planning_removal = False
        self.removal_plan = plan if plan is not None and plan.refusal is None else None
        self._changed()

    def remove_started(self) -> None:
        """`bootc-rebase commit --apply --yes` runs: the previous system is
        deleted for good."""
        self._require(*WAY_BACK_STEPS)
        if self.probing or self.busy or self.planning_removal:
            raise InvalidTransition("the old system is being changed")
        if self.way_back_to is None or self.going_back:
            raise InvalidTransition("there is no previous system to remove")
        self.removing = True
        self._begin_change()
        self._changed()

    def remove_finished(self, ok: bool, message: str, changed: bool = True) -> None:
        """changed: see go_back_failed()."""
        self.removing = False
        if ok:
            self.way_back_to = None
        if ok or not changed:
            self._undo_change()
        self.notify(message)

    def back(self) -> None:
        """One page back: review/checking → list, confirm → review,
        failed → list."""
        self._require(MigrateStep.CHECKING, MigrateStep.REVIEW, MigrateStep.CONFIRM, MigrateStep.FAILED)
        if self.step is MigrateStep.CONFIRM:
            self.step = MigrateStep.REVIEW
        else:
            self.step = MigrateStep.CHOOSE
            self._apply_listed()
        self._changed()
