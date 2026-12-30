import json
from pathlib import Path
from urllib.parse import quote

import pytest

from tunaos_media_writer.launch import (
    Link,
    LinkError,
    MigrateLink,
    action_from_uri,
    bootables_listing,
    cell_and_digest,
    cell_in_namespace,
    link_from_uri,
    migrate_from_uri,
    migrate_image,
    target_from_uri,
    target_id,
)


@pytest.mark.parametrize(
    "value",
    ["ohio", "bazzite", "yellowfin-gnome", "ghcr.io/tuna-os/ohio:stable",
     "ghcr.io:443/tuna-os/ohio:stable", "ublue-os/bazzite", "projectbluefin/dakota"],
)
def test_migrate_image_valid(value):
    assert migrate_image(value) == value


@pytest.mark.parametrize(
    "value",
    ["", "Ohio", "ohio gnome", "/home/u/ohio.iso", "https://iso.tunaos.org/ohio.iso",
     "ghcr.io/tuna-os/ohio", "ghcr.io/tuna-os/../other:stable",
     "user:pass@ghcr.io/tuna-os/ohio:stable", "x" * 1025, "ublue--os/bazzite", "ublue-os/Bazzite"],
)
def test_migrate_image_invalid(value):
    with pytest.raises(LinkError):
        migrate_image(value)


@pytest.mark.parametrize(
    "uri,expected",
    [
        ("tunaos-media-writer://migrate?image=ohio", MigrateLink("ohio")),
        ("tunaos-media-writer://migrate?image=ghcr.io%2Ftuna-os%2Fohio%3Astable",
         MigrateLink("ghcr.io/tuna-os/ohio:stable")),
        ("tunaos-media-writer://migrate?image=bazzite&switch=replace",
         MigrateLink("bazzite", switch="replace")),
        ("tunaos-media-writer://migrate?image=ohio&switch=try", MigrateLink("ohio", switch="try")),
        ("tunaos-media-writer://migrate/?image=ohio", MigrateLink("ohio")),
        ("TUNAOS-MEDIA-WRITER://MIGRATE?image=ohio", MigrateLink("ohio")),
    ],
)
def test_migrate_uri_valid(uri, expected):
    assert migrate_from_uri(uri) == expected


@pytest.mark.parametrize(
    "uri",
    [
        "https://iso.tunaos.org/?image=ohio",  # unknown scheme
        "file:///home/u/ohio.iso",
        "tunaos-media-writer://build?image=ohio",  # the build action takes target=, not image=
        "tunaos-media-writer://write?image=ohio",  # unknown action
        "tunaos-media-writer://migrate/extra?image=ohio",
        "tunaos-media-writer://migrate",  # no image
        "tunaos-media-writer://migrate?image=",
        "tunaos-media-writer://migrate?image=ohio&image=bazzite",
        "tunaos-media-writer://migrate?image=Ohio",  # entry ids are lower-case
        # A migrate link never pins a build: the catalog's ref is installed.
        "tunaos-media-writer://migrate?image=ohio&digest=sha256:" + "a" * 64,
        "tunaos-media-writer://migrate?image=ghcr.io%2Ftuna-os%2Fohio%3Astable&digest=sha256:" + "a" * 64,
        "tunaos-media-writer://migrate?image=ghcr.io%2Ftuna-os%2Fohio%3Aanything&digest=sha256:" + "a" * 64,
        "tunaos-media-writer://migrate?image=ghcr.io%2Ftuna-os%2Fohio%40sha256:" + "a" * 64,
        "tunaos-media-writer://migrate?image=ghcr.io%2Ftuna-os%2Fohio%40sha256:" + "a" * 64 + "&switch=replace",
        "tunaos-media-writer://migrate?image=ohio&digest=",
        "tunaos-media-writer://migrate?image=ohio&digest=sha256:xyz",
        "tunaos-media-writer://migrate?image=ohio&digest=sha256:" + "a" * 64 + "&digest=sha256:" + "b" * 64,
        "tunaos-media-writer://migrate?image=ohio&switch=replace&switch=keep",
        "tunaos-media-writer://migrate?image=ohio&switch=whole",  # unknown switch mode
        "tunaos-media-writer://migrate?image=/home/u/ohio.iso",  # a local path is not an image
        "tunaos-media-writer://migrate?image=https%3A%2F%2Fiso.tunaos.org%2Fohio.iso",
    ],
)
def test_migrate_uri_invalid(uri):
    with pytest.raises(LinkError):
        migrate_from_uri(uri)


