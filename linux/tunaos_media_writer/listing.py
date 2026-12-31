"""The list of Bootables systems: grouped by project and by system, ordered,
searched and filtered as the macOS app does it
(macos/.../MediaWriterCore/Listing.swift). No GTK."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, replace

from .protocol import Listing

SystemGroup = tuple[Listing, ...]  # one system with its versions, the standard one first


@dataclass(frozen=True)
class Family:
    """A project and its systems, as bootables.org groups them."""

    id: str
    name: str
    summary: str
    systems: tuple[SystemGroup, ...]


def _rank(item: Listing) -> tuple[int, int, str]:
    """Suggested first, previews last; the standard version, then the one
    Bootables says to start with, before the rest."""
    return (0 if item.recommended else 2 if item.experimental else 1,
            0 if not item.variant else 1 if item.variant_note.startswith("Start here") else 2, item.variant)


def families(listings: Iterable[Listing], desktop: str = "", search: str = "") -> list[Family]:
    """The desktops to show, project by project. `desktop` is an id or "",
    `search` words that must all occur. Servers and base images are not
    desktops and stay out, as on the site's front page."""
    words = search.casefold().split()
    found: dict[str, tuple[Listing, dict[str, list[Listing]]]] = {}
    for item in listings:
        if item.desktop == "none" or (desktop and item.desktop != desktop):
            continue
        text = f"{item.display_name} {item.family_name} {item.desktop_name} {item.base} {item.summary}".casefold()
        if not all(word in text for word in words):
            continue
        _first, systems = found.setdefault(item.family, (item, {}))
        systems.setdefault(item.name, []).append(item)
    result = []
    for family, (first, systems) in found.items():
        groups = [tuple(sorted(versions, key=_rank)) for versions in systems.values()]
        groups.sort(key=lambda group: (_rank(group[0])[0], group[0].name.casefold()))
        result.append(Family(family, first.family_name, first.family_summary, tuple(groups)))
    return result


def split_new_here(found: list[Family], filtered: bool) -> tuple[list[SystemGroup], list[Family]]:
    """(the suggested systems, the projects without them). The suggested ones
    come first, and only there; none are set apart while the person filters."""
    start = [] if filtered else [g for family in found for g in family.systems if g[0].recommended]
    if not start:
        return [], found
    rest = (replace(f, systems=tuple(g for g in f.systems if g not in start)) for f in found)
    return start, [family for family in rest if family.systems]


def versions(listing: str, listings: Iterable[Listing]) -> list[Listing]:
    """Every version of the system that this listing belongs to."""
    listings = list(listings)
    one = next((i for i in listings if i.listing == listing), None)
    if one is None:
        return []
    return sorted((i for i in listings if (i.family, i.name) == (one.family, one.name)), key=_rank)


def desktops(listings: Iterable[Listing]) -> list[tuple[str, str]]:
    """(id, name) of the desktops to filter by, by name."""
    names: dict[str, str] = {}
    for item in listings:
        if item.desktop not in ("", "none"):
            names.setdefault(item.desktop, item.desktop_name)
    return sorted(names.items(), key=lambda pair: pair[1].casefold())


def facts(item: Listing) -> str:
    return " · ".join(filter(None, (item.desktop_name, item.base)))


def page(item: Listing) -> str:
    """Its page on bootables.org."""
    return f"https://bootables.org/image.html?id={item.listing.rsplit('/', 1)[-1]}"
