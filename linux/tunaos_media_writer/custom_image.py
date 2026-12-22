"""An image that a person typed, with the GitHub repository that must have
signed it: the form of both fields, checked before the helper starts.

The helper (helper/internal/imagesig) decides about the image and its
signature. These rules are never wider than its own. Only the dialog on
step 1 gets here: a link or a command line cannot name an image or a signer.
No GTK here, so it is unit-testable.
"""

from __future__ import annotations

import re

# ghcr.io or quay.io, a lowercase path of two or more parts, maybe a tag.
# No digest: the helper pins the one that it checked.
_IMAGE = re.compile(
    r"(?P<host>ghcr\.io|quay\.io)/"
    r"(?P<path>[a-z0-9]+(?:[._-]+[a-z0-9]+)*(?:/[a-z0-9]+(?:[._-]+[a-z0-9]+)*)+)"
    r"(?::(?P<tag>[A-Za-z0-9_][A-Za-z0-9._-]{0,127}))?"
)
_OWNER = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}")
_REPO = re.compile(r"[A-Za-z0-9._-]{1,100}")
# A branch name of one part. ":" would name a key file, which this app
# does not take.
_BRANCH = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._-]{0,99}")


def valid_image(image: str) -> bool:
    return _IMAGE.fullmatch(image) is not None


def valid_signer(signer: str) -> bool:
    """OWNER/NAME or OWNER/NAME@BRANCH."""
    repository, at, branch = signer.partition("@")
    owner, _slash, repo = repository.partition("/")
    if not _OWNER.fullmatch(owner) or "--" in owner or not _REPO.fullmatch(repo) or repo in (".", ".."):
        return False
    return not at or (_BRANCH.fullmatch(branch) is not None and ".." not in branch
                      and not branch.endswith((".", ".lock")))


def default_signer(image: str) -> str:
    """The repository with the image's own name, for ghcr.io/OWNER/NAME.
    "" for any other image: its name does not say who built it."""
    match = _IMAGE.fullmatch(image)
    if match is None or match["host"] != "ghcr.io" or match["path"].count("/") != 1:
        return ""
    return match["path"] if valid_signer(match["path"]) else ""


def full_reference(image: str) -> str:
    """A valid image as the helper reports it: always with a tag."""
    match = _IMAGE.fullmatch(image)
    return image if match is None or match["tag"] else f"{image}:latest"


def signer_repository(signer: str) -> str:
    """OWNER/NAME of a signer, without its branch."""
    return signer.partition("@")[0]
