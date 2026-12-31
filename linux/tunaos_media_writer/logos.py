"""How a system looks in the "Move this computer" list: its official logo
and brand colour, from its Bootables listing (catalog/README.md, "Logos and
colours"). The app ships no logo. It loads each one from its link, once: the
links are pinned to a commit, so a stored copy never goes stale. A link that
fails these checks, or fails to load, leaves the letter tile in its place.

The same rules as windows/shell/Wootc.Shell.Core/ImageLook.cs."""

from __future__ import annotations

import hashlib
import os
import re
import tempfile
import urllib.request
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit

LOGO_HOST = "raw.githubusercontent.com"
MAX_BYTES = 1024 * 1024
TIMEOUT = 15
TEXTURE_SIZE = 256  # the longest side of a drawn SVG: 64 px at 4x
TEXT_CONTRAST = 4.5  # WCAG AA
DARK_GROUND = (0x22, 0x22, 0x26)  # libadwaita's dark window

_PNG = b"\x89PNG\r\n\x1a\n"
_REFUSED = ("<script", "<foreignobject", "javascript:", "<!entity")
_HANDLER = re.compile(r"\son[a-z]+\s*=")
_OUTSIDE = re.compile(r"""href\s*=\s*["']\s*(https?:|//|file:)""")

Color = tuple[int, int, int]


# -- checks ----------------------------------------------------------
def safe_link(link: str) -> str:
    """The link when it is one to load, else ""."""
    if not link or len(link) > 300 or not link.isascii():
        return ""
    try:
        parts = urlsplit(link)
        port = parts.port
    except ValueError:
        return ""
    if parts.scheme != "https" or parts.netloc != LOGO_HOST or port is not None or "?" in link or "#" in link:
        return ""
    return link if parts.path.endswith((".svg", ".png")) else ""


def looks_like_logo(link: str, body: bytes) -> bool:
    """A PNG by its signature, or an SVG with no script, event handler or
    outside link."""
    if not body or len(body) > MAX_BYTES:
        return False
    if link.endswith(".png"):
        return body.startswith(_PNG)
    try:
        text = body.decode("utf-8").lower()
    except UnicodeDecodeError:
        return False
    return ("<svg" in text and not any(word in text for word in _REFUSED)
            and not _HANDLER.search(text) and not _OUTSIDE.search(text))


# -- brand colour ----------------------------------------------------
def parse_color(text: str) -> Color | None:
    if not re.fullmatch(r"#[0-9a-fA-F]{6}", text):
        return None
    return int(text[1:3], 16), int(text[3:5], 16), int(text[5:7], 16)


def contrast(a: Color, b: Color) -> float:
    def luminance(color: Color) -> float:
        r, g, b = ((c / 255 / 12.92) if c / 255 <= 0.04045 else ((c / 255 + 0.055) / 1.055) ** 2.4 for c in color)
        return 0.2126 * r + 0.7152 * g + 0.0722 * b

    low, high = sorted((luminance(a), luminance(b)))
    return (high + 0.05) / (low + 0.05)


def _readable(color: Color, against: Color, toward: Color) -> Color:
    """color, moved toward black or white until it reads against the other."""
    shade = color
    for step in range(1, 21):
        if contrast(shade, against) >= TEXT_CONTRAST:
            break
        shade = tuple(round(c + (t - c) * step / 20) for c, t in zip(color, toward))
    return shade


def accent_css(color: str, dark: bool) -> str:
    """The style that gives a window this brand colour, or "" for none: white
    text on buttons, and a shade for text on the window itself."""
    brand = parse_color(color)
    if brand is None:
        return ""
    white, black = (255, 255, 255), (0, 0, 0)
    fill = _readable(brand, white, black)
    text = _readable(brand, DARK_GROUND, white) if dark else fill
    return ("window.branded {{ --accent-bg-color: {}; --accent-fg-color: #ffffff; --accent-color: {}; }}"
            .format(*("#%02x%02x%02x" % c for c in (fill, text))))


def tile_css(color: str, name: str) -> str:
    """The style of the letter tile of a system with this brand colour, or ""."""
    brand = parse_color(color)
    if brand is None:
        return ""
    fill = "#{:02x}{:02x}{:02x}".format(*_readable(brand, (255, 255, 255), (0, 0, 0)))
    return f".{name} avatar {{ background-image: none; background-color: {fill}; color: #ffffff; }}"


