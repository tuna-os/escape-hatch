"""The four-step flow (choose → destination → progress → done/error) as a
pure state machine. The window renders whatever state this holds; the
controller feeds it helper events. No GTK here, so it is unit-testable.
"""

from __future__ import annotations

import enum
import json
import math
import os
import re
import time
from dataclasses import dataclass, replace
from typing import Callable

from . import launch, protocol, strings
from .catalog import DEFAULT_EDITION, DEFAULT_HARDWARE, Catalog, Target, host_platform, variant_label
from .custom_image import valid_image
from .policy import Policy
from .protocol import Drive
from .rules import Rules, catalog_reference, full_reference

# A manifest digest pins the exact image bytes a cell link means.
_DIGEST = re.compile(r"sha256:[0-9a-fA-F]{64}")
_OWN_REGISTRIES = ("https://relay.tunaos.org", "https://ghcr.io")


class Step(enum.Enum):
    LOADING = "loading"
    CHOOSE = "choose"
    DESTINATION = "destination"
    PROGRESS = "progress"
    DONE = "done"
    ERROR = "error"


class Stage(enum.Enum):
    PREPARING = "preparing"
    DOWNLOADING = "downloading"
    BUILDING = "building"
    WAITING_PERMISSION = "waiting-permission"
    WRITING = "writing"
    VERIFYING = "verifying"
    CANCELLING = "cancelling"


class Part(enum.Enum):
    """The stages the progress page lists, in order."""

    DOWNLOAD = "download"
    BUILD = "build"
    WRITE = "write"
    CHECK = "check"


_STAGE_PARTS = {
    Stage.PREPARING: Part.DOWNLOAD,
    Stage.DOWNLOADING: Part.DOWNLOAD,
    Stage.BUILDING: Part.BUILD,
    Stage.WAITING_PERMISSION: Part.WRITE,
    Stage.WRITING: Part.WRITE,
    Stage.VERIFYING: Part.CHECK,
}

# The build phases in the order the helper emits them (helper/PROTOCOL.md).
BUILD_PHASE_ORDER = ("unpack", "overlay", "erofs", "esp", "iso")
# A download rate needs a few seconds of data before it means anything.
_ETA_MIN_SECONDS = 3.0


class Notice(enum.Enum):
    CANCELLED = "cancelled"
    LINK_INVALID = "link-invalid"
    LINK_UNKNOWN_TARGET = "link-unknown-target"
    LINK_WITHHELD = "link-withheld"  # Flow.link_message says why the target is not offered
    LINK_BUSY = "link-busy"
    LINK_CHECKING = "link-checking"  # a Bootables link: the helper checks the listing
    LINK_REFUSED = "link-refused"  # the helper refused a Bootables link: Flow.link_message says why
    # The same three for an image that the user typed: no link is involved.
    IMAGE_BUSY = "image-busy"
    IMAGE_CHECKING = "image-checking"
    IMAGE_REFUSED = "image-refused"  # Flow.link_message says why
    TURNED_OFF = "turned-off"  # the organization turned off this mode
    NOT_ALLOWED = "not-allowed"  # the organization does not allow this image


class InvalidTransition(RuntimeError):
    pass


PC, ARM = "linux/amd64", "linux/arm64"


def computer_label(platform: str) -> str:
    """The kind of computer that a stick is for, where the pages must say it:
    always for ARM, and for Intel or AMD when this computer is an ARM one."""
    if platform == ARM or (platform == PC and host_platform() != PC):
        return strings.PLATFORM_LABELS[platform]
    return ""


