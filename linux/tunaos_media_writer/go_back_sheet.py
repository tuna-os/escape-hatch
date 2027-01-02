"""The go-back sheet: plain text that the user saves before a move, to print
or to keep on another device. No GTK. The recovery steps come from
linux/README.md, "Rollback / recovery" in bootc-migrate/README.md and, for
composefs to ostree, bootc-migrate/docs/testing.md and the closing messages of
ostree_install.rs."""

from __future__ import annotations

from datetime import date

from gi.repository import GLib

from . import strings
from .migrate import Route

# Inside the Flatpak, /etc/os-release is the runtime's; this one is the host's.
HOST_OS_RELEASE = "/run/host/os-release"


def current_system(fallback: str) -> str:
    """The name of the system that runs on this computer."""
    try:
        with open(HOST_OS_RELEASE, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                key, _sep, value = line.strip().partition("=")
                if key == "PRETTY_NAME" and value:
                    return value.strip("\"'")
    except OSError:
        pass  # not in a Flatpak
    return GLib.get_os_info("PRETTY_NAME") or fallback


def sheet_text(route: Route, current: str, target: str, day: date) -> str:
    starts, fails = {
        Route.PACKAGE: (strings.SHEET_STARTS_PACKAGE, strings.SHEET_FAILS_PACKAGE),
        Route.COMPOSEFS: (strings.SHEET_STARTS_COMPOSEFS, strings.SHEET_FAILS_COMPOSEFS),
        Route.OSTREE: (strings.SHEET_STARTS_OSTREE, strings.SHEET_FAILS_OSTREE),
        Route.BOOTC: (strings.SHEET_STARTS_BOOTC, strings.SHEET_FAILS_OTHER),
        Route.OTHER: (strings.SHEET_STARTS_OTHER, strings.SHEET_FAILS_OTHER),
    }[route]

    def numbered(steps: tuple[str, ...]) -> str:
        filled = (step.format(ask=strings.SHEET_ASK, menu=strings.MENU_STEP) for step in steps)
        return "\n".join(f"{n}. {step}" for n, step in enumerate(filled, 1))

    never = strings.SHEET_NEVER
    if route is Route.OSTREE:
        never = (*never, strings.SHEET_NEVER_OSTREE)
    if route in (Route.BOOTC, Route.OTHER):
        never = (*never, strings.SHEET_NEVER_OTHER)
    sections = (
        numbered(starts),
        numbered(fails),
        {Route.PACKAGE: strings.SHEET_CHANGES_PACKAGE,
         Route.BOOTC: strings.SHEET_CHANGES_BOOTC}.get(route, strings.SHEET_CHANGES),
        "\n".join(f"- {line}" for line in never),
        strings.SHEET_COPY,
        f"{strings.SHEET_HELP}\n{strings.SUPPORT_URL}",
    )
    parts = [
        strings.SHEET_TITLE,
        strings.SHEET_FACTS.format(date=day.isoformat(), current=current, target=target),
        strings.SHEET_UNPROVEN,
        *(f"{heading}\n\n{body}" for heading, body in zip(strings.SHEET_HEADINGS, sections)),
    ]
    return "\n\n".join(parts) + "\n"
