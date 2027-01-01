"""Can this computer run the "Try first" VM (docs/adr/0004)? Read only. No GTK.

The VM runs inside the Flatpak, so this looks at the /dev/kvm that the app
itself sees (finish-arg --device=kvm)."""

from __future__ import annotations

import enum
import errno
import fcntl
import os
from dataclasses import dataclass
from typing import Callable

from . import strings

DEVICE = "/dev/kvm"
# linux/kvm.h: _IO(KVMIO, 0x00). The answer has been 12 since Linux 2.6.22.
KVM_GET_API_VERSION = 0xAE00
API_VERSION = 12
# What the person can do instead: two switch modes, or a USB installer.
FALLBACK_CHOICES = ("keep", "replace", "usb")


class Problem(enum.Enum):
    MISSING = "missing"  # no node, or no driver behind it: virtualization is off or absent
    DENIED = "denied"  # this user may not open it
    BROKEN = "broken"  # it opens, but does not answer as KVM


@dataclass(frozen=True)
class Preflight:
    problem: Problem | None = None

    @property
    def usable(self) -> bool:
        return self.problem is None

    @property
    def reason(self) -> str:
        """One plain sentence or two; empty when the VM can run."""
        return "" if self.problem is None else strings.TRY_VM_PROBLEMS[self.problem.value]

    @property
    def choices(self) -> tuple[str, ...]:
        return () if self.usable else FALLBACK_CHOICES


def preflight(device: str = DEVICE, ioctl: Callable[[int, int], int] = fcntl.ioctl) -> Preflight:
    try:
        fd = os.open(device, os.O_RDWR | os.O_CLOEXEC)
    except FileNotFoundError:
        return Preflight(Problem.MISSING)
    except PermissionError:
        return Preflight(Problem.DENIED)
    except OSError as error:
        # systemd's static /dev/kvm node exists even when no KVM driver does.
        absent = error.errno in (errno.ENODEV, errno.ENXIO)
        return Preflight(Problem.MISSING if absent else Problem.BROKEN)
    try:
        version = ioctl(fd, KVM_GET_API_VERSION)
    except OSError:
        return Preflight(Problem.BROKEN)
    finally:
        os.close(fd)
    return Preflight() if version == API_VERSION else Preflight(Problem.BROKEN)
