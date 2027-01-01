"""The diagnostic report (#1136): one text that the person previews, saves and
attaches to an issue. Nothing is sent from here. No GTK.

People attach it to public issues, so the whole text is scrubbed, with the
rules of the Windows bundle (windows/app/bundle_scrub.go). When in doubt it
removes too much. No file is read but os-release, and no command is run."""

from __future__ import annotations

import os
import platform
import pwd
import re
import socket
from dataclasses import dataclass

from gi.repository import Gio

from . import VERSION
from .flow import Flow
from .host import FLATPAK_INFO
from .migrate import MigrateFlow
from .modes import Mode

REDACTED = "<redacted>"

# Names whose value is removed. A value may hold spaces, so the line goes.
_SECRET_WORDS = (
    r"(?:password|passwd|passphrase|pwd|psk|secret|token|api[_-]?key|private[_-]?key|access[_-]?key|"
    r"authorization|key ?material|key content|recovery[ _-]?(?:key|password)|personsid|ssid(?: name| \d+)?|"
    r"all user profile)(?:[_-]?(?:hash|access[_-]?key|key|id|value))*")
_ACCOUNT_WORDS = r"(?:user[ _-]?name|full[ _-]?name)"
_HOST_WORDS = r"(?:host|computer)[ _-]?name"
_SERIAL_WORDS = r"(?:serial(?:[ _-]?(?:number|short|id|no\.?))*|wwn)"
# What stands between a name and its value, also in escaped JSON.
_SEP = r"""(?:\\*["'])?[ \t]*[:=][ \t]*"""


def _rule(pattern: str, keep: str = "", flags: int = re.IGNORECASE):
    return re.compile(pattern, flags), keep + REDACTED


# In this order: a Bearer value before "Authorization:", and key blocks
# before anything can change their markers.
_RULES = (
    _rule(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)", flags=re.DOTALL),
    _rule(r"(<keyMaterial>).*?(?=</keyMaterial>|\Z)", r"\1", re.IGNORECASE | re.DOTALL),
    _rule(r"\b(bearer|basic) +[A-Za-z0-9._~+/=-]{8,}", r"\1 "),
    _rule(r"""\$(?:1|2[abxy]?|5|6|7|y|gy|argon2(?:id|i|d))\$[^\s"':]+"""),
    _rule(r"\b\d{6}(?:-\d{6}){7}\b"),
    _rule(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_\w{20,}|AKIA[0-9A-Z]{16}|xox[abprs]-[A-Za-z0-9-]{10,}|"
          r"eyJ[\w-]+\.[\w-]+\.[\w-]+)", flags=0),
    _rule(r"(://)[^/\s]+(?=@)", r"\1"),
    _rule(r"""([a-z][a-z0-9+.-]*://[^\s"'<>?#]*[?#])[^\s"'<>]+""", r"\1"),
    _rule(r"((?:^|[^\w-])--?[\w-]*(?:password|passwd|passphrase|secret|token|api-?key|private-key|access-key|psk)"
          r"[ \t]+)[^\r\n]+", r"\1", re.IGNORECASE | re.MULTILINE),
    _rule(rf"((?:{_SECRET_WORDS}|{_ACCOUNT_WORDS}|{_SERIAL_WORDS}){_SEP})[^\r\n]+", r"\1"),
    # The helper's drive id is path|size|serial.
    _rule(r"""(\|\d+\|)[^\r\n"']+""", r"\1"),
    _rule(r"""(/dev/disk/by-[\w-]+/)[^\s"',]+""", r"\1"),
    # Mounted volumes: the user name and the volume label.
    _rule(r"""(?<![\w.])((?:/run)?/media/)[^\r\n"']+""", r"\1"),
    # A file of the person. Hidden folders (the app's cache) stay.
    _rule(r"""(/run/user/\d+/doc/)[^\r\n"':]+""", r"\1"),
    _rule(r"""(/home/[^/\s"':]+/)(?!\.|<redacted>)[^\r\n"':]+""", r"\1"),
    _rule(r"""(/home/)[^/\s"':<]+""", r"\1"),
    _rule(r"""([\\/]+users[\\/]+)[^\\/"<>|:*?\r\n\t]+""", r"\1"),
    _rule(r"\b(?:[0-9A-F]{2}[:-]){5}[0-9A-F]{2}\b"),
    _rule(r"\b(?:\d{1,3}\.){3}\d{1,3}\b"),
    # IPv6: with "::", or long enough not to be a time of day.
    _rule(r"(?<![\w:])(?=[0-9A-F:]*::|(?:[0-9A-F]{1,4}:){5})[0-9A-F]{0,4}(?::[0-9A-F]{0,4}){2,7}(?![\w:])"),
    # Disk, partition and machine ids. Image digests are longer and stay.
    _rule(r"\b(?:[0-9A-F]{8}-(?:[0-9A-F]{4}-){3}[0-9A-F]{12}|[0-9A-F]{32})\b"),
)

