"""The two things the app does, and the start page that picks one."""

from __future__ import annotations

import enum
from typing import Callable


class Mode(enum.Enum):
    START = "start"
    WRITE = "write"  # Write a USB installer (flow.py)
    MIGRATE = "migrate"  # Move this computer to a new system (migrate.py)


class Modes:
    def __init__(self) -> None:
        self.mode = Mode.START
        self._listeners: list[Callable[[Mode], None]] = []

    def connect(self, listener: Callable[[Mode], None]) -> None:
        self._listeners.append(listener)

    def set(self, mode: Mode) -> None:
        if mode is self.mode:
            return
        self.mode = mode
        for listener in list(self._listeners):
            listener(mode)
