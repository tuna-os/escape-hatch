import json
import os
import threading

import pytest

from tunaos_media_writer import logos
from tunaos_media_writer.migrate import CATALOG_PATH, load_offers

BASE = "https://raw.githubusercontent.com/o/r/" + "a" * 40 + "/"
LINK = BASE + "logo.svg"
SVG = b'<svg xmlns="http://www.w3.org/2000/svg" width="10" height="5"><rect width="10" height="5"/></svg>'
PNG = b"\x89PNG\r\n\x1a\nrest"


@pytest.mark.parametrize("link", [
    "", "http" + LINK[5:], LINK + "?x=1", LINK + "#x", BASE + "logo.gif", LINK.replace(".com/", ".com:444/"),
    LINK.replace("raw.", "evil."), LINK.replace("https://", "https://user@"), BASE + "a" * 300 + ".svg", "file:///x.svg",
    LINK.replace(".com/", ".com:x/"),
])
def test_a_link_that_is_not_a_pinned_project_logo_is_not_loaded(link):
    assert logos.safe_link(link) == ""


@pytest.mark.parametrize("body", [
    b"", b"<html></html>", b"\xff<svg", SVG.replace(b"<rect", b"<script>x</script><rect"),
    SVG.replace(b"<rect", b"<rect onload = 'x'"), SVG.replace(b"<rect", b"<image href='https://x/y.png'/><rect"),
    b"<!ENTITY a 'b'>" + SVG, SVG + b" " * logos.MAX_BYTES, PNG,
])
def test_a_file_that_is_not_a_plain_svg_is_refused(body):
    assert not logos.looks_like_logo(LINK, body)


def test_good_files_are_accepted():
    assert logos.looks_like_logo(LINK, SVG)
    assert logos.looks_like_logo(BASE + "logo.png", PNG)
    assert not logos.looks_like_logo(BASE + "logo.png", SVG)


def test_every_offered_system_has_a_usable_logo_and_colour():
    for offer in load_offers():
        assert logos.safe_link(offer.logo), offer.id
        assert not offer.logo_dark or logos.safe_link(offer.logo_dark), offer.id
        assert logos.parse_color(offer.color), offer.id


def test_the_offers_carry_the_catalog_branding():
    with open(CATALOG_PATH, encoding="utf-8") as fh:
        entries = {entry["id"]: entry for entry in json.load(fh)["entries"]}
    for offer in load_offers():
        entry = entries[offer.id]
        assert (offer.logo, offer.logo_dark, offer.color) == (
            entry.get("logo", ""), entry.get("logoDark", ""), entry.get("color", ""))


@pytest.mark.parametrize("color", ["#ffff66", "#000033", "#2f9e8f", "#8a2be2", "#ffffff", "#000000", "#808080"])
@pytest.mark.parametrize("dark", [False, True])
def test_labels_stay_readable_on_any_brand_colour(color, dark):
    css = logos.accent_css(color, dark)
    fill, label, text = (logos.parse_color(part.split(";")[0].strip()) for part in css.split(": ")[1:])
    assert logos.contrast(fill, label) >= logos.TEXT_CONTRAST
    assert logos.contrast(text, logos.DARK_GROUND if dark else (255, 255, 255)) >= logos.TEXT_CONTRAST


def test_no_style_for_a_colour_that_is_none():
    assert logos.accent_css("", False) == "" and logos.accent_css("red; } *{", True) == ""


class Loop:
    """Main loop stand-in: runs what the worker threads hand over."""

    def __init__(self):
        self.calls, self.ready = [], threading.Semaphore(0)

    def __call__(self, call):
        self.calls.append(call)
        self.ready.release()

    def run_one(self):
        assert self.ready.acquire(timeout=5)
        self.calls.pop(0)()


def test_one_download_serves_every_row_and_the_next_start(tmp_path):
    fetched, got, loop = [], [], Loop()
    loader = logos.LogoLoader(loop, str(tmp_path), lambda link: fetched.append(link) or SVG)
    loader.load(LINK, got.append)
    loader.load(LINK, got.append)
    loop.run_one()
    loader.load(LINK, got.append)
    assert got == [SVG] * 3 and fetched == [LINK]

    def offline(_link):
        raise OSError("offline")

    again = logos.LogoLoader(loop, str(tmp_path), offline)
    again.load(LINK, got.append)
    loop.run_one()
    assert got == [SVG] * 4


def test_a_failed_download_shows_nothing_and_is_tried_again(tmp_path):
    answers, got, loop = [OSError("offline"), b"<html>", SVG], [], Loop()

    def fetch(_link):
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    loader = logos.LogoLoader(loop, str(tmp_path), fetch)
    for expected in ([], [], [SVG]):
        loader.load(LINK, got.append)
        loop.run_one()
        assert got == expected
    assert len(os.listdir(tmp_path)) == 1


def test_a_damaged_stored_logo_is_loaded_again(tmp_path):
    got, loop = [], Loop()
    logos.LogoLoader(loop, str(tmp_path), lambda _link: SVG).load(LINK, got.append)
    loop.run_one()
    stored = tmp_path / os.listdir(tmp_path)[0]
    stored.write_bytes(b"damaged")
    logos.LogoLoader(loop, str(tmp_path), lambda _link: SVG).load(LINK, got.append)
    loop.run_one()
    assert got == [SVG, SVG] and stored.read_bytes() == SVG


def test_an_svg_draws_in_its_own_shape():
    pytest.importorskip("cairo")
    drawn = logos.texture(LINK, SVG)
    assert (drawn.get_width(), drawn.get_height()) == (logos.TEXTURE_SIZE, logos.TEXTURE_SIZE // 2)
    assert logos.texture(LINK, b"<svg") is None