# Lines that carry a person's or a computer's name. Group 1 is the name: it is
# removed there, and learned so that it goes everywhere.
_NAME_RULES = tuple(re.compile(pattern, flags) for pattern, flags in (
    (r"Hostname set to <([^<>\r\n]+)", 0),
    (rf"""{_HOST_WORDS}{_SEP}(?:\\*["'])?([^\s"'\\,;<>]+)""", re.IGNORECASE),
    (rf"""{_ACCOUNT_WORDS}{_SEP}(?:\\*["'])?([^"'\\\r\n<>]+)""", re.IGNORECASE),
    (r"""\b(?:SUDO_USER|USER|LOGNAME)=([^\s"'<]+)""", re.IGNORECASE),
    (r"""(?:creating user |no passwd entry for |new user: name=|for user )([^\s,'"(<]+)""", 0),
    (r"""\b(?:user|account) \\*['"]([^'"\r\n<]+)""", re.IGNORECASE),
    (r"\buid=\d+\(([^)\r\n<]+)", 0),
    (r"Authenticating as: [^\r\n(<]*\(([^)\r\n<]+)", 0),
    (r"Authenticating as: ([^\r\n(<]+)", 0),
    # The host in a journal line.
    (r"\b[A-Z][a-z]{2} [ \d]\d \d\d:\d\d:\d\d ([\w.-]+) [\w./@-]+(?:\[\d+\])?:", 0),
    (r"""(?<![\w.])(?:/run)?/media/([^/\s"'<>]+)/[^\s"']""", 0),
    (r"""/home/([^/\s"':<>]+)""", 0),
))

_EMAIL = re.compile(r"[\w.%+'-]+@[\w.-]+\.[^\W\d_]{2,}")
# getty@tty1.service is a systemd unit, not an address.
_UNIT = re.compile(r"\.(?:service|socket|target|timer|mount|device|slice|scope|path|swap)$")

# Names that many installs have say nothing about the person.
_GENERIC = frozenset({"root", "system", "public", "default", "localhost", "localhost-live", "unknown", "user",
                      "linux", "fedora", "ubuntu", "debian", "arch", "archlinux", "bazzite", "bluefin", "aurora",
                      "tunaos", REDACTED})


@dataclass(frozen=True)
class Names:
    """The account and computer names that are known without a log."""

    users: tuple[str, ...] = ()
    full: tuple[str, ...] = ()  # each word of these goes too
    hosts: tuple[str, ...] = ()


def local_names() -> Names:
    """Inside the Flatpak the account is the host's; its computer name can
    differ, so the log rules learn that one too."""
    users, full = [os.environ.get("USER", ""), os.environ.get("LOGNAME", "")], []
    try:
        entry = pwd.getpwuid(os.getuid())
        users += [entry.pw_name, os.path.basename(entry.pw_dir)]
        full.append(entry.pw_gecos.split(",")[0])
    except KeyError:
        pass
    return Names(tuple(users), tuple(full), (socket.gethostname(),))