@dataclass(frozen=True)
class Source:
    """What to fetch or build: a catalog target, a build-request.json file,
    (with cell set) a prepared installer image, (with bootables set) a
    Bootables listing that does not come from TunaOS, (with image set) an
    image that the user typed, or (with system set) a system that is not a
    bootc image, with its project's own installer."""

    label: str
    save_name: str
    target_id: str = ""
    request_path: str = ""
    cell: str = ""
    digest: str = ""
    bootables: str = ""
    signed_by: str = ""  # the repository that signed a Bootables or typed image
    image: str = ""
    signer: str = ""  # who must have signed `image`: OWNER/NAME or OWNER/NAME@BRANCH
    platform_digest: str = ""  # what the check of `image` found
    system: protocol.System | None = None
    platform: str = ""  # --platform for a Bootables listing; "" is the helper's default
    ref: str = ""  # the image that gets installed; "" for a system that is not a bootc image
    # A request file says where to take the image, or which bytes, in a way
    # that this app cannot tie to `ref`. A limit on images refuses it.
    pinned: bool = False
    installer: bool = False  # the helper puts one on a Bootables or typed image
    untested: str = ""  # why this target counts as not tested; "" when it does not
    page: str = ""  # the Bootables listing that this catalog target was picked as

    @property
    def key(self) -> str:
        if self.bootables:
            return f"bootables:{self.bootables}|{self.platform}"
        if self.image:
            return f"image:{self.image}|{self.signer}|{self.platform_digest}"
        if self.system is not None:
            return f"system:{self.system.id}"
        base = self.target_id or f"request:{self.request_path}"
        if self.cell:
            base += f"|cell:{self.cell}"
        return base

    @property
    def ready_made(self) -> bool:
        """The installer is downloaded as it is; nothing is built."""
        return bool(self.cell) or self.system is not None

    @property
    def may_lack_installer(self) -> bool:
        """An image that is not in the catalog has an installer only when
        the helper says it adds one (`installer`, helper/PROTOCOL.md)."""
        return bool(self.bootables or self.image) and not self.installer

    @property
    def medium_text(self) -> strings.MediumText:
        return strings.TRY_TEXT if self.may_lack_installer else strings.INSTALLER_TEXT

    @property
    def from_tunaos(self) -> bool:
        return not (self.bootables or self.image or self.system is not None)

    @property
    def os_name(self) -> str:
        """The picked system in a sentence: "Downloading {os_name}"."""
        return strings.TUNAOS if self.from_tunaos else self.label

    @property
    def cell_text(self) -> str:
        """The prepared image as the pages show it: where it comes from,
        and its digest when the link or the request pins one."""
        return f"{self.cell} ({self.digest})" if self.digest else self.cell

    def build_args(self) -> list[str]:
        if self.bootables:
            # The helper reads the listing from the signed catalog and
            # checks the image again; the app passes no image or signer.
            platform = ["--platform", self.platform] if self.platform else []
            return ["--bootables", self.bootables, *platform]
        if self.image:
            return ["--image", self.image, "--signed-by", self.signer]
        if self.cell:
            return ["--cell", self.cell]
        if self.target_id:
            return ["--target", self.target_id]
        return ["--request", self.request_path]

    @classmethod
    def from_target(cls, catalog: Catalog, target: Target) -> "Source":
        desktop = catalog.desktop(target.desktop)
        base = catalog.base(target.base)
        label = strings.SOURCE_LABEL.format(
            desktop=desktop.label if desktop else target.desktop,
            base=base.label if base else target.base,
        )
        variant = variant_label(target, host_platform())
        if not variant and target.platform != host_platform():
            variant = computer_label(target.platform)  # the helper leaves a 64-bit PC unnamed
        if variant:
            label = strings.SOURCE_VARIANT.format(source=label, variant=variant)
        untested = target.note or strings.NOT_TESTED if target.untested else ""
        # A target with a pinned installer image stages the prepared image
        # instead of building one: the cell and its manifest digest ride
        # the source exactly like a deep link's, so the controller's cell
        # path (medium + digest check) applies unchanged.
        if target.installer is not None:
            return cls(
                label=label,
                save_name=f"tunaos-{target.base}-{target.desktop}.iso",
                target_id=target.id,
                cell=target.installer.ref,
                digest=target.installer.manifest_digest,
                ref=target.image,
                untested=untested,
            )
        return cls(label=label, save_name=f"tunaos-{target.base}-{target.desktop}.iso", target_id=target.id,
                   ref=target.image, untested=untested)

    @classmethod
    def from_bootables(cls, listing: protocol.Bootables, signature: protocol.Signature,
                       platform: str = "") -> "Source":
        """A Bootables listing after `check-image --bootables` passed."""
        name = listing.listing.rsplit("/", 1)[-1]
        label = listing.display_name or listing.listing
        computer = computer_label(platform)
        if computer:
            label = strings.SOURCE_VARIANT.format(source=label, variant=computer)
        arm = "-arm64" if platform == ARM else ""
        return cls(label=label, save_name=f"{name}{arm}.iso",
                   bootables=listing.listing, signed_by=signature.signed_by, ref=listing.image,
                   installer=listing.installer, platform=platform)

    @classmethod
    def from_image(cls, signature: protocol.Signature, signer: str) -> "Source":
        """A typed image after `check-image --image --signed-by` passed."""
        name = signature.image.rsplit("/", 1)[-1]
        return cls(label=name, save_name=f"{name.partition(':')[0][:100]}.iso", image=signature.image,
                   signer=signer, signed_by=signature.signed_by, platform_digest=signature.platform_digest,
                   ref=signature.image, installer=signature.installer)

    @classmethod
    def from_system(cls, system: protocol.System) -> "Source":
        """A system the helper read from the signed Bootables catalog."""
        return cls(label=system.name, save_name=os.path.basename(system.file) or f"{system.id}.iso", system=system)

    @classmethod
    def from_request(cls, path: str, data: object) -> "Source":
        """A build-request.json exported from iso.tunaos.org (BuildRequest v1).
        Raises ValueError when data does not look like one."""
        if not isinstance(data, dict) or not isinstance(data.get("image"), str) or not data["image"]:
            raise ValueError("not a build request")
        if data.get("schemaVersion") != 1:
            raise ValueError("unsupported build request version")
        # The helper matches JSON keys without case. A file with "Cell" or
        # "Image" would show one system here and install another.
        read = {name.casefold(): name for name in ("image", "cell", "digest", "registry", "resolvedInputs")}
        if any(read.get(key.casefold(), key) != key for key in data):
            raise ValueError("unknown key")
        options = data.get("options") if isinstance(data.get("options"), dict) else {}
        label = options.get("label") if isinstance(options.get("label"), str) else ""
        name = options.get("outputFilename") if isinstance(options.get("outputFilename"), str) else ""
        name = os.path.basename(name)
        if not name:
            name = os.path.splitext(os.path.basename(path))[0] + ".iso"
        cell = data.get("cell") if isinstance(data.get("cell"), str) else ""
        digest = data.get("digest") if isinstance(data.get("digest"), str) else ""
        if digest and not _DIGEST.fullmatch(digest):
            raise ValueError("bad cell digest")
        # As the helper reads it: without a registry host, from ghcr.io.
        ref = data["image"]
        if "." not in ref.split("/", 1)[0]:
            ref = f"ghcr.io/{ref}"
        # With a cell the helper fetches that cell and reads neither of these.
        return cls(label=label or os.path.basename(path), save_name=name, request_path=path,
                   cell=cell, digest=digest, ref=ref, pinned=not cell and _pins_image(data))


