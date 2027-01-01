"""tunaos-media-helper JSON Lines events (helper/PROTOCOL.md, version 1).

Pure Python: no GTK, so it is unit-testable anywhere. Unknown fields and
unknown event names are ignored, as the protocol requires.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Union

PROTOCOL_VERSION = 1

# Exit codes of the helper.
EXIT_OK = 0
EXIT_FAILURE = 1
EXIT_USAGE = 2
EXIT_CANCELLED = 130

# Progress phases grouped into the four stages the GUI names.
DOWNLOAD_PHASES = frozenset({"download"})
BUILD_PHASES = frozenset({"unpack", "overlay", "erofs", "esp", "iso"})
WRITE_PHASES = frozenset({"write"})
VERIFY_PHASES = frozenset({"verify"})


class ProtocolError(ValueError):
    """A stdout line that is not a protocol event."""


@dataclass(frozen=True)
class Progress:
    phase: str
    current: int
    total: int
    unit: str = ""
    message: str = ""

    @property
    def fraction(self) -> float | None:
        """0..1, or None when the total is unknown (pulse the bar)."""
        if self.total <= 0:
            return None
        return max(0.0, min(1.0, self.current / self.total))


@dataclass(frozen=True)
class Log:
    level: str
    message: str


@dataclass(frozen=True)
class Error:
    """kind "storage" may name the space it needs: required_bytes and
    available_bytes in `path` (0 / "" when the helper did not say)."""

    kind: str
    message: str
    required_bytes: int = 0
    available_bytes: int = 0
    path: str = ""


@dataclass(frozen=True)
class Version:
    helper: str
    engine: str
    protocol: int


@dataclass(frozen=True)
class Drive:
    id: str
    path: str
    name: str
    size_bytes: int
    bus: str = "other"
    removable: bool = False
    mounted: tuple[str, ...] = ()
    system_disk: bool = False


@dataclass(frozen=True)
class Drives:
    drives: tuple[Drive, ...]


@dataclass(frozen=True)
class CatalogEvent:
    data: dict[str, Any] = field(compare=False)


@dataclass(frozen=True)
class Done:
    """`build` sets path/sha256; `medium` sets path/sha256/manifest; `system` sets path/sha256/verified; `write` sets device/verified."""

    bytes: int = 0
    path: str = ""
    sha256: str = ""
    manifest: str = ""
    device: str = ""
    verified: bool = False


@dataclass(frozen=True)
class Bootables:
    """A Bootables listing that the helper read from the signed catalog."""

    listing: str
    display_name: str
    image: str
    digest: str
    installer: bool = False  # the helper puts an installer on the stick


@dataclass(frozen=True)
class System:
    """A system of the signed Bootables catalog that is not a bootc image:
    the project's own installer goes on the stick. `place` is where that
    comes from; `bytes` is about its size (0 = unknown)."""

    id: str
    name: str
    summary: str = ""
    base: str = ""
    experimental: bool = False
    note: str = ""
    place: str = ""
    file: str = ""
    bytes: int = 0


@dataclass(frozen=True)
class Systems:
    systems: tuple[System, ...]


@dataclass(frozen=True)
class Listing:
    """A system of the signed Bootables catalog, as `listings` reports it
    (helper/PROTOCOL.md item 8). Its name, words, logo and colour are the
    project's own."""

    listing: str  # OWNER/ID
    name: str
    variant: str = ""  # "" for the standard version
    display_name: str = ""
    summary: str = ""
    variant_note: str = ""  # who this version is for
    desktop: str = ""  # "none" for a server or base image
    desktop_name: str = ""
    base: str = ""
    family: str = ""
    family_name: str = ""
    family_summary: str = ""
    experimental: bool = False
    recommended: bool = False  # suggested as a first desktop
    logo: str = ""
    logo_dark: str = ""
    color: str = ""  # #rrggbb, or ""
    architectures: tuple[str, ...] = ()  # "amd64", "arm64"; none = an old helper: amd64

    @property
    def platforms(self) -> tuple[str, ...]:
        found = [a for a in ("amd64", "arm64") if a in self.architectures]
        return tuple(f"linux/{a}" for a in found or ["amd64"])


@dataclass(frozen=True)
class Listings:
    listings: tuple[Listing, ...]


@dataclass(frozen=True)
class Signature:
    """Who signed a custom image (`check-image`, `build --image`)."""

    image: str
    signed_by: str
    method: str = "keyless"
    key_path: str = ""
    platform_digest: str = ""
    installer: bool = False  # the helper puts an installer on the stick


@dataclass(frozen=True)
class Listed:
    """The display fields of the Bootables listing of one Move entry."""

    display_name: str = ""
    logo: str = ""
    logo_dark: str = ""
    color: str = ""
    preview: bool = False


@dataclass(frozen=True)
class Moves:
    """`moves`: the listings by Move entry id. An entry without a listing is
    left out."""

    listed: dict[str, Listed]


Event = Union[Progress, Log, Error, Version, Drives, CatalogEvent, Done, Bootables, System, Systems, Signature, Moves, Listings]


def _int(obj: dict[str, Any], key: str) -> int:
    value = obj.get(key, 0)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0
    return int(value)


def _str(obj: dict[str, Any], key: str, default: str = "") -> str:
    value = obj.get(key, default)
    return value if isinstance(value, str) else default


