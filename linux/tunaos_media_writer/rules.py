"""What the organization's policy (policy.py) means for this app. The flows,
the modes and the router ask here; the window only shows their answers.

Until load() ran, nothing is allowed: what arrives before that waits in
when_loaded().
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable

from . import launch
from .catalog import host_platform
from .policy import Policy

CATALOG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "catalog.json")


def _catalog_refs(path: str) -> dict[str, str]:
    """The Linux image reference of each catalog entry id."""
    refs: dict[str, str] = {}
    try:
        with open(path, encoding="utf-8") as fh:
            for entry in json.load(fh)["entries"]:
                ref = entry["platforms"].get("linux", {}).get("imageRef")
                if ref:
                    refs[entry["id"]] = ref
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass  # no ids match then, which only narrows what a list allows
    return refs


def full_reference(ref: str) -> str:
    """An image reference with its registry and tag, as the helper reads it:
    ghcr.io and :latest when it names neither."""
    host, slash, _path = ref.partition("/")
    if not slash:
        return ref  # not a reference
    if "." not in host and ":" not in host and host != "localhost":
        ref = f"ghcr.io/{ref}"
    return ref if "@" in ref or ":" in ref.rsplit("/", 1)[-1] else f"{ref}:latest"


def _target_reference(target_id: str, platform: str) -> str:
    """The image of a Linux target id of this platform, "" for any other
    string. An id is variant:flavor:platform, and the variants of a rolling
    release share the repository of their variant (test_policy_screens.py
    holds this to the helper's catalog)."""
    try:
        variant, flavor, of = launch.target_id(target_id).split(":")
    except launch.LinkError:
        return ""
    if of != platform and not of.startswith(f"{platform}/"):
        return ""
    if (variant, flavor) == ("ohio", "tuna"):
        flavor = "stable"
    for suffix in ("-rawhide", "-sid"):
        if variant.endswith(suffix):
            variant, flavor = variant.removesuffix(suffix), flavor + suffix
    return f"ghcr.io/tuna-os/{variant}:{flavor}"


def catalog_reference(target_id: str) -> str:
    """The image of a Linux target id of any platform."""
    return _target_reference(target_id, target_id.rsplit(":", 1)[-1])


class Rules:
    def __init__(self, policy: Policy | None = None, catalog_path: str = CATALOG_PATH, platform: str = "") -> None:
        self.policy = policy  # None: not loaded yet
        self.platform = platform or host_platform()
        self._refs = _catalog_refs(catalog_path)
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

    def _references(self, entry: str) -> set[str]:
        """The images that one string of the policy names."""
        ref = self._refs.get(entry) or _target_reference(entry, self.platform)
        if not ref and not launch.is_target_id(entry):
            ref = entry
        return {full_reference(ref)} if "/" in ref else set()

    def allows(self, ref: str, image_id: str = "") -> bool:
        """image_id: a catalog entry id or a Linux target id of this image."""
        if self.policy is None:
            return False
        allowed = self.policy.allowed_images
        if allowed is None:
            return True
        return bool(image_id) and image_id in allowed or full_reference(ref) in self.listed_references

    def preselects(self, ref: str, image_id: str = "") -> bool:
        """DefaultImage names this image, and the policy allows it."""
        if self.policy is None or not self.policy.default_image:
            return False
        default = self.policy.default_image
        return ((default == image_id or full_reference(ref) in self._references(default))
                and self.allows(ref, image_id))

    @property
    def listed_references(self) -> set[str]:
        """The images that AllowedImages names, in any of its forms."""
        if not self.limited:
            return set()
        return set().union(*map(self._references, self.policy.allowed_images))