def _pins_image(data: dict) -> bool:
    """A build request that names a registry of its own, or a digest. The
    website's own registry names stand for ghcr.io (helper buildreq.Native)."""
    registry = data.get("registry")
    if registry not in (None, "") and str(registry).rstrip("/") not in _OWN_REGISTRIES:
        return True
    inputs = data.get("resolvedInputs")
    if inputs is None:
        return False
    return not isinstance(inputs, dict) or any(
        key.casefold().endswith("digest") and value not in (None, "") for key, value in inputs.items())


def _unique_keys(pairs: list[tuple[str, object]]) -> dict:
    keys = dict(pairs)
    if len(keys) != len(pairs):
        raise ValueError("repeated key")
    return keys


def load_request(path: str) -> Source:
    """The build-request.json at path. Raises OSError or ValueError. A
    repeated key is refused: this app would keep the last value, and the
    helper keeps an earlier string when the last one is null."""
    with open(path, encoding="utf-8") as fh:
        try:
            data = json.load(fh, object_pairs_hook=_unique_keys)
        except RecursionError as exc:
            raise ValueError("nested too deeply") from exc
    return Source.from_request(path, data)


@dataclass(frozen=True)
class DriveDestination:
    drive: Drive
    label: str


@dataclass(frozen=True)
class FileDestination:
    path: str


Destination = DriveDestination | FileDestination


def stage_for_phase(phase: str) -> Stage:
    if phase in protocol.DOWNLOAD_PHASES:
        return Stage.DOWNLOADING
    if phase in protocol.WRITE_PHASES:
        return Stage.WRITING
    if phase in protocol.VERIFY_PHASES:
        return Stage.VERIFYING
    return Stage.BUILDING


