"""Where links and command-line arguments go. Each waits for the
organization's policy, and a mode that it turned off stays closed. No GTK."""

from __future__ import annotations

from . import launch
from .flow import Flow, Step
from .migrate import MigrateFlow
from .modes import Mode, Modes
from .rules import Rules


class Router:
    def __init__(self, rules: Rules, flow: Flow, controller, modes: Modes, migrate_flow: MigrateFlow,
                 migrate_controller) -> None:
        self.rules = rules
        self.flow = flow
        self.controller = controller
        self.modes = modes
        self.migrate_flow = migrate_flow
        self.migrate_controller = migrate_controller

    def open_uri(self, uri: str) -> None:
        """A tunaos-media-writer:// link: build goes to the writer (a
        target, a Bootables listing or another system), migrate to "Move this computer".
        Anything else is refused, visibly."""
        try:
            action = launch.action_from_uri(uri)
        except launch.LinkError as exc:
            self._reject(exc)
            return
        if action == launch.MIGRATE_ACTION:
            self.open_migrate(uri, launch.migrate_from_uri)
        else:
            self.open_target(uri, launch.link_from_uri)

    def open_migrate(self, value: str, parse=launch.migrate_image) -> None:
        """A migrate link or --migrate value: remember the image, open
        "Move this computer", and let the probe resolve it to an offer."""
        try:
            link = parse(value)
            if isinstance(link, str):
                link = launch.MigrateLink(link)
        except launch.LinkError as exc:
            self._reject(exc)
            return
        self.rules.when_loaded(lambda: self._migrate(link))

    def open_target(self, value: str, parse=launch.target_id) -> None:
        """A build link or --target value."""
        try:
            link = parse(value)
            if isinstance(link, str):  # --target ID
                link = launch.Link(target=link)
        except launch.LinkError as exc:
            self._reject(exc)
            return
        self.rules.when_loaded(lambda: self._write(link))

    def _reject(self, exc: launch.LinkError) -> None:
        self.controller.details.append(str(exc))
        self.flow.link_rejected()

    def _migrate(self, link: launch.MigrateLink) -> None:
        if self.migrate_flow.busy or self.migrate_flow.planning_removal or self.flow.step is Step.PROGRESS:
            self.flow.link_busy()
            return
        if self.rules.migrate_off:
            self.flow.turned_off()
            return
        self.migrate_controller.open_link(link.image, link.switch)
        self.modes.set(Mode.MIGRATE)

    def _write(self, link: launch.Link) -> None:
        if self.migrate_flow.busy or self.migrate_flow.planning_removal:
            self.flow.link_busy()
            return
        if not self.modes.set(Mode.WRITE):
            return
        if link.bootables:
            self.controller.open_listing_link(link.bootables)
        elif link.system:
            self.controller.open_system(link.system)
        else:
            self.flow.open_target(link.target, link.cell, link.digest)