# -- loading ---------------------------------------------------------
class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args):
        return None  # a redirect is then an HTTPError


def download(link: str) -> bytes:
    opener = urllib.request.build_opener(_NoRedirect)
    with opener.open(link, timeout=TIMEOUT) as response:
        return response.read(MAX_BYTES + 1)


def cache_dir() -> str:
    base = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
    return os.path.join(base, "tunaos-media-writer", "logos")


class LogoLoader:
    """Loads logos off the main loop. `load` calls back with the checked
    file, on the main loop, or never when there is no logo to show."""

    def __init__(self, on_main: Callable[[Callable[[], None]], None], folder: str | None = None,
                 fetch: Callable[[str], bytes] = download) -> None:
        self._on_main = on_main
        self._folder = folder if folder is not None else cache_dir()
        self.fetch = fetch
        self._pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="logo")
        self._loaded: dict[str, bytes] = {}
        self._waiting: dict[str, list[Callable[[bytes], None]]] = {}

    def load(self, link: str, done: Callable[[bytes], None]) -> None:
        link = safe_link(link)
        if not link:
            return
        if link in self._loaded:
            done(self._loaded[link])
            return
        if link in self._waiting:
            self._waiting[link].append(done)
            return
        self._waiting[link] = [done]
        self._pool.submit(self._work, link)

    def close(self) -> None:
        self._pool.shutdown(wait=False, cancel_futures=True)

    def _work(self, link: str) -> None:
        try:
            body = self._read(link)
        except Exception:  # noqa: BLE001 - no logo is never an error to the person
            body = None
        self._on_main(lambda: self._finish(link, body))

    def _finish(self, link: str, body: bytes | None) -> None:
        waiting = self._waiting.pop(link, [])
        if body is None:
            return  # not remembered: the next list tries again
        self._loaded[link] = body
        for done in waiting:
            done(body)

    def _read(self, link: str) -> bytes | None:
        path = os.path.join(self._folder, hashlib.sha256(link.encode()).hexdigest())
        try:
            with open(path, "rb") as fh:
                body = fh.read(MAX_BYTES + 1)
            if looks_like_logo(link, body):
                return body
        except OSError:
            pass
        body = self.fetch(link)
        if not looks_like_logo(link, body):
            return None
        try:
            os.makedirs(self._folder, exist_ok=True)
            fd, temporary = tempfile.mkstemp(dir=self._folder)
            with os.fdopen(fd, "wb") as fh:
                fh.write(body)
            os.replace(temporary, path)
        except OSError:
            pass  # shown now, loaded again next time
        return body


def texture(link: str, body: bytes):
    """The logo as a Gdk.Texture, or None when it does not draw. An SVG goes
    straight to librsvg, which runs no script and opens no other file."""
    import gi

    gi.require_version("Gdk", "4.0")
    from gi.repository import Gdk, GLib

    try:
        if link.endswith(".png"):
            return Gdk.Texture.new_from_bytes(GLib.Bytes.new(body))
        import cairo

        gi.require_version("Rsvg", "2.0")
        from gi.repository import Rsvg

        handle = Rsvg.Handle.new_from_data(body)
        sized, width, height = handle.get_intrinsic_size_in_pixels()
        if not sized:
            _w, _width, _h, _height, has_box, box = handle.get_intrinsic_dimensions()
            width, height = (box.width, box.height) if has_box else (1, 1)
        scale = TEXTURE_SIZE / max(width, height)
        area = Rsvg.Rectangle()
        area.x = area.y = 0
        area.width, area.height = max(1, round(width * scale)), max(1, round(height * scale))
        surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, int(area.width), int(area.height))
        handle.render_document(cairo.Context(surface), area)
        surface.flush()
        return Gdk.MemoryTexture.new(surface.get_width(), surface.get_height(), Gdk.MemoryFormat.B8G8R8A8_PREMULTIPLIED,
                                     GLib.Bytes.new(bytes(surface.get_data())), surface.get_stride())
    except (GLib.Error, ImportError, ValueError, ZeroDivisionError):
        return None