@pytest.mark.parametrize(
    "uri,expected",
    [
        ("tunaos-media-writer://build?target=yellowfin%3Agnome%3Alinux%2Famd64", "build"),
        ("tunaos-media-writer://build?bootables=ublue-os%2Fbazzite", "build"),
        ("tunaos-media-writer://migrate?image=ohio", "migrate"),
        ("TUNAOS-MEDIA-WRITER://MIGRATE?image=ohio", "migrate"),
    ],
)
def test_action_from_uri(uri, expected):
    assert action_from_uri(uri) == expected


@pytest.mark.parametrize(
    "uri",
    [
        "https://iso.tunaos.org/?image=ohio",
        "tunaos-media-writer://write?image=ohio",
        "tunaos-media-writer://migrate/extra?image=ohio",
    ],
)
def test_action_from_uri_invalid(uri):
    with pytest.raises(LinkError):
        action_from_uri(uri)


# urlsplit itself refuses these with a plain ValueError. The app catches only
# LinkError, its subclass, so the exact type matters.
@pytest.mark.parametrize("parse", [action_from_uri, link_from_uri, migrate_from_uri, target_from_uri, cell_and_digest])
@pytest.mark.parametrize(
    "uri",
    [
        "tunaos-media-writer://[build]?target=a%3Ab%3Alinux%2Famd64",
        "tunaos-media-writer://[migrate]?image=ohio",
        "tunaos-media-writer://[build?target=a%3Ab%3Alinux%2Famd64",
    ],
)
def test_malformed_action_is_a_link_error(parse, uri):
    with pytest.raises(ValueError) as caught:
        parse(uri)
    assert caught.type is LinkError


@pytest.mark.parametrize(
    "value",
    ["yellowfin:gnome:linux/amd64", "albacore:gnome-hwe:linux/amd64/v2", "flounder-sid:xfce:linux/arm64"],
)
def test_target_id_valid(value):
    assert target_id(value) == value


@pytest.mark.parametrize(
    "value",
    ["", "yellowfin", "yellowfin:gnome", "yellowfin:gnome:linux", "Yellowfin:gnome:linux/amd64",
     "yellowfin:gnome:linux/amd64 ", "--fake-helper", "../../etc:passwd:linux/amd64", "a:b:c/d:e"],
)
def test_target_id_invalid(value):
    with pytest.raises(LinkError):
        target_id(value)


@pytest.mark.parametrize(
    "uri",
    [
        "tunaos-media-writer://build?target=yellowfin%3Agnome%3Alinux%2Famd64",
        "tunaos-media-writer://build?target=yellowfin:gnome:linux/amd64",
        "tunaos-media-writer://build/?target=yellowfin%3Agnome%3Alinux%2Famd64",
        "TUNAOS-MEDIA-WRITER://BUILD?target=yellowfin%3Agnome%3Alinux%2Famd64",
    ],
)
def test_uri_valid(uri):
    assert target_from_uri(uri) == "yellowfin:gnome:linux/amd64"


def test_uri_url_encoded_variant_path():
    uri = "tunaos-media-writer://build?target=albacore%3Agnome-hwe%3Alinux%2Famd64%2Fv2"
    assert target_from_uri(uri) == "albacore:gnome-hwe:linux/amd64/v2"


@pytest.mark.parametrize(
    "uri",
    [
        "https://iso.tunaos.org/?target=yellowfin%3Agnome%3Alinux%2Famd64",  # unknown scheme
        "file:///home/u/build-request.json",
        "tunaos-media-writer://write?target=yellowfin%3Agnome%3Alinux%2Famd64",  # unknown action
        "tunaos-media-writer://build/extra?target=yellowfin%3Agnome%3Alinux%2Famd64",
        "tunaos-media-writer://build",  # no target
        "tunaos-media-writer://build?target=",
        "tunaos-media-writer://build?target=a%3Ab%3Alinux%2Famd64&target=c%3Ad%3Alinux%2Famd64",
        "tunaos-media-writer://build?target=not-a-target",  # invalid id
        "tunaos-media-writer://build?target=yellowfin%3Agnome%3Alinux%2Famd64%0A",
    ],
)
def test_uri_invalid(uri):
    with pytest.raises(LinkError):
        target_from_uri(uri)