def error_text(error: protocol.Error | None, source: Source | None = None,
               downloading: bool = False) -> tuple[str, str]:
    """(title, body) of the error page: plain words, the amounts of a
    storage error, and the next step of an image mismatch."""
    if error is None:
        return strings.ERROR_TITLE_FALLBACK, ""
    title = strings.ERROR_TITLE.get(error.kind, strings.ERROR_TITLE_FALLBACK)
    if error.kind == "engine":
        title = (source.medium_text if source is not None else strings.INSTALLER_TEXT).failed
    if error.kind == "network" and source is not None:
        title = strings.ERROR_DOWNLOAD_NAMED.format(name=source.os_name)
    if error.kind == "verify-mismatch" and downloading:
        title = strings.ERROR_DOWNLOAD_DIFFERS
    if error.kind == "storage" and error.required_bytes > 0:
        amounts = strings.ERROR_STORAGE_AMOUNTS.format(
            required=math.ceil(error.required_bytes / 1e9), available=int(error.available_bytes // 1e9))
        return title, f"{amounts} {strings.ERROR_STORAGE_NEXT}"
    if error.kind == "image-mismatch":
        return title, " ".join(p for p in (error.message, strings.ERROR_IMAGE_MISMATCH_NEXT) if p)
    return title, error.message


class Flow:
    def __init__(self, clock: Callable[[], float] = time.monotonic, rules: Rules | None = None) -> None:
        self.rules = rules or Rules(Policy())
        self.step = Step.LOADING
        self.catalog: Catalog | None = None
        self.source: Source | None = None
        self.destination: Destination | None = None
        # Paths and drive serials that the person picked since the app
        # started: the diagnostic report removes them exactly.
        self.picked: set[str] = set()
        self.stage = Stage.PREPARING
        self.part = Part.DOWNLOAD  # the listed stage that is running (kept while cancelling)
        self.progress: protocol.Progress | None = None
        self.error: protocol.Error | None = None
        self.result: protocol.Done | None = None
        self._notice: Notice | None = None
        self.pending_target: tuple[str, str, str] | None = None  # a link that arrived before the catalog
        self.pending_bootables: Source | None = None  # a checked Bootables link that arrived before the catalog
        self.pending_image: tuple[str, str] | None = None  # open_image_target() before the catalog
        self.link_message = ""  # why the helper refused a Bootables link
        # The systems of Bootables: None until `listings` answered, () when it
        # failed (step 1 then shows the desktop cards).
        self.listings: tuple[protocol.Listing, ...] | None = None
        self.selected_listing = ""  # the system whose page is open
        self.picked_platform = ""  # the kind of computer picked on that page; "" = not picked
        self.checking_listing = False  # that page's Continue waits for the helper
        # A Bootables link that waits for the lists: (listing, what to do when
        # the list does not have it).
        self.pending_listing: tuple[str, Callable[[str], None]] | None = None
        self._listeners: list[Callable[["Flow"], None]] = []
        self._clock = clock
        self._download_mark: tuple[float, int] | None = None  # (time, bytes) of the first download event
        self._progress_at = 0.0

    # -- observation -------------------------------------------------
    def connect(self, listener: Callable[["Flow"], None]) -> None:
        self._listeners.append(listener)

    def _changed(self) -> None:
        for listener in list(self._listeners):
            listener(self)

    def take_notice(self) -> Notice | None:
        notice, self._notice = self._notice, None
        return notice

    @property
    def fraction(self) -> float | None:
        """Progress of the current stage, None = unknown (pulse). A phase at
        100 % with no next event yet is still working (packing, syncing):
        pulse rather than sit at 100 %."""
        if self.progress is None or stage_for_phase(self.progress.phase) != self.stage:
            return None
        fraction = self.progress.fraction
        return None if fraction is None or fraction >= 1.0 else fraction

    @property
    def parts(self) -> list[Part]:
        """The stages this job goes through: a ready-made installer is not
        built, and saving a file neither writes nor checks a stick."""
        parts = [Part.DOWNLOAD]
        if self.source is None or not self.source.ready_made:
            parts.append(Part.BUILD)
        if self.writes_drive:
            parts += [Part.WRITE, Part.CHECK]
        return parts

    @property
    def build_step(self) -> tuple[int, int, str] | None:
        """(number, count, phase) of the running build phase, 1-based."""
        if self.stage is not Stage.BUILDING or self.progress is None:
            return None
        phase = self.progress.phase
        if phase not in BUILD_PHASE_ORDER:
            return None
        return BUILD_PHASE_ORDER.index(phase) + 1, len(BUILD_PHASE_ORDER), phase

    @property
    def seconds_left(self) -> float | None:
        """Rough time left of the download, from its rate so far."""
        progress, mark = self.progress, self._download_mark
        if self.stage is not Stage.DOWNLOADING or progress is None or progress.total <= 0 or mark is None:
            return None
        elapsed, done = self._progress_at - mark[0], progress.current - mark[1]
        if elapsed < _ETA_MIN_SECONDS or done <= 0:
            return None
        return max(0, progress.total - progress.current) * elapsed / done

    @property
    def writes_drive(self) -> bool:
        return isinstance(self.destination, DriveDestination)

    def _set_stage(self, stage: Stage) -> None:
        self.stage = stage
        part = _STAGE_PARTS.get(stage)
        if part is Part.BUILD and self.source is not None and self.source.ready_made:
            part = Part.DOWNLOAD  # fetching a prepared image has no build
        if part is not None:
            self.part = part

    def _require(self, *steps: Step) -> None:
        if self.step not in steps:
            raise InvalidTransition(f"{self.step.value} does not accept this")

    # -- transitions -------------------------------------------------
    def catalog_loaded(self, catalog: Catalog) -> None:
        self._require(Step.LOADING)
        if not self.rules.loaded:
            self.rules.when_loaded(lambda: self.catalog_loaded(catalog))
            return
        self.catalog = catalog
        self.step = Step.CHOOSE
        self._changed()
        if self.pending_target is not None:
            pending, self.pending_target = self.pending_target, None
            self.open_target(*pending)
        elif self.pending_bootables is not None:
            source, self.pending_bootables = self.pending_bootables, None
            self.open_bootables(source)
        elif self.pending_image is not None:
            pending, self.pending_image = self.pending_image, None
            self.open_image_target(*pending)
        self._open_pending_listing()

    # -- the systems of Bootables -------------------------------------
    @property
    def offered_listings(self) -> tuple[protocol.Listing, ...]:
        """The list of step 1. A listing names no image before its check, so
        with a limit on images none can be listed as allowed."""
        return () if self.rules.limited else self.listings or ()

    @property
    def listed(self) -> protocol.Listing | None:
        """The system whose page is open."""
        return next((i for i in self.listings or () if i.listing == self.selected_listing), None)

    def platform_of(self, item: protocol.Listing) -> str:
        """The kind of computer that a stick of this system is for: the one
        picked on its page, else Intel or AMD when the system has it. This
        computer's own processor says nothing about the other one."""
        return self.picked_platform if self.picked_platform in item.platforms else item.platforms[0]

    def select_platform(self, platform: str) -> None:
        """Pick the kind of computer on the open system's page."""
        self._require(Step.CHOOSE)
        if self.listed is not None and platform in self.listed.platforms:
            self.picked_platform = platform
            self._changed()

    def listings_loaded(self, listings: tuple[protocol.Listing, ...]) -> None:
        self.listings = listings
        if self.listed is None:
            self.selected_listing = ""
        self._changed()
        self._open_pending_listing()

    def select_listing(self, listing: str) -> None:
        """Open the page of a system of the list, or ("") close it. Nothing
        is checked, built or written."""
        self._require(Step.CHOOSE)
        self.selected_listing = listing if any(i.listing == listing for i in self.listings or ()) else ""
        # Another version keeps the choice only when it has that build.
        if self.listed is None or self.picked_platform not in self.listed.platforms:
            self.picked_platform = ""
        self.checking_listing = False
        self.pending_listing = None  # the last request wins
        self._changed()

    def open_listing(self, listing: str, unlisted: Callable[[str], None]) -> None:
        """A Bootables link: open the system's page. `unlisted` gets a
        listing that the list does not have."""
        if self.step is Step.PROGRESS:
            self._notify(Notice.LINK_BUSY)
            return
        self.pending_listing = (listing, unlisted)
        self.pending_target = self.pending_bootables = self.pending_image = None  # the last link wins
        self._open_pending_listing()

    def _open_pending_listing(self) -> None:
        if self.pending_listing is None or self.catalog is None or self.listings is None:
            return
        (listing, unlisted), self.pending_listing = self.pending_listing, None
        if self.step is Step.PROGRESS:
            self._notify(Notice.LINK_BUSY)
        elif not any(i.listing == listing for i in self.listings):
            unlisted(listing)
        else:
            self.picked_platform = ""  # a link names no kind of computer
            self.source = self.destination = self.error = self.result = None
            self.step = Step.CHOOSE
            self.select_listing(listing)

    def listing_checking(self) -> None:
        self.checking_listing = True
        self._changed()

    def check_started(self) -> None:
        """A check of a newer request runs: an older link must not take over."""
        self.pending_listing = None

    def check_cancelled(self) -> None:
        if self.checking_listing:
            self.checking_listing = False
            self._changed()

    def _keep_page(self, source: Source | None) -> None:
        """Back from step 2 shows the system's page, only for that system."""
        if source is None or (source.bootables or source.page) != self.selected_listing:
            self.selected_listing = ""
        self.checking_listing = False

    # -- the organization's policy -----------------------------------
    @property
    def offered(self) -> Catalog | None:
        """The catalog as step 1 lists it: only the allowed targets, with
        DefaultImage as the default when it is one of them."""
        catalog = self.catalog
        if catalog is None:
            return None
        targets = [t for t in catalog.targets if not self.rules.limited or self.rules.allows(t.image, t.id)]
        default = next((t.id for t in targets
                        if t.platform == self.rules.platform
                        and t.edition == DEFAULT_EDITION and t.hardware == DEFAULT_HARDWARE
                        and self.rules.preselects(t.image, t.id)), None)
        return Catalog(catalog.desktops, catalog.bases, targets, default or catalog.default_target,
                       catalog.snapshot_digest, catalog.withheld, catalog.tested_on, default is not None,
                       catalog.unoffered)

    def nothing_allowed(self, platform: str) -> bool:
        """Step 1 has no system for this platform because of the limit."""
        return (self.rules.limited and self.catalog is not None
                and self.catalog.default_desktop(platform) is not None
                and self.offered.default_desktop(platform) is None)

    @property
    def can_type_image(self) -> bool:
        """Some image that a person can type is allowed. The helper does not
        build a typed image of the catalog, so those do not count."""
        if not self.rules.limited:
            return True
        refs = self.rules.listed_references
        if self.catalog is not None:
            refs -= {full_reference(t.image) for t in self.catalog.targets}
            refs -= set(map(catalog_reference, self.catalog.withheld))
        return any(map(valid_image, refs))

    def refusal(self, source: Source) -> Notice | None:
        """Why the policy does not let this app install source, or None."""
        if self.rules.write_off:
            return Notice.TURNED_OFF
        if self.rules.limited and not self._allowed(source):
            return Notice.NOT_ALLOWED
        return None

    def _allowed(self, source: Source) -> bool:
        targets = self.catalog.targets if self.catalog is not None else ()

        def pins(target: Target) -> bool:
            pin = target.installer
            return pin is not None and (pin.ref, pin.manifest_digest) == (source.cell, source.digest)

        if source.system is not None:
            return False  # not an image, so no list can name it
        if source.target_id:
            target = self.catalog.target(source.target_id) if self.catalog is not None else None
            return (target is not None and self.rules.allows(target.image, target.id)
                    and (not (source.cell or source.digest) or pins(target)))
        if source.pinned:
            return False
        # A request file can name a prepared image too: only the catalog's
        # own, of the image that the file names.
        if source.cell and not any(pins(t) and full_reference(t.image) == full_reference(source.ref)
                                   and self.rules.allows(t.image, t.id) for t in targets):
            return False
        return self.rules.allows(source.ref)

    def _request_changed(self, source: Source) -> bool:
        """The helper reads a request file again: it must still say what was
        checked. Only a limit makes this matter."""
        if not source.request_path or not self.rules.limited:
            return False
        try:
            return load_request(source.request_path) != source
        except (OSError, ValueError):
            return True

    def turned_off(self) -> None:
        self._notify(Notice.TURNED_OFF)

    def not_allowed(self) -> None:
        self._notify(Notice.NOT_ALLOWED)

    def _refuse(self, source: Source, notice: Notice) -> None:
        """A typed image says why in its dialog."""
        self.checking_listing = False
        if source.image and notice is Notice.NOT_ALLOWED:
            self.image_refused(strings.IMAGE_NOT_ALLOWED)
        else:
            self._notify(notice)

    def open_image_target(self, image: str, platform: str) -> None:
        """"Make a USB installer" for a system that this computer cannot
        move to: select the target that installs `image`, like a target
        link, or show step 1 when no target does. Never starts a job; a
        running one stays as it is."""
        if self.step is Step.PROGRESS:
            return
        if self.rules.write_off:
            self.turned_off()
            return
        if self.catalog is None:
            self.pending_image = (image, platform)  # applied by catalog_loaded
            self.pending_target = self.pending_bootables = self.pending_listing = None  # the last request wins
            return
        target = self._target_of(image, platform)
        if target is not None:
            self.open_target(target.id)
            return
        self.source = None
        self.destination = None
        self.error = None
        self.result = None
        self._keep_page(None)
        self.pending_listing = None
        self.step = Step.CHOOSE
        self._changed()

    def _target_of(self, image: str, platform: str) -> Target | None:
        """The target that installs `image`, an allowed one first."""
        return (self.offered.target_for_image(image, platform)
                or self.catalog.target_for_image(image, platform))

    def _not_offered(self, image: str, platform: str) -> str | None:
        """Why the helper cannot build a listing of this image, which no
        target installs; None when it can."""
        for target_id, note in self.catalog.withheld.items():
            if target_id.endswith(f":{platform}") and catalog_reference(target_id) == image:
                return " ".join(filter(None, (strings.LISTING_NOT_OFFERED, note)))
        return strings.LISTING_NOT_OFFERED if (image, platform) in self.catalog.unoffered else None

    def open_target(self, target_id: str, cell: str = "", digest: str = "", page: str = "") -> None:
        """A link (`--target ID` or tunaos-media-writer://build?target=ID):
        select that catalog target exactly like picking it on step 1 and
        pressing Continue, then wait on step 2 for the user to choose where
        it goes. Never starts a job. A target that is unknown or that failed
        its test: notice, nothing selected. A cell names the prepared image to
        fetch instead of building; a digest pins its manifest."""
        if self.step is Step.PROGRESS:
            self._notify(Notice.LINK_BUSY)
            return
        if self.rules.write_off:
            self.turned_off()
            return
        if self.catalog is None:
            self.pending_target = (target_id, cell, digest)  # applied by catalog_loaded
            self.pending_bootables = self.pending_image = self.pending_listing = None  # the last link wins
            return
        if target_id in self.catalog.withheld:
            self.link_message = " ".join(filter(None, (strings.LINK_WITHHELD, self.catalog.withheld[target_id])))
            self._notify(Notice.LINK_WITHHELD)
            return
        target = self.catalog.target(target_id)
        if target is None:
            self._notify(Notice.LINK_UNKNOWN_TARGET)
            return
        if cell and not launch.cell_in_namespace(cell, target.image):
            self._notify(Notice.LINK_INVALID)
            return
        source = Source.from_target(self.catalog, target)
        if cell:
            source = Source(label=source.label, save_name=source.save_name,
                            target_id=source.target_id, cell=cell, digest=digest, ref=target.image)
        source = replace(source, page=page)
        refused = self.refusal(source)
        if refused is not None:
            self._refuse(source, refused)
            return
        self._open(source)

    def open_bootables(self, source: Source) -> None:
        """A Bootables link whose listing and image signature the helper
        checked (Controller.open_bootables), or a typed image that it
        checked (Controller.open_image): select it like a target link
        and wait on step 2. Never starts a job. A listing of a TunaOS image
        is that catalog target: the helper does not build it any other way."""
        if self.step is Step.PROGRESS:
            self._notify(Notice.IMAGE_BUSY if source.image else Notice.LINK_BUSY)
            return
        if self.catalog is None:
            self.pending_bootables = source  # applied by catalog_loaded
            self.pending_target = self.pending_image = self.pending_listing = None  # the last link wins
            return
        if source.bootables:
            platform = source.platform or PC  # the helper's default
            target = self._target_of(source.ref, platform)
            if target is not None:
                self.open_target(target.id, page=source.bootables)
                return
            why = self._not_offered(source.ref, platform)
            if why is not None:
                self.bootables_refused(why)
                return
        refused = self.refusal(source)
        if refused is not None:
            self._refuse(source, refused)
            return
        self._open(source)

    def bootables_checking(self) -> None:
        """The helper checks a Bootables link; nothing is selected yet."""
        self._notify(Notice.LINK_CHECKING)

    def bootables_refused(self, message: str) -> None:
        """The helper refused a Bootables link: nothing is selected."""
        self.checking_listing = False
        self.link_message = message
        self._notify(Notice.LINK_REFUSED)

    def image_checking(self) -> None:
        """The helper checks a typed image; nothing is selected yet."""
        self._notify(Notice.IMAGE_CHECKING)

    def image_refused(self, message: str) -> None:
        """A typed image is not used: nothing is selected."""
        self.link_message = message
        self._notify(Notice.IMAGE_REFUSED)

    def image_busy(self) -> None:
        """An image was typed while another job runs."""
        self._notify(Notice.IMAGE_BUSY)

    def _open(self, source: Source) -> None:
        self.pending_listing = None  # the last request wins
        self._keep_page(source)
        self.source = source
        self.destination = None
        self.error = None
        self.result = None
        self.step = Step.DESTINATION
        self._changed()

    def link_rejected(self) -> None:
        """A link or --target value that is not one (see launch.py)."""
        self._notify(Notice.LINK_INVALID)

    def link_busy(self) -> None:
        """A link arrived while another job (moving this computer) runs."""
        self._notify(Notice.LINK_BUSY)

    def _notify(self, notice: Notice) -> None:
        self._notice = notice
        self._changed()

    def choose(self, source: Source) -> None:
        self._require(Step.CHOOSE)
        if source.request_path:
            self.remember_request(source.request_path, source.save_name)
        refused = self.refusal(source)
        if refused is not None:
            self._refuse(source, refused)
            return
        self.pending_listing = None
        self._keep_page(source)
        self.source = source
        self.step = Step.DESTINATION
        self._changed()

    def remember_request(self, path: str, save_name: str = "") -> None:
        """A request file that was picked, also one that could not be
        loaded. The image's file name can come from its name."""
        self.picked.update(value for value in (path, os.path.basename(path), save_name) if value)

    def back(self) -> None:
        self._require(Step.DESTINATION)
        self.step = Step.CHOOSE
        self._changed()

    def start(self, destination: Destination) -> bool:
        """False: the policy does not let this job start."""
        self._require(Step.DESTINATION)
        refused = self.refusal(self.source)
        if refused is None and self._request_changed(self.source):
            refused = Notice.NOT_ALLOWED
        if refused is not None:
            self._refuse(self.source, refused)
            return False
        self.destination = destination
        if isinstance(destination, FileDestination):
            self.picked.add(destination.path)
        else:
            self.picked.update(destination.drive.id.split("|", 2)[2:])  # path|size|serial
        self.step = Step.PROGRESS
        self._set_stage(Stage.PREPARING)
        self._download_mark = None
        self.progress = None
        self.error = None
        self.result = None
        self._changed()
        return True

    def on_progress(self, event: protocol.Progress) -> None:
        self._require(Step.PROGRESS)
        if self.stage is Stage.CANCELLING:
            return
        self.progress = event
        self._set_stage(stage_for_phase(event.phase))
        self._progress_at = self._clock()
        if self.stage is Stage.DOWNLOADING and (self._download_mark is None or event.current < self._download_mark[1]):
            self._download_mark = (self._progress_at, event.current)
        self._changed()

    def build_done(self, done: protocol.Done) -> None:
        """The ISO exists. File destination: finished. Drive: ask to write."""
        self._require(Step.PROGRESS)
        if self.stage is Stage.CANCELLING:
            return
        self.progress = None
        if isinstance(self.destination, FileDestination):
            self.result = done
            self.step = Step.DONE
        else:
            self._set_stage(Stage.WAITING_PERMISSION)
        self._changed()

    def write_started(self) -> None:
        self._require(Step.PROGRESS)
        if self.stage is Stage.CANCELLING:
            return
        self._set_stage(Stage.WRITING)
        self.progress = None
        self._changed()

    def write_done(self, done: protocol.Done) -> None:
        self._require(Step.PROGRESS)
        self.result = done
        self.step = Step.DONE
        self._changed()

    def cancel(self) -> None:
        self._require(Step.PROGRESS)
        self.stage = Stage.CANCELLING
        self._changed()

    def cancelled(self) -> None:
        """The running job stopped after a cancel request (or was refused)."""
        self._require(Step.PROGRESS)
        self.step = Step.DESTINATION
        self.destination = None
        self.progress = None
        self._notice = Notice.CANCELLED
        self._changed()

    def fail(self, kind: str, message: str) -> None:
        self.fail_with(protocol.Error(kind=kind, message=message))

    def fail_with(self, error: protocol.Error) -> None:
        """A helper `error` event, kept whole (a storage error names amounts)."""
        if error.kind == "cancelled" and self.step is Step.PROGRESS:
            self.cancelled()
            return
        self.error = error
        self.step = Step.ERROR
        self._changed()

    def retry(self) -> None:
        self._require(Step.ERROR)
        self.error = None
        if self.catalog is None:
            self.step = Step.LOADING
        elif self.source is None:
            self.step = Step.CHOOSE
        else:
            self.step = Step.DESTINATION
        self.destination = None
        self._changed()

    def choose_another(self) -> None:
        """From an error back to step 1, to pick a different system."""
        self._require(Step.ERROR)
        self.error = None
        self.destination = None
        self._keep_page(None)
        self.step = Step.CHOOSE if self.catalog is not None else Step.LOADING
        self._changed()

    def start_over(self) -> None:
        self._require(Step.DONE)
        self._keep_page(None)
        self.source = None
        self.destination = None
        self.result = None
        self.step = Step.CHOOSE
        self._changed()
