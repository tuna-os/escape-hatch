"""Links from iso.tunaos.org that open the app on a catalog target,
links from the Bootables site that open it on a Bootables listing or on
another image-based system, and
links that open it on "Move this computer".

Two equivalent forms for a target (see helper/PROTOCOL.md, "Opening the app
on a target"):

    tunaos-media-writer --target yellowfin:gnome:linux/amd64
    tunaos-media-writer 'tunaos-media-writer://build?target=yellowfin%3Agnome%3Alinux%2Famd64'

one for a listing:

    tunaos-media-writer 'tunaos-media-writer://build?bootables=ublue-os%2Fbazzite'

one for a system of the Bootables catalog that is not a bootc image:

    tunaos-media-writer 'tunaos-media-writer://build?system=vanilla-os'

and the migrate form (helper/PROTOCOL.md, "Migrating this computer from
a link"):

    tunaos-media-writer --migrate ohio
    tunaos-media-writer 'tunaos-media-writer://migrate?image=ohio'

This module only checks the form. Whether the catalog offers the target is
the flow's decision (Flow.open_target); whether Bootables offers the
listing, and who signed its image, is the helper's (Controller.open_bootables),
and so is whether it offers the system (Controller.open_system);
whether the migrate catalog offers the image is MigrateFlow's
(MigrateFlow.set_link).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import SplitResult, parse_qs, urlsplit

SCHEME = "tunaos-media-writer"
ACTION = "build"
MIGRATE_ACTION = "migrate"

# base:desktop:os/arch[/variant], as the catalog's target ids are spelled.
_TARGET_ID = re.compile(r"[a-z0-9][a-z0-9._-]*:[a-z0-9][a-z0-9._-]*:[a-z0-9]+(?:/[a-z0-9._-]+)+")

# A migrate-catalog entry id, as catalog/catalog.json spells it.
_ENTRY_ID = re.compile(r"[a-z0-9][a-z0-9._-]*")

# The switch modes (docs/migrators.md): keep the old system, replace it
# wholesale, or try first.
SWITCH_MODES = ("keep", "replace", "try")

# A manifest digest pins the exact image bytes a build link's cell means.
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

# A system that is not a bootc image: the `id` of the Bootables system schema.
_SYSTEM_ID = re.compile(r"[a-z0-9][a-z0-9-]{1,62}")


class LinkError(ValueError):
    """The argument is not a link or target id this app understands."""


@dataclass(frozen=True)
class Link:
    """What a link opens: a catalog target (with an optional cell and
    digest), a Bootables listing, or a system that is not a bootc image.
    Exactly one of target, bootables and system is set."""

    target: str = ""
    cell: str = ""
    digest: str = ""
    bootables: str = ""
    system: str = ""


@dataclass(frozen=True)
class MigrateLink:
    """A parsed migrate link: the image to move to and the switch mode to
    pre-select. It carries no digest: the move installs the catalog's own
    reference, so the new system follows that tag for its updates."""

    image: str
    switch: str = "keep"


def is_target_id(value: str) -> bool:
    return _TARGET_ID.fullmatch(value) is not None


def target_id(value: str) -> str:
    """The `--target` value, checked for the shape of a catalog target id."""
    if not is_target_id(value):
        raise LinkError(f"{value!r} is not a catalog target id (base:desktop:os/arch)")
    return value


def bootables_listing(value: str) -> str:
    """A Bootables listing, checked for the form OWNER/ID."""
    match = _LISTING.fullmatch(value)
    if not match or "--" in match.group("owner"):
        raise LinkError(f"{value!r} is not a Bootables listing (owner/name)")
    return value


def system_id(value: str) -> str:
    """The id of a system that is not a bootc image."""
    if not _SYSTEM_ID.fullmatch(value):
        raise LinkError(f"{value!r} is not the id of a system")
    return value


def migrate_image(value: str) -> str:
    """The `--migrate` value: a migrate-catalog entry id, its Bootables
    listing (OWNER/ID) or an OCI ref with a tag. A ref with @sha256: is refused: the catalog, not the link,
    decides which build is installed."""
    if len(value) > 1024:
        raise LinkError(f"{value!r} is too long for a migrate image")
    if "@" in value:
        raise LinkError(f"{value!r}: a migrate link names a system, never a digest")
    if _ENTRY_ID.fullmatch(value) or _CELL_REF.fullmatch(value):
        return value
    try:
        return bootables_listing(value)
    except LinkError:
        raise LinkError(f"{value!r} is not a migrate-catalog entry id, a listing or an image reference") from None


def _split(uri: str) -> SplitResult:
    """urlsplit, with its ValueError (a malformed `[` in the action) as a
    LinkError, so the app refuses the link visibly."""
    try:
        return urlsplit(uri)
    except ValueError as exc:
        raise LinkError(f"{uri!r} is not a valid link: {exc}") from exc


def _build_link(uri: str):
    parts = _split(uri)
    if parts.scheme.lower() != SCHEME:
        raise LinkError(f"{uri!r} is not a {SCHEME}:// link")
    if parts.netloc.lower() != ACTION or parts.path not in ("", "/"):
        raise LinkError(f"{uri!r}: unknown action (expected {SCHEME}://{ACTION}?target=ID)")
    return parts


def link_from_uri(uri: str) -> Link:
    """A `tunaos-media-writer://build` link with exactly one `target` (and
    an optional cell and digest), exactly one `bootables` or exactly one
    `system`, never two of them."""
    parts = _build_link(uri)
    present = parse_qs(parts.query, keep_blank_values=True)
    for name, check in (("bootables", bootables_listing), ("system", system_id)):
        if name not in present:
            continue
        if len(present[name]) != 1:
            raise LinkError(f"{uri!r}: needs exactly one {name}=")
        others = {"target", "cell", "digest", "bootables", "system"} & present.keys() - {name}
        if others:
            raise LinkError(f"{uri!r}: {name}= does not go with {', '.join(sorted(others))}=")
        return Link(**{name: check(present[name][0])})
    return Link(target_from_uri(uri), *cell_and_digest(uri))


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
    query = parse_qs(_split(uri).query)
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


def action_from_uri(uri: str) -> str:
    """`build` or `migrate`, from the action of a tunaos-media-writer:// link."""
    parts = _split(uri)
    if parts.scheme.lower() != SCHEME:
        raise LinkError(f"{uri!r} is not a {SCHEME}:// link")
    action = parts.netloc.lower()
    if action not in (ACTION, MIGRATE_ACTION) or parts.path not in ("", "/"):
        raise LinkError(f"{uri!r}: unknown action (expected {SCHEME}://{ACTION} or {SCHEME}://{MIGRATE_ACTION})")
    return action


def migrate_from_uri(uri: str) -> MigrateLink:
    """The image of a `tunaos-media-writer://migrate?image=ID` link, with
    its optional switch mode. A `digest` is refused."""
    parts = _split(uri)
    if parts.scheme.lower() != SCHEME:
        raise LinkError(f"{uri!r} is not a {SCHEME}:// link")
    if parts.netloc.lower() != MIGRATE_ACTION or parts.path not in ("", "/"):
        raise LinkError(f"{uri!r}: unknown action (expected {SCHEME}://{MIGRATE_ACTION}?image=ID)")
    query = parse_qs(parts.query)
    images = query.get("image", [])
    switches = query.get("switch", [])
    if len(images) != 1:
        raise LinkError(f"{uri!r}: needs exactly one image=ID")
    if "digest" in parse_qs(parts.query, keep_blank_values=True):
        raise LinkError(f"{uri!r}: a migrate link names a system, never a digest")
    if len(switches) > 1:
        raise LinkError(f"{uri!r}: at most one switch=")
    image = migrate_image(images[0])
    switch = switches[0] if switches else "keep"
    if switch not in SWITCH_MODES:
        raise LinkError(f"{switch!r} is not a switch mode (keep, replace, try)")
    return MigrateLink(image, switch)