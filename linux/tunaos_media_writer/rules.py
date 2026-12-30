"""What the organization's policy (policy.py) means for this app. The flows,
the modes and the router ask here; the window only shows their answers.

Until load() ran, nothing is allowed: what arrives before that waits in
when_loaded().
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable

from .policy import Policy

CATALOG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "catalog.json")


def _catalog_ids(path: str) -> dict[str, set[str]]:
    """The catalog entry ids of each image reference on Linux."""
    ids: dict[str, set[str]] = {}
    try:
        with open(path, encoding="utf-8") as fh:
            for entry in json.load(fh)["entries"]:
                ref = entry["platforms"].get("linux", {}).get("imageRef")
                if ref:
                    ids.setdefault(ref, set()).add(entry["id"])
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass  # no ids match then, which only narrows what a list allows
    return ids


class Rules:
    def __init__(self, policy: Policy | None = None, catalog_path: str = CATALOG_PATH) -> None:
        self.policy = policy  # None: not loaded yet
        self._ids = _catalog_ids(catalog_path)
        self._waiting: list[Callable[[], None]] = []

    @property
    def loaded(self) -> bool:
        return self.policy is not None

    def load(self, policy: Policy) -> None:
        self.policy = policy
        waiting, self._waiting = self._waiting, []
        for action in waiting:
            action()

    def when_loaded(self, action: Callable[[], None]) -> None:
        """Run action now, or in the order of arrival once the policy is here."""
        if self.loaded:
            action()
        else:
            self._waiting.append(action)

    @property
    def write_off(self) -> bool:
        return self.policy is None or self.policy.disable_write_media

    @property
    def migrate_off(self) -> bool:
        return self.policy is None or self.policy.disable_migrate

    @property
    def app_off(self) -> bool:
        """The organization turned off both modes."""
        return self.loaded and self.write_off and self.migrate_off

    @property
    def limited(self) -> bool:
        return self.policy is not None and self.policy.allowed_images is not None

    def _names(self, ref: str, image_id: str) -> set[str]:
        return {image_id, ref, *self._ids.get(ref, ())} - {""}

    def allows(self, ref: str, image_id: str = "") -> bool:
        """image_id: a catalog entry id or a Linux target id of this image."""
        return self.policy is not None and any(self.policy.allows(name, ref) for name in self._names(ref, image_id))

    def preselects(self, ref: str, image_id: str = "") -> bool:
        """DefaultImage names this image, and the policy allows it."""
        return (self.policy is not None and self.policy.default_image in self._names(ref, image_id)
                and self.allows(ref, image_id))

    @property
    def listed_references(self) -> set[str]:
        """The image references that AllowedImages names, directly or by a
        catalog id."""
        if not self.limited:
            return set()
        allowed = self.policy.allowed_images
        return set(allowed) | {ref for ref, ids in self._ids.items() if ids & allowed}
