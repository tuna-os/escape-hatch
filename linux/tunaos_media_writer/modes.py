"""The two things the app does, and the start page that picks one."""

from __future__ import annotations

import enum
from typing import Callable

from .policy import Policy
from .rules import Rules


class Mode(enum.Enum):
    START = "start"
    WRITE = "write"  # Write a USB installer (flow.py)
    MIGRATE = "migrate"  # Move this computer to a new system (migrate.py)


class Modes:
    def __init__(self, rules: Rules | None = None, refused: Callable[[], None] = lambda: None) -> None:
        """refused: the organization turned off the mode that was asked for."""
        self.mode = Mode.START
        self._rules = rules or Rules(Policy())
        self._refused = refused
        self._listeners: list[Callable[[Mode], None]] = []

    def connect(self, listener: Callable[[Mode], None]) -> None:
        self._listeners.append(listener)

    def allows(self, mode: Mode) -> bool:
        if mode is Mode.WRITE:
            return not self._rules.write_off
        return mode is not Mode.MIGRATE or not self._rules.migrate_off

    def set(self, mode: Mode) -> bool:
        """False: the mode stays closed."""
        if not self.allows(mode):
            if self._rules.loaded:
                self._refused()
            return False
        if mode is not self.mode:
            self.mode = mode
            for listener in list(self._listeners):
                listener(mode)
        return True
