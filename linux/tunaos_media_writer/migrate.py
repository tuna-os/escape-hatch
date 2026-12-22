""""Move this computer to TunaOS" as a pure state machine, plus the parsers
for what the host tools print. No GTK and no processes here; the
MigrateController runs `bootc status` and `bootc-rebase` and feeds this.

probing → (unavailable | choose) → checking → review → confirm → running
→ (done | failed)

A system that a package host switched to keeps a way back: `bootc-rebase
status` names the old system and its "Previous system" entry, and the
choose page then also offers to go back to it (`bootc-rebase undo`), or
to remove it for good (`bootc-rebase commit`).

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
from dataclasses import dataclass
from typing import Callable

from . import strings

CATALOG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "catalog.json")
CONFIRM_WORD = "migrate"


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


class HostKind(enum.Enum):
    BOOTC = "bootc"  # a booted bootc deployment: re-base
    PACKAGE = "package"  # a package-managed host: direct install beside it


class Unavailable(enum.Enum):
    NOT_BOOTC = "not-bootc"
    PERMISSION = "permission"


class InvalidTransition(RuntimeError):
    pass


class Status(enum.IntEnum):
    """How well an entry is proven, best first (the list order)."""

    GREEN = 0  # an end-to-end run on record (windows-x86_64 status "green")
    VERIFIED = 1  # verified bootable (macos-arm64 "verified")
    EXPERIMENTAL = 2


def entry_status(entry: dict) -> Status:
    """The catalog keeps proof per platform; the `linux` block has none,
    so the entry's best proof elsewhere ranks it."""
    platforms = entry.get("platforms") if isinstance(entry.get("platforms"), dict) else {}
    windows = platforms.get("windows-x86_64")
    if isinstance(windows, dict) and windows.get("status") == "green":
        return Status.GREEN
    macos = platforms.get("macos-arm64")
    if isinstance(macos, dict) and macos.get("verified") is True:
        return Status.VERIFIED
    return Status.EXPERIMENTAL


class Failure(enum.Enum):
    """Why a move failed, for the plain sentence and the next step."""

    NO_SPACE = "no-space"
    NETWORK = "network"
    PERMISSION = "permission"
    INCOMPLETE = "incomplete"  # the bundled tool is missing
    OTHER = "other"


_NO_SPACE = re.compile(r"no space left on device|os error 28|not enough (free )?space|ENOSPC", re.IGNORECASE)
_NETWORK = re.compile(
    r"failed to fetch|error sending request|dns error|name resolution|could not resolve|connection refused"
    r"|connection reset|network is unreachable|timed out|tls handshake",
    re.IGNORECASE,
)


def classify_failure(error: str) -> Failure:
    """The kind of a failed move, from the last line the tool printed."""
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
               r"|=== Step [3-7]/", re.IGNORECASE),
    re.compile(r"\[phase5\]|^Bootloader:|^phase \d+/\d+: bootloader|=== Step 8/", re.IGNORECASE),
)
RUN_STAGE_COUNT = len(_RUN_STAGE_MARKERS)


def run_stage(line: str) -> int | None:
    """The stage (0-based) that this output line starts, or None."""
    text = line.strip()
    for index in reversed(range(RUN_STAGE_COUNT)):
        if _RUN_STAGE_MARKERS[index].search(text):
            return index
    return None


TUNAOS_REGISTRY = "ghcr.io/tuna-os/"
OHIO_REPO = "ghcr.io/tuna-os/ohio"  # no NVIDIA driver
OHIO_NVIDIA_REPO = "ghcr.io/tuna-os/ohio-nvidia"  # the open driver: Turing and newer


@dataclass(frozen=True)
class Offer:
    """A catalog entry with a `linux` platform block."""

    id: str
    name: str
    description: str
    emoji: str
    image_ref: str
    desktop_name: str = ""
    base: str = ""
    status: Status = Status.EXPERIMENTAL
    distinguisher: str = ""  # "Fedora" when another TunaOS image has the same desktop
    backend: str = ""  # "ostree" or "composefs"; a package host can move to ostree only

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
            return self.name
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

    @property
    def experimental(self) -> bool:
        return self.status is Status.EXPERIMENTAL


@dataclass(frozen=True)
class ScanResult:
    """`bootc-rebase scan IMAGE`: compatible is None when no verdict was
    printed (the scan failed); error is then the last stderr line."""

    compatible: bool | None
    reasons: tuple[str, ...] = ()
    error: str = ""