def scrub(text: str, names: Names) -> str:
    known = [*names.users, *names.hosts, *(host.split(".")[0] for host in names.hosts)]
    for name in names.full:
        known += [name, *(part for part in name.split() if len(part) > 2)]
    for rule in _NAME_RULES:
        known += rule.findall(text)

    for rule, replacement in _RULES:
        text = rule.sub(replacement, text)
    text = _EMAIL.sub(lambda m: m[0] if _UNIT.search(m[0]) else REDACTED, text)
    for rule in _NAME_RULES:
        text = rule.sub(lambda m: m[0][:m.start(1) - m.start()] + REDACTED + m[0][m.end(1) - m.start():], text)

    words = {name.strip(" \t\r\n\"'.").lower() for name in known}
    words = sorted((w for w in words if len(w) > 1 and w not in _GENERIC), key=len, reverse=True)
    if words:
        either = "|".join(map(re.escape, words))
        text = re.sub(rf"(?<![^\W_])(?:{either})(?![^\W_])", REDACTED, text, flags=re.IGNORECASE)
    return text


def _system(root: str) -> list[str]:
    flatpak = os.path.exists(os.path.join(root, FLATPAK_INFO.lstrip("/")))
    # Inside the Flatpak /etc is the runtime's.
    path = os.path.join(root, "run/host/os-release" if flatpak else "etc/os-release")
    values = {}
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                key, _sep, value = line.strip().partition("=")
                values[key] = value.strip("\"'")
    except OSError:
        pass
    return [f"System: {values.get('ID', 'unknown')} {values.get('VERSION_ID', '')}".rstrip(),
            f"Architecture: {platform.machine()}",
            f"Flatpak: {'yes' if flatpak else 'no'}"]


def _fields(*pairs: tuple[str, object]) -> list[str]:
    return [f"{name}: {value}" for name, value in pairs if value not in (None, "", ())]


def _write_lines(flow: Flow) -> list[str]:
    source, error, result = flow.source, flow.error, flow.result
    lines = _fields(("Step", flow.step.value), ("Stage", flow.stage.value), ("Part", flow.part.value),
                    ("Phase", flow.progress and flow.progress.phase))
    if source is not None:
        lines += _fields(("Target", source.target_id), ("Listing", source.bootables),
                         ("System id", source.system and source.system.id), ("Image", source.ref),
                         ("Signed by", source.signed_by), ("Installer image", source.cell_text))
    if result is not None:
        lines += _fields(("Result checked", result.verified), ("Result digest", result.manifest or result.sha256))
    if error is not None:
        lines += _fields(("Error kind", error.kind), ("Error", error.message))
    return lines + _fields(("Link message", flow.link_message))


def _move_lines(flow: MigrateFlow) -> list[str]:
    offer, scan, plan = flow.selected, flow.scan, flow.plan
    lines = _fields(("Step", flow.step.value), ("Host kind", flow.host_kind.value), ("Booted image", flow.booted),
                    ("Unavailable", flow.unavailable and flow.unavailable.value), ("Run stage", flow.run_stage + 1))
    if offer is not None:
        lines += _fields(("Target", offer.id), ("Image", offer.image_ref))
    if scan is not None:
        lines += _fields(("Compatible", scan.compatible), ("Reasons", "; ".join(scan.reasons)),
                         ("Hardware", "; ".join(scan.hardware)), ("Check error", scan.error))
    if plan is not None:
        lines += _fields(("Plan ok", plan.ok), ("Plan error", plan.error), ("Plan detail", plan.detail),
                         ("Plan", plan.text))
    return lines + _fields(("Error kind", flow.failure and flow.failure.value), ("Error", flow.error))


def report(mode: Mode, flow: Flow, migrate: MigrateFlow, log: list[str], names: Names | None = None,
           root: str = "/") -> str:
    """The scrubbed report of `mode`. log is what "Show details" shows."""
    moving = mode is Mode.MIGRATE
    lines = ["Escape Hatch diagnostic report", f"Version: {VERSION}", *_system(root),
             f"Mode: {'move' if moving else 'write'}",
             *(_move_lines(migrate) if moving else _write_lines(flow)),
             "", "--- Details ---", *log, ""]
    # A NUL would hide text from the rules and end the preview early.
    text = "\n".join(lines).replace("\x00", "")
    text = text.encode("utf-8", "replace").decode("utf-8")
    return scrub(text, names or local_names())


def save(file: Gio.File, text: str) -> None:
    """Write exactly the previewed text. Raises GLib.Error."""
    file.replace_contents(text.encode("utf-8"), None, False, Gio.FileCreateFlags.NONE, None)