def _drive(obj: Any) -> Drive | None:
    if not isinstance(obj, dict):
        return None
    drive_id, path = _str(obj, "id"), _str(obj, "path")
    if not drive_id or not path:
        return None
    mounted = obj.get("mounted") or []
    return Drive(
        id=drive_id,
        path=path,
        name=_str(obj, "name"),
        size_bytes=_int(obj, "sizeBytes"),
        bus=_str(obj, "bus", "other") or "other",
        removable=obj.get("removable") is True,
        mounted=tuple(m for m in mounted if isinstance(m, str)) if isinstance(mounted, list) else (),
        # Anything but an explicit false (including a missing field) is a system disk.
        system_disk=obj.get("systemDisk") is not False,
    )


def _system(obj: Any) -> System | None:
    if not isinstance(obj, dict) or not _str(obj, "id"):
        return None
    return System(id=_str(obj, "id"), name=_str(obj, "name") or _str(obj, "id"), summary=_str(obj, "summary"),
                  base=_str(obj, "base"), experimental=obj.get("experimental") is True, note=_str(obj, "note"),
                  place=_str(obj, "from"), file=_str(obj, "file"), bytes=_int(obj, "bytes"))


def _listing(obj: Any) -> Listing | None:
    if not isinstance(obj, dict) or not _str(obj, "listing"):
        return None
    name = _str(obj, "name") or _str(obj, "listing")
    builds = obj.get("architectures")
    return Listing(
        listing=_str(obj, "listing"), name=name, variant=_str(obj, "variant"),
        display_name=_str(obj, "displayName") or name, summary=_str(obj, "summary"),
        variant_note=_str(obj, "variantNote"), desktop=_str(obj, "desktop"),
        desktop_name=_str(obj, "desktopName"), base=_str(obj, "base"), family=_str(obj, "family"),
        family_name=_str(obj, "familyName"), family_summary=_str(obj, "familySummary"),
        experimental=obj.get("experimental") is True, recommended=obj.get("recommended") is True,
        logo=_str(obj, "logo"), logo_dark=_str(obj, "logoDark"), color=_str(obj, "color"),
        architectures=tuple(a for a in builds if isinstance(a, str)) if isinstance(builds, list) else ())


def _moves(items: Any) -> Moves | None:
    if not isinstance(items, list):
        return None
    listed = {}
    for item in items:
        fields = item.get("listed") if isinstance(item, dict) else None
        if isinstance(fields, dict) and _str(item, "id"):
            listed[_str(item, "id")] = Listed(
                display_name=_str(fields, "displayName"), logo=_str(fields, "logo"),
                logo_dark=_str(fields, "logoDark"), color=_str(fields, "color"), preview=fields.get("preview") is True)
    return Moves(listed)


def parse_event(line: str | bytes) -> Event | None:
    """Parse one JSONL line. None for blank lines and unknown events.

    Raises ProtocolError for lines that are not a JSON object with an
    "event" string (callers log those to the details view and go on).
    """
    if isinstance(line, bytes):
        line = line.decode("utf-8", errors="replace")
    line = line.strip()
    if not line:
        return None
    try:
        obj = json.loads(line)
    except json.JSONDecodeError as exc:
        raise ProtocolError(f"not JSON: {exc}") from exc
    if not isinstance(obj, dict) or not isinstance(obj.get("event"), str):
        raise ProtocolError("not an event object")

    name = obj["event"]
    if name == "progress":
        return Progress(
            phase=_str(obj, "phase"),
            current=_int(obj, "current"),
            total=_int(obj, "total"),
            unit=_str(obj, "unit"),
            message=_str(obj, "message"),
        )
    if name == "log":
        return Log(level=_str(obj, "level", "info"), message=_str(obj, "message"))
    if name == "error":
        return Error(kind=_str(obj, "kind", "engine"), message=_str(obj, "message"),
                     required_bytes=_int(obj, "requiredBytes"), available_bytes=_int(obj, "availableBytes"),
                     path=_str(obj, "path"))
    if name == "version":
        return Version(helper=_str(obj, "helper"), engine=_str(obj, "engine"), protocol=_int(obj, "protocol"))
    if name == "drives":
        raw = obj.get("drives")
        drives = [_drive(d) for d in raw] if isinstance(raw, list) else []
        return Drives(drives=tuple(d for d in drives if d is not None))
    if name == "catalog":
        return CatalogEvent(data=obj)
    if name == "bootables":
        return Bootables(listing=_str(obj, "listing"), display_name=_str(obj, "displayName"),
                         image=_str(obj, "image"), digest=_str(obj, "digest"),
                         installer=obj.get("installer") is True)
    if name == "system":
        return _system(obj)
    if name == "systems":
        raw = obj.get("systems")
        systems = [_system(s) for s in raw] if isinstance(raw, list) else []
        return Systems(systems=tuple(s for s in systems if s is not None))
    if name == "listings":
        raw = obj.get("listings")
        listings = [_listing(item) for item in raw] if isinstance(raw, list) else []
        return Listings(listings=tuple(item for item in listings if item is not None))
    if name == "moves":
        return _moves(obj.get("moves"))
    if name == "signature":
        return Signature(image=_str(obj, "image"), signed_by=_str(obj, "signedBy"), method=_str(obj, "method", "keyless"),
                         key_path=_str(obj, "keyPath"), platform_digest=_str(obj, "platformDigest"),
                         installer=obj.get("installer") is True)
    if name == "done":
        return Done(
            bytes=_int(obj, "bytes"),
            path=_str(obj, "path"),
            sha256=_str(obj, "sha256"),
            manifest=_str(obj, "manifest"),
            device=_str(obj, "device"),
            verified=obj.get("verified") is True,
        )
    return None
