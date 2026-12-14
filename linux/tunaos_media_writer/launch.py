"""Links from iso.tunaos.org that open the app on a catalog target, and
links from the Bootables site that open it on a Bootables listing.

Two equivalent forms for a target (see helper/PROTOCOL.md, "Opening the app
on a target"):

    tunaos-media-writer --target yellowfin:gnome:linux/amd64
    tunaos-media-writer 'tunaos-media-writer://build?target=yellowfin%3Agnome%3Alinux%2Famd64'

and one for a listing:

    tunaos-media-writer 'tunaos-media-writer://build?bootables=ublue-os%2Fbazzite'

This module only checks the form. Whether the catalog offers the target is
the flow's decision (Flow.open_target); whether Bootables offers the
listing, and who signed its image, is the helper's (Controller.open_bootables).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import parse_qs, urlsplit

SCHEME = "tunaos-media-writer"
ACTION = "build"

# base:desktop:os/arch[/variant], as the catalog's target ids are spelled.
_TARGET_ID = re.compile(r"[a-z0-9][a-z0-9._-]*:[a-z0-9][a-z0-9._-]*:[a-z0-9]+(?:/[a-z0-9._-]+)+")

# A manifest digest pins the exact image bytes the link means.
_DIGEST = re.compile(r"sha256:[0-9a-fA-F]{64}")

# A cell in a link is a registry reference and nothing else: host/path:tag or
# host/path@sha256:... (the form the website checks with OCI_REF_RE in
# write-medium.js). A folder on this computer, an option of the engine and a
# path with ".." do not have this form.
_CELL_REF = re.compile(
    r"[a-z0-9.-]+(?::[0-9]{1,5})?"
    r"(?:/[a-z0-9]+(?:[._-][a-z0-9]+)*)+"
    r"(?::[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}|@sha256:[0-9a-f]{64})"
)

# A Bootables listing, OWNER/ID (helper --bootables): a GitHub owner name,
# then the `id` pattern of the Bootables image schema.
_LISTING = re.compile(r"(?P<owner>[A-Za-z0-9][A-Za-z0-9-]{0,38})/[a-z0-9][a-z0-9-]{1,62}")


class LinkError(ValueError):
    """The argument is not a link or target id this app understands."""


@dataclass(frozen=True)
class Link:
    """What a link opens: a catalog target (with an optional cell and
    digest), or a Bootables listing. Exactly one of target and bootables is
    set."""

    target: str = ""
    cell: str = ""
    digest: str = ""
    bootables: str = ""


def target_id(value: str) -> str:
    """The `--target` value, checked for the shape of a catalog target id."""
    if not _TARGET_ID.fullmatch(value):
        raise LinkError(f"{value!r} is not a catalog target id (base:desktop:os/arch)")
    return value


def bootables_listing(value: str) -> str:
    """A Bootables listing, checked for the form OWNER/ID."""
    match = _LISTING.fullmatch(value)
    if not match or "--" in match.group("owner"):
        raise LinkError(f"{value!r} is not a Bootables listing (owner/name)")
    return value


def _build_link(uri: str):
    parts = urlsplit(uri)
    if parts.scheme.lower() != SCHEME:
        raise LinkError(f"{uri!r} is not a {SCHEME}:// link")
    if parts.netloc.lower() != ACTION or parts.path not in ("", "/"):
        raise LinkError(f"{uri!r}: unknown action (expected {SCHEME}://{ACTION}?target=ID)")
    return parts


def link_from_uri(uri: str) -> Link:
    """A `tunaos-media-writer://build` link with exactly one `target` (and
    an optional cell and digest) or exactly one `bootables`, never both."""
    parts = _build_link(uri)
    present = parse_qs(parts.query, keep_blank_values=True)
    if "bootables" not in present:
        return Link(target_from_uri(uri), *cell_and_digest(uri))
    listings = present["bootables"]
    if len(listings) != 1:
        raise LinkError(f"{uri!r}: needs exactly one bootables=OWNER/ID")
    others = {"target", "cell", "digest"} & present.keys()
    if others:
        raise LinkError(f"{uri!r}: bootables= does not go with {', '.join(sorted(others))}=")
    return Link(bootables=bootables_listing(listings[0]))


def target_from_uri(uri: str) -> str:
    """The target id of a `tunaos-media-writer://build?target=ID` link."""
    parts = _build_link(uri)
    values = parse_qs(parts.query).get("target", [])
    if len(values) != 1:
        raise LinkError(f"{uri!r}: needs exactly one target=ID")
    return target_id(values[0])


def cell_and_digest(uri: str) -> tuple[str, str]:
    """The optional `cell` and `digest` of a build link ("" when absent).

    A cell names the prepared installer image to fetch instead of building.
    A digest pins its manifest; the fetch fails if it differs.
    """
    query = parse_qs(urlsplit(uri).query)
    cells = query.get("cell", [])
    digests = query.get("digest", [])
    if len(cells) > 1 or len(digests) > 1:
        raise LinkError(f"{uri!r}: at most one cell= and one digest=")
    cell = cells[0] if cells else ""
    digest = digests[0] if digests else ""
    if cell and (len(cell) > 1024 or not _CELL_REF.fullmatch(cell)):
        raise LinkError(f"{cell!r} is not a cell reference")
    if digest and not _DIGEST.fullmatch(digest):
        raise LinkError(f"{digest!r} is not a manifest digest (sha256:...)")
    if digest and not cell:
        raise LinkError(f"{uri!r}: digest= needs cell=")
    return cell, digest


def cell_in_namespace(cell: str, image: str) -> bool:
    """Is the cell in the registry and organization of the catalog image?

    A link is not a source of trust: any web page can open one. The catalog
    is. So a link can name a prepared image only where the catalog's own
    image of that target comes from (`ghcr.io/tuna-os/`). Without this, a
    page could put its own image behind the name of a catalog system.
    """
    parts = image.split("/")
    if len(parts) < 3 or not all(parts[:2]):
        return False
    return cell.startswith(f"{parts[0]}/{parts[1]}/")