def test_uri_without_cell_has_empty_cell_and_digest():
    uri = "tunaos-media-writer://build?target=yellowfin%3Agnome%3Alinux%2Famd64"
    assert cell_and_digest(uri) == ("", "")


def test_uri_with_cell_and_digest():
    uri = ("tunaos-media-writer://build?target=yellowfin%3Agnome%3Alinux%2Famd64"
           "&cell=ghcr.io%2Ftuna-os%2Fexample-installer%3Astable"
           "&digest=sha256%3A5d1e1de95521dd31273571f66b92a8671755cb411d209c13bed4cab65db6f735")
    cell, digest = cell_and_digest(uri)
    assert cell == "ghcr.io/tuna-os/example-installer:stable"
    assert digest == "sha256:5d1e1de95521dd31273571f66b92a8671755cb411d209c13bed4cab65db6f735"


@pytest.mark.parametrize(
    "uri",
    [
        "tunaos-media-writer://build?target=yellowfin%3Agnome%3Alinux%2Famd64&cell=%20",
        "tunaos-media-writer://build?target=yellowfin%3Agnome%3Alinux%2Famd64&digest=sha256:xyz",
        "tunaos-media-writer://build?target=yellowfin%3Agnome%3Alinux%2Famd64&digest=sha256:" + "0" * 64,
        "tunaos-media-writer://build?target=yellowfin%3Agnome%3Alinux%2Famd64&cell=a&cell=b",
    ],
)
def test_uri_bad_cell_or_digest(uri):
    with pytest.raises(LinkError):
        cell_and_digest(uri)


def test_uri_empty_cell_is_absent():
    uri = "tunaos-media-writer://build?target=yellowfin%3Agnome%3Alinux%2Famd64&cell="
    assert cell_and_digest(uri) == ("", "")


@pytest.mark.parametrize("cell", [
    "/home/user/Downloads/layout",        # a folder on this computer
    "--force-overwrite",                   # an option of the engine
    "ghcr.io/tuna-os/../other/image:tag",  # leaves the organization
    "GHCR.IO/tuna-os/image:tag",
    "ghcr.io/tuna-os/image",               # no tag and no digest
    "ghcr.io",
    "user:pass@ghcr.io/tuna-os/image:tag",
])
def test_uri_cell_must_be_a_registry_reference(cell):
    uri = "tunaos-media-writer://build?target=yellowfin%3Agnome%3Alinux%2Famd64&cell=" + quote(cell, safe="")
    with pytest.raises(LinkError):
        cell_and_digest(uri)


@pytest.mark.parametrize("cell,image,expected", [
    ("ghcr.io/tuna-os/example-installer:stable", "ghcr.io/tuna-os/yellowfin:gnome", True),
    ("ghcr.io/tuna-os/a/b@sha256:" + "0" * 64, "ghcr.io/tuna-os/yellowfin:gnome", True),
    ("ghcr.io/tuna-os-evil/example:stable", "ghcr.io/tuna-os/yellowfin:gnome", False),
    ("ghcr.io/someone/example:stable", "ghcr.io/tuna-os/yellowfin:gnome", False),
    ("registry.example.net/tuna-os/example:stable", "ghcr.io/tuna-os/yellowfin:gnome", False),
    ("ghcr.io.example.net/tuna-os/example:stable", "ghcr.io/tuna-os/yellowfin:gnome", False),
    ("ghcr.io/tuna-os/example:stable", "", False),
    ("ghcr.io/tuna-os/example:stable", "yellowfin:gnome", False),
])
def test_cell_in_namespace(cell, image, expected):
    assert cell_in_namespace(cell, image) is expected


@pytest.mark.parametrize("uri,listing", [
    ("tunaos-media-writer://build?bootables=ublue-os%2Fbazzite", "ublue-os/bazzite"),
    ("tunaos-media-writer://build?bootables=ublue-os/bazzite", "ublue-os/bazzite"),
    ("tunaos-media-writer://build/?bootables=wayblueorg%2Fwayfire", "wayblueorg/wayfire"),
    ("TUNAOS-MEDIA-WRITER://BUILD?bootables=Zirconium-Dev%2Fzirconium", "Zirconium-Dev/zirconium"),
])
def test_bootables_link(uri, listing):
    assert link_from_uri(uri) == Link(bootables=listing)