@dataclass(frozen=True)
class PlanResult:
    """`bootc-rebase rebase --target-image IMAGE --plan`."""

    text: str
    ok: bool
    error: str = ""  # a plain sentence when not ok
    detail: str = ""  # the tool's own reason (last stderr line) for "Technical details"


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
            emoji=str(entry.get("emoji", "")),
            image_ref=linux["imageRef"],
            desktop_name=str(entry.get("desktopName", "")),
            base=str(entry.get("base", "")),
            status=entry_status(entry),
            backend=str(entry.get("backend", "")),
            distinguisher=str(entry.get("distinguisher", "")),
        ))
    return offers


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
    when no offer matches. An entry id names the offer; an OCI ref names
    the offer whose image it is, tag included. The move always pulls the
    offer's own catalog ref, so the new system follows that tag for its
    updates. A ref with a digest, or one that names no offered image, is
    refused: the catalog, not the link, decides what this computer may
    move to."""
    parts = _oci_parts(image)
    for offer in offers:
        if offer.id == image:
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


_VERDICT = re.compile(r"Compatible:\s+(YES|NO)\b")


def parse_scan(stdout: str) -> ScanResult:
    """The verdict of `bootc-rebase scan IMAGE` (text output): the
    `Compatible: YES|NO` line and the `  - reason` lines under it. `--json`
    does not carry the verdict, so the table is what the tool decides on."""
    lines = stdout.splitlines()
    for i, line in enumerate(lines):
        match = _VERDICT.match(line.strip())
        if match is None:
            continue
        reasons = []
        for reason in lines[i + 1:]:
            if not reason.startswith("  - "):
                break
            reasons.append(reason[4:].strip())
        return ScanResult(match.group(1) == "YES", tuple(reasons))
    return ScanResult(None)


def plan_implemented(stdout: str) -> bool:
    """The `Route:` line of `rebase --plan` names an implemented route."""
    routes = [line for line in stdout.splitlines() if line.startswith("Route:")]
    return bool(routes) and all("not yet implemented" not in line for line in routes)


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


def parse_package_readiness(stdout: str) -> ScanResult:
    """The verdict of `rebase --target-image IMAGE --dry-run` on a package
    host: the `Package host decision:` line, with the REFUSED lines (or, when
    it is ready, the WARNING lines) of the readiness report as reasons."""
    decision = None
    refused: list[str] = []
    warnings: list[str] = []
    for line in stdout.splitlines():
        finding = _PACKAGE_FINDING.match(line)
        if finding:
            (refused if finding.group(1) == "REFUSED" else warnings).append(finding.group(2).strip())
            continue
        match = _PACKAGE_DECISION.match(line.strip())
        if match:
            decision = match.group(1).lower() == "ready"
    if decision is None:
        return ScanResult(None)
    return ScanResult(decision, tuple(warnings if decision else refused))


@dataclass(frozen=True)
class WayBack:
    """The old system that this computer can go back to: `bootc-rebase
    status` after a package host switched. name is "" when the status does
    not say what the old system was."""

    name: str = ""


def parse_way_back(stdout: str) -> WayBack | None:
    """`bootc-rebase status`: a way back exists when it reports a
    `Rollback entry:`; `Migrated from:` names the old system."""
    fields = {}
    for line in stdout.splitlines():
        key, sep, value = line.strip().partition(":")
        if sep:
            fields.setdefault(key.strip(), value.strip())
    if not fields.get("Rollback entry"):
        return None
    return WayBack(fields.get("Migrated from", ""))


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
class MigrateFlow:
    def __init__(self) -> None:
        self.step = MigrateStep.PROBING
        self.unavailable: Unavailable | None = None
        self.host_kind = HostKind.BOOTC
        self.booted: str = ""
        self.offers: list[Offer] = []
        self.selected: Offer | None = None
        self.scan: ScanResult | None = None
        self.plan: PlanResult | None = None
        self.log: list[str] = []
        self.run_stage = 0  # index into strings.MIGRATE_STAGES while running
        self.error = ""  # the raw reason of a failure (last line the tool printed)
        self.failure: Failure | None = None
        self.way_back_to: WayBack | None = None  # the old system this computer can go back to
        self.going_back = False  # `bootc-rebase undo` is running
        self.removing = False  # `bootc-rebase commit` is running
        self.nvidia_gpus: tuple[int, ...] = ()  # PCI device ids, see nvidia_gpus()
        self.linked_image: str = ""  # the image value of a migrate link, until it resolves
        self.linked_switch: str = "keep"  # the link's switch mode (no Linux control shows it yet)
        self.linked_offer: Offer | None = None  # the offer the link resolved to
        self.linked_ref: str = ""  # the exact ref the move pulls for the linked offer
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
        """The offers, minus the image this computer already runs, best
        proven first (catalog order within the same status). A package host
        can move to an ostree image only. When Ohio (NVIDIA) fits the
        graphics card, it comes before Ohio."""
        offers = [offer for offer in self.offers if offer.image_ref != self.booted]
        if self.host_kind is HostKind.PACKAGE:
            offers = [offer for offer in offers if offer.backend == "ostree"]
        offers.sort(key=lambda offer: offer.status)
        repos = [offer.repo for offer in offers]
        if self._ohio_nvidia_fits and OHIO_REPO in repos and OHIO_NVIDIA_REPO in repos:
            ohio, nvidia = repos.index(OHIO_REPO), repos.index(OHIO_NVIDIA_REPO)
            if ohio < nvidia and offers[ohio].status is offers[nvidia].status:
                offers.insert(ohio, offers.pop(nvidia))
        return offers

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
    def summary(self) -> tuple[str, ...]:
        """What happens to this computer, in plain words, for the review."""
        if self.host_kind is HostKind.PACKAGE:
            return strings.MIGRATE_SUMMARY_PACKAGE
        return strings.MIGRATE_SUMMARY

    @property
    def way_back(self) -> str:
        if self.host_kind is HostKind.PACKAGE:
            return strings.MIGRATE_WAY_BACK_PACKAGE
        return strings.MIGRATE_WAY_BACK

    @property
    def go_back_title(self) -> str:
        """The label of the "go back" row, or "" when there is no way back."""
        if self.way_back_to is None:
            return ""
        if self.way_back_to.name:
            return strings.MIGRATE_GO_BACK.format(name=self.way_back_to.name)
        return strings.MIGRATE_GO_BACK_UNNAMED

    @property
    def remove_title(self) -> str:
        """The label of the "remove the previous system" row."""
        if self.way_back_to is None:
            return ""
        if self.way_back_to.name:
            return strings.MIGRATE_REMOVE_PREVIOUS.format(name=self.way_back_to.name)
        return strings.MIGRATE_REMOVE_PREVIOUS_UNNAMED

    @property
    def failure_text(self) -> tuple[str, str]:
        """(title, body) of the failed page in plain words."""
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
        return title, strings.MIGRATE_FAILED_FALLBACK

    @property
    def can_retry(self) -> bool:
        return self.step is MigrateStep.FAILED and self.failure is not Failure.INCOMPLETE

    @property
    def can_continue(self) -> bool:
        return (self.step is MigrateStep.REVIEW and self.scan is not None and self.scan.compatible is True
                and self.plan is not None and self.plan.ok)

    @property
    def busy(self) -> bool:
        """The host is being changed; nothing may interrupt it."""
        return self.step is MigrateStep.RUNNING or self.going_back or self.removing

    # -- transitions -------------------------------------------------
    def probe_started(self) -> None:
        self._require(MigrateStep.PROBING, MigrateStep.UNAVAILABLE)
        self.step = MigrateStep.PROBING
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
        self.nvidia_gpus = nvidia_gpus
        if permission_denied or (booted is None and not package_host):
            self.unavailable = Unavailable.PERMISSION if permission_denied else Unavailable.NOT_BOOTC
            self.step = MigrateStep.UNAVAILABLE
        else:
            self.host_kind = HostKind.PACKAGE if booted is None else HostKind.BOOTC
            self.booted = booted or ""
            self.offers = offers
            self.way_back_to = way_back if booted is not None else None
            self.step = MigrateStep.CHOOSE
        self._changed()
        self._resolve_link()

    def set_link(self, image: str, switch: str = "keep") -> None:
        """A migrate link arrived: remember it; resolve once the offers
        are known (now, when the choose step is already showing)."""
        self.linked_image = image
        self.linked_switch = switch
        self.linked_offer = None
        self.linked_ref = ""
        if self.step is MigrateStep.CHOOSE:
            self._resolve_link()

    def _resolve_link(self) -> None:
        """Match the stored link against the offers on the choose step.
        Unknown image: clear the link and say so; the user picks by hand."""
        if not self.linked_image or self.step is not MigrateStep.CHOOSE:
            return
        resolved = resolve_linked_image(self.visible_offers, self.linked_image)
        if resolved is None:
            self.linked_image = ""
            self.linked_switch = "keep"
            self.notify(strings.LINK_UNKNOWN_TARGET)
            return
        offer, ref = resolved
        self.linked_offer = offer
        self.linked_ref = ref
        self._changed()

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

    def select(self, offer: Offer) -> None:
        self._require(MigrateStep.CHOOSE)
        if self.linked_offer is None or offer.id != self.linked_offer.id:
            self.clear_link()
        self.selected = offer
        self.scan = None
        self.plan = None
        self.step = MigrateStep.CHECKING
        self._changed()

    def scanned(self, result: ScanResult) -> None:
        self._require(MigrateStep.CHECKING)
        self.scan = result
        self._checked()

    def planned(self, result: PlanResult) -> None:
        self._require(MigrateStep.CHECKING)
        self.plan = result
        self._checked()

    def _checked(self) -> None:
        if self.scan is not None and self.plan is not None:
            self.step = MigrateStep.REVIEW
        self._changed()

    def proceed(self) -> None:
        """Continue from the review to the typed confirmation."""
        if not self.can_continue:
            raise InvalidTransition("the selected system is not ready to migrate to")
        self.step = MigrateStep.CONFIRM
        self._changed()

    def confirmation_matches(self, text: str) -> bool:
        if self.selected is None:
            return False
        typed = text.strip().casefold()
        accepted = {CONFIRM_WORD, self.selected.name, self.selected.title, self.selected.image_ref,
                    self.effective_image_ref(self.selected)}
        return typed in {word.casefold() for word in accepted}

    def start(self, confirmation: str) -> None:
        self._require(MigrateStep.CONFIRM)
        if not self.confirmation_matches(confirmation):
            raise InvalidTransition("confirmation does not match")
        self.log = []
        self.run_stage = 0
        self.error = ""
        self.failure = None
        self.step = MigrateStep.RUNNING
        self._changed()

    def output(self, line: str) -> None:
        self._require(MigrateStep.RUNNING)
        self.log.append(line)
        for listener in list(self._line_listeners):
            listener(line)
        stage = run_stage(line)
        if stage is not None and stage > self.run_stage:
            self.run_stage = stage
            self._changed()

    def finished(self, ok: bool, error: str = "", failure: Failure | None = None) -> None:
        """failure: the kind when the caller knows it; else it is read from
        error, the last line the tool printed."""
        self._require(MigrateStep.RUNNING)
        if ok:
            self.step = MigrateStep.DONE
        else:
            self.error = error
            self.failure = failure or classify_failure(error)
            self.step = MigrateStep.FAILED
        self._changed()

    def go_back_started(self) -> None:
        """`bootc-rebase undo --reboot` runs; the computer restarts when it
        succeeds."""
        self._require(MigrateStep.CHOOSE)
        if self.way_back_to is None or self.removing:
            raise InvalidTransition("there is no previous system to go back to")
        self.going_back = True
        self._changed()

    def go_back_failed(self, message: str) -> None:
        self.going_back = False
        self.notify(message)

    def remove_started(self) -> None:
        """`bootc-rebase commit --apply --yes` runs: the previous system is
        deleted for good."""
        self._require(MigrateStep.CHOOSE)
        if self.way_back_to is None or self.going_back:
            raise InvalidTransition("there is no previous system to remove")
        self.removing = True
        self._changed()

    def remove_finished(self, ok: bool, message: str) -> None:
        self.removing = False
        if ok:
            self.way_back_to = None
        self.notify(message)

    def back(self) -> None:
        """One page back: review/checking → list, confirm → review,
        failed → list."""
        self._require(MigrateStep.CHECKING, MigrateStep.REVIEW, MigrateStep.CONFIRM, MigrateStep.FAILED)
        if self.step is MigrateStep.CONFIRM:
            self.step = MigrateStep.REVIEW
        else:
            self.step = MigrateStep.CHOOSE
        self._changed()
