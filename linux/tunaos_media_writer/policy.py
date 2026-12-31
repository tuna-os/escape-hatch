"""The settings an organization sets for this computer.

One JSON file, `POLICY_PATH`, with the key names and meanings of the macOS and
Windows apps: DisableMigrate, DisableWriteMedia, AllowedImages, DefaultImage.

The file counts only when an administrator alone can change it: it, every
folder above it and every symlink on the way are owned by root, and nobody
else can write to the file or folders. The checks and the read run on the host
(`Host.argv`), because inside the Flatpak root's files do not show root as
their owner.

A file that does not pass the checks is ignored. Both modes are off
(`unreadable`) when a file that does pass cannot be read as a JSON object, and
when the host cannot say what is there (a folder the user cannot search, a
symlink loop, a command that fails or answers short): a broken policy must not
widen what an organization allows.
"""

from __future__ import annotations

import json
import os
import stat
import subprocess
from collections.abc import Callable
from dataclasses import dataclass

from .host import Host

POLICY_PATH = "/etc/tunaos-media-writer/policy.json"
# Prints "<owner uid> <raw mode in hex>" of the path itself, or "missing" when
# there is no such file. Any other failure exits 1: `[ -e ]` would call a path
# in a folder the user cannot search missing too. A command that works may still
# warn on stderr (a stale LD_PRELOAD), so stderr is read only after a failure, by
# asking again. GNU stat ends the message for a missing file with the error's
# name; some uutils versions add its number.
_STAT = (
    'LC_ALL=C stat -c "%u %f" -- "$1" 2>/dev/null && exit; '
    'case $(LC_ALL=C stat -c "%u %f" -- "$1" 2>&1) in '
    '*": No such file or directory"|*": No such file or directory (os error 2)") '
    'echo missing;; *) exit 1;; esac'
)
_MAX_LINKS = 40
_TIMEOUT = 20

Runner = Callable[[list[str]], "tuple[int, bytes]"]


@dataclass(frozen=True)
class Policy:
    disable_migrate: bool = False
    disable_write_media: bool = False
    # Catalog ids, their Bootables listings and exact image refs; None sets no limit.
    allowed_images: frozenset[str] | None = None
    default_image: str = ""
    unreadable: bool = False

    def allows(self, image_id: str, ref: str, listing: str = "") -> bool:
        if self.allowed_images is None:
            return True
        return any(value and value in self.allowed_images for value in (image_id, ref, listing))

    def preselects(self, image_id: str, ref: str, listing: str = "") -> bool:
        """DefaultImage names this catalog id or listing, and the policy
        allows it."""
        named = bool(self.default_image) and self.default_image in (image_id, listing)
        return named and self.allows(image_id, ref, listing)


_UNREADABLE = Policy(disable_migrate=True, disable_write_media=True, unreadable=True)


def parse(data: bytes) -> Policy:
    """A value of the wrong type has no effect. A non-empty AllowedImages
    list limits the images even when none of its entries is usable."""
    try:
        values = json.loads(data.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        return _UNREADABLE
    if not isinstance(values, dict):
        return _UNREADABLE
    allowed = values.get("AllowedImages")
    default = values.get("DefaultImage")
    return Policy(
        disable_migrate=values.get("DisableMigrate") is True,
        disable_write_media=values.get("DisableWriteMedia") is True,
        allowed_images=frozenset(v.strip() for v in allowed if isinstance(v, str) and v.strip())
        if isinstance(allowed, list) and allowed else None,
        default_image=default.strip() if isinstance(default, str) else "",
    )


def _run(argv: list[str]) -> tuple[int, bytes]:
    try:
        done = subprocess.run(argv, capture_output=True, timeout=_TIMEOUT)
    except (OSError, subprocess.TimeoutExpired):
        return 1, b""
    return done.returncode, done.stdout


def load(host: Host | None = None, path: str = POLICY_PATH, run: Runner = _run) -> Policy:
    """Blocks while the host commands run."""
    host = host or Host()

    def output(command: list[str]) -> bytes:
        code, out = run(host.argv(command))
        if code != 0:
            raise OSError(f"{command[0]} failed on the host")
        return out

    try:
        trusted = _trusted_file(path, output)
        return Policy() if trusted is None else parse(output(["cat", "--", trusted]))
    except (OSError, ValueError):
        return _UNREADABLE


def _trusted_file(path: str, output: Callable[[list[str]], bytes]) -> str | None:
    """The file `path` leads to, or None when it is missing or someone other
    than root could have changed what it holds. Raises OSError or ValueError
    when the host cannot say."""
    pending = ["/", *path.split("/")]
    current = "/"
    links = 0
    while pending:
        name = pending.pop(0)
        if name in ("", "."):
            continue
        if name == "..":
            current = os.path.dirname(current)
            continue
        entry = os.path.join(current, name)
        answer = output(["sh", "-c", _STAT, "sh", entry]).split()
        if answer == [b"missing"]:
            return None
        uid_text, mode_text = answer
        uid, mode = int(uid_text), int(mode_text, 16)
        if uid != 0:
            return None
        if stat.S_ISLNK(mode):
            links += 1
            if links > _MAX_LINKS:
                raise OSError(f"too many symlinks at {entry}")
            out = output(["readlink", "--", entry]).decode("utf-8")
            target = out.removesuffix("\n")
            if not target or target == out:
                raise ValueError(f"short answer from readlink for {entry}")
            if target.startswith("/"):
                current = "/"
            pending = target.split("/") + pending
            continue
        if mode & 0o022:
            return None
        current = entry
    return current