@pytest.mark.parametrize("uri", [
    "tunaos-media-writer://build?bootables=",
    "tunaos-media-writer://build?bootables=bazzite",
    "tunaos-media-writer://build?bootables=ublue-os%2FBazzite",
    "tunaos-media-writer://build?bootables=ublue-os%2Fbazzite%2Fx",
    "tunaos-media-writer://build?bootables=ublue-os%2Fbazzite%0A",
    "tunaos-media-writer://build?bootables=..%2Fbazzite",
    "tunaos-media-writer://build?bootables=ub--lue%2Fbazzite",
    "tunaos-media-writer://build?bootables=ghcr.io%2Fublue-os%2Fbazzite",
    "tunaos-media-writer://build?bootables=ublue-os%2Fbazzite&bootables=ublue-os%2Faurora",
    "tunaos-media-writer://build?bootables=ublue-os%2Fbazzite&target=yellowfin%3Agnome%3Alinux%2Famd64",
    "tunaos-media-writer://build?target=yellowfin%3Agnome%3Alinux%2Famd64&bootables=ublue-os%2Fbazzite",
    "tunaos-media-writer://build?bootables=ublue-os%2Fbazzite&target=",
    "tunaos-media-writer://build?bootables=ublue-os%2Fbazzite&cell=ghcr.io%2Fublue-os%2Fx%3Alatest",
    "tunaos-media-writer://build?bootables=ublue-os%2Fbazzite&digest=sha256%3A" + "0" * 64,
    "tunaos-media-writer://write?bootables=ublue-os%2Fbazzite",
    "https://tuna-os.github.io/bootables/?bootables=ublue-os%2Fbazzite",
])
def test_bootables_link_refused(uri):
    with pytest.raises(LinkError):
        link_from_uri(uri)


def test_link_from_uri_keeps_target_links():
    uri = ("tunaos-media-writer://build?target=yellowfin%3Agnome%3Alinux%2Famd64"
           "&cell=ghcr.io%2Ftuna-os%2Fexample-installer%3Astable")
    assert link_from_uri(uri) == Link(target="yellowfin:gnome:linux/amd64", cell="ghcr.io/tuna-os/example-installer:stable")
    with pytest.raises(LinkError):
        link_from_uri("tunaos-media-writer://build")


@pytest.mark.parametrize("value", ["", "a/b", "x" * 40 + "/os", "owner/" + "a" * 64, "owner/-os", "-owner/os"])
def test_bootables_listing_limits(value):
    with pytest.raises(LinkError):
        bootables_listing(value)


# helper/testdata/launch-links.json is the contract for the link grammar. The
# macOS and Windows suites run the same cases (a case with `platforms` that
# omits "linux" is not this app's).
_TABLE = json.loads(
    (Path(__file__).resolve().parents[2] / "helper" / "testdata" / "launch-links.json").read_text("utf-8")
)


def _mine(cases):
    return [c for c in cases if "linux" in c.get("platforms", ["linux"])]


def _id(case):
    return case["link"][:100]


@pytest.mark.parametrize("section", ["build", "migrate"])
def test_table_gives_every_app_one_outcome(section):
    """Without this, a wrong `platforms` skips an app and no suite fails."""
    apps = {}
    for case in _TABLE[section]:
        apps.setdefault(case["link"], []).extend(case.get("platforms", ["linux", "macos", "windows"]))
    assert {link: names for link, names in apps.items() if sorted(names) != ["linux", "macos", "windows"]} == {}


@pytest.mark.parametrize("case", _mine(_TABLE["build"]), ids=_id)
def test_table_build_links(case):
    if case["outcome"] == "refuse":
        with pytest.raises(LinkError):
            link_from_uri(case["link"])
        return
    assert link_from_uri(case["link"]) == Link(
        target=case["target"], cell=case["cell"], digest=case["digest"], bootables=case["bootables"],
        system=case.get("system", ""),
    )


@pytest.mark.parametrize("case", _mine(_TABLE["migrate"]), ids=_id)
def test_table_migrate_links(case):
    if case["outcome"] == "refuse":
        with pytest.raises(LinkError):
            if action_from_uri(case["link"]) != "migrate":
                raise LinkError("not a migrate link")
            migrate_from_uri(case["link"])
        return
    assert action_from_uri(case["link"]) == "migrate"
    assert migrate_from_uri(case["link"]) == MigrateLink(case["image"], case["switch"])


@pytest.mark.parametrize("case", _TABLE["namespace"], ids=lambda c: c["cell"][:80])
def test_table_cell_namespace(case):
    assert cell_in_namespace(case["cell"], case["image"]) is case["inside"]
