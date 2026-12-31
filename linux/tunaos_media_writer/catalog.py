"""The helper's `catalog` event as a model, plus the default-selection rules.

GUIs show standard/generic targets for the host architecture by default. A
target that no test has installed shows like any other, with a label.
"""

from __future__ import annotations

import platform as _platform
import re
from datetime import date
from dataclasses import dataclass
from typing import Any

DEFAULT_EDITION = "standard"
DEFAULT_HARDWARE = "generic"

_OCI_REF_RE = re.compile(
    r"^[a-z0-9.-]+(?::[0-9]{1,5})?/[a-z0-9]+(?:[._-][a-z0-9]+)*"
    r"(?:/[a-z0-9]+(?:[._-][a-z0-9]+)*)*"
    r"(?::[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}|@sha256:[0-9a-f]{64})$"
)
_DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")

_MACHINE_PLATFORMS = {
    "x86_64": "linux/amd64",
    "amd64": "linux/amd64",
    "aarch64": "linux/arm64",
    "arm64": "linux/arm64",
}


def host_platform(machine: str | None = None) -> str:
    machine = (machine or _platform.machine()).lower()
    return _MACHINE_PLATFORMS.get(machine, f"linux/{machine}")


@dataclass(frozen=True)
class Desktop:
    id: str
    label: str
    description: str = ""


@dataclass(frozen=True)
class Base:
    id: str
    label: str


@dataclass(frozen=True)
class InstallerPin:
    """A pinned prepared installer image for a target: the exact image CI
    qualified, by digest (the helper's catalog event carries the same six
    fields). The app fetches it with `medium` instead of building an ISO
    for the target."""

    ref: str
    manifest_digest: str
    sha256: str
    size_bytes: int
    receipt_digest: str
    cosign_identity: str


@dataclass(frozen=True)
class Target:
    id: str
    base: str
    desktop: str
    platform: str
    edition: str = DEFAULT_EDITION
    hardware: str = DEFAULT_HARDWARE
    image: str = ""
    compressed_size: int = 0
    # None when the catalog carries no pin for this target: the target is
    # built, not fetched.
    installer: InstallerPin | None = None
    # No test has passed on this target; the helper's sentence says why. A
    # target from a catalog that says nothing about tests is not `untested`.
    untested: bool = False
    note: str = ""
    # What sets it apart from the standard image for a 64-bit PC ("NVIDIA").
    variant: str = ""


def variant_label(target: Target, platform: str) -> str:
    """The target's variant, unless it is the standard image for this computer
    (the helper names every platform other than a 64-bit PC)."""
    plain = target.platform == platform and target.edition == DEFAULT_EDITION and target.hardware == DEFAULT_HARDWARE
    return "" if plain else target.variant


def _s(obj: dict[str, Any], key: str) -> str:
    value = obj.get(key)
    return value if isinstance(value, str) else ""


def _installer_pin(obj: Any) -> InstallerPin | None:
    """Validate a catalog `installer` pin the way the browser's
    installerForEntry does. A missing or malformed pin is None: no
    installer medium for this cell, never a guessed reference."""
    if not isinstance(obj, dict):
        return None
    ref = _s(obj, "ref")
    manifest_digest = _s(obj, "manifestDigest")
    sha256 = _s(obj, "sha256")
    receipt_digest = _s(obj, "receiptDigest")
    cosign_identity = _s(obj, "cosignIdentity").strip()
    size = obj.get("sizeBytes")
    if (
        not _OCI_REF_RE.match(ref)
        or not _DIGEST_RE.match(manifest_digest)
        or not _DIGEST_RE.match(sha256)
        or not _DIGEST_RE.match(receipt_digest)
        or not cosign_identity
        or isinstance(size, bool)
        or not isinstance(size, int)
        or size <= 0
    ):
        return None
    return InstallerPin(
        ref=ref,
        manifest_digest=manifest_digest,
        sha256=sha256,
        size_bytes=size,
        receipt_digest=receipt_digest,
        cosign_identity=cosign_identity,
    )


