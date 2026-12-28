"""Commands that run on the host system rather than in the sandbox.

Inside the Flatpak (`/.flatpak-info` exists) they go through
`flatpak-spawn --host` (finish-arg --talk-name=org.freedesktop.Flatpak);
outside it they run directly. Privileged ones are prefixed with `pkexec`,
which asks for the administrator password through the host's polkit agent.
"""

from __future__ import annotations

import configparser
import os
import shutil

FLATPAK_INFO = "/.flatpak-info"
# Readable inside the Flatpak too: the sandbox shows /sys/bus and /sys/devices.
PCI_DEVICES = "/sys/bus/pci/devices"
REBASE_NAME = "bootc-rebase"
REBASE_ENV = "TUNAOS_BOOTC_REBASE"
# pkexec exits 126 when the password dialog was dismissed, and 127 when the
# user may not authenticate (or the program was not found).
PKEXEC_DISMISSED = 126
PKEXEC_NOT_AUTHORIZED = 127


class Host:
    def __init__(self, flatpak_info: str = FLATPAK_INFO, pci_devices: str = PCI_DEVICES) -> None:
        self.pci_devices = pci_devices
        self.in_flatpak = os.path.exists(flatpak_info)
        self.app_path = ""
        if self.in_flatpak:
            info = configparser.ConfigParser(interpolation=None)
            info.read(flatpak_info, encoding="utf-8")
            self.app_path = info.get("Instance", "app-path", fallback="")

    def argv(self, command: list[str], privileged: bool = False) -> list[str]:
        command = (["pkexec"] if privileged else []) + command
        return ["flatpak-spawn", "--host", *command] if self.in_flatpak else command

    def rebase_binary(self) -> str:
        """bootc-rebase as the host sees it: inside the Flatpak the bundled
        /app/libexec/bootc-rebase, at its host path under app-path."""
        if self.in_flatpak:
            return os.path.join(self.app_path or "/app", "libexec", REBASE_NAME)
        return os.environ.get(REBASE_ENV) or shutil.which(REBASE_NAME) or REBASE_NAME