class Catalog:
    def __init__(self, desktops, bases, targets, default_target: str = "", snapshot_digest: str = "",
                 withheld: dict[str, str] | None = None, tested_on: date | None = None,
                 default_forced: bool = False, unoffered: frozenset[tuple[str, str]] = frozenset()):
        self.desktops: tuple[Desktop, ...] = tuple(desktops)
        self.bases: tuple[Base, ...] = tuple(bases)
        self.targets: tuple[Target, ...] = tuple(targets)
        self.default_target = default_target
        # The organization chose default_target: it wins over a tested one.
        self.default_forced = default_forced
        self.snapshot_digest = snapshot_digest
        # Targets that failed their test, with the helper's sentence. Never offered.
        self.withheld = withheld or {}
        # (image, platform) that no target installs and that the helper builds
        # neither as a Bootables listing nor as a typed image.
        self.unoffered = unoffered
        # When the test results were last read; None when there are none.
        self.tested_on = tested_on

    @classmethod
    def from_event(cls, data: dict[str, Any]) -> "Catalog":
        def items(key):
            raw = data.get(key)
            return [x for x in raw if isinstance(x, dict) and _s(x, "id")] if isinstance(raw, list) else []

        desktops = [Desktop(_s(d, "id"), _s(d, "label") or _s(d, "id"), _s(d, "description")) for d in items("desktops")]
        bases = [Base(_s(b, "id"), _s(b, "label") or _s(b, "id")) for b in items("bases")]
        targets = []
        for t in items("targets"):
            size = t.get("compressedSize")
            targets.append(
                Target(
                    id=_s(t, "id"),
                    base=_s(t, "base"),
                    desktop=_s(t, "desktop"),
                    platform=_s(t, "platform"),
                    edition=_s(t, "edition") or DEFAULT_EDITION,
                    hardware=_s(t, "hardware") or DEFAULT_HARDWARE,
                    image=_s(t, "image"),
                    compressed_size=size if isinstance(size, int) and not isinstance(size, bool) else 0,
                    installer=_installer_pin(t.get("installer")),
                    untested=_s(t, "tested") == "untested",
                    note=_s(t, "testNote"),
                    variant=_s(t, "variant"),
                )
            )
        tested_on = None
        if any(_s(t, "tested") for t in items("targets")):
            try:
                tested_on = date.fromisoformat(_s(data, "generatedAt")[:10])
            except ValueError:
                pass
        return cls(desktops, bases, targets, _s(data, "defaultTarget"), _s(data, "snapshotDigest"),
                   {w["id"]: _s(w, "note") for w in items("withheld")}, tested_on,
                   unoffered=frozenset((_s(u, "image"), _s(u, "platform"))
                                       for u in data.get("unoffered") or [] if isinstance(u, dict)))

    def _default_targets(self, platform: str) -> list[Target]:
        return [
            t
            for t in self.targets
            if t.platform == platform and t.edition == DEFAULT_EDITION and t.hardware == DEFAULT_HARDWARE
        ]

    def desktops_for(self, platform: str) -> list[Desktop]:
        """Desktops with at least one default target, in catalog order."""
        offered = {t.desktop for t in self._default_targets(platform)}
        return [d for d in self.desktops if d.id in offered]

    def bases_for(self, desktop_id: str, platform: str) -> list[Base]:
        offered = {t.base for t in self._default_targets(platform) if t.desktop == desktop_id}
        return [b for b in self.bases if b.id in offered]

    def target_for(self, base_id: str, desktop_id: str, platform: str) -> Target | None:
        for t in self._default_targets(platform):
            if t.base == base_id and t.desktop == desktop_id:
                return t
        return None

    def _default(self) -> Target | None:
        return next((t for t in self.targets if t.id == self.default_target), None)

    def default_base_for(self, desktop_id: str, platform: str, keep: str | None = None) -> str | None:
        """The base to select for this desktop: `keep` (the base selected
        before the desktop changed) when it offers this desktop, else the
        catalog default's base, else the first base. A tested one before an
        untested one, `keep` excepted."""
        bases = self.bases_for(desktop_id, platform)
        if not bases:
            return None
        if any(b.id == keep for b in bases):
            return keep
        default = self._default()
        if (self.default_forced and default is not None and default.desktop == desktop_id
                and any(b.id == default.base for b in bases)):
            return default.base
        tested = [b for b in bases if not self.target_for(b.id, desktop_id, platform).untested] or bases
        if default is not None and any(b.id == default.base for b in tested):
            return default.base
        return tested[0].id

    def default_desktop(self, platform: str) -> str | None:
        desktops = self.desktops_for(platform)
        if not desktops:
            return None
        default = self._default()
        if self.default_forced and default is not None and any(d.id == default.desktop for d in desktops):
            return default.desktop
        tested = [d for d in desktops
                  if any(not t.untested for t in self._default_targets(platform) if t.desktop == d.id)] or desktops
        if default is not None and any(d.id == default.desktop for d in tested):
            return default.desktop
        return tested[0].id

    def desktop(self, desktop_id: str) -> Desktop | None:
        return next((d for d in self.desktops if d.id == desktop_id), None)

    def base(self, base_id: str) -> Base | None:
        return next((b for b in self.bases if b.id == base_id), None)

    def target_for_image(self, image: str, platform: str) -> Target | None:
        """The target of this platform that installs `image`."""
        return next((t for t in self.targets if t.platform == platform and t.image == image), None)

    def target(self, target_id: str) -> Target | None:
        """Any offered target, not only the host-platform defaults step 1 shows."""
        return next((t for t in self.targets if t.id == target_id), None)
