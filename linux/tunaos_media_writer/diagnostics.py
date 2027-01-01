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
# The tools here also write "token: <why it failed>". The cause stays; a
# token in it still goes by its form, and a URL loses its query.
_CAUSE = (r"""(?!(?<=Requesting bearer )token:|(?<=/)token":[ \t]+(?:dial |net/http|context |EOF|read |proxyconnect |tls: |x509: )|(?<=invalid username/)password: unauthorized\b|"""
          r"""token:[ \t]+(?:(?:Get|Post|Head) "|invalid username/password:))""")


# "home/" also without a slash before it: the move tool lists paths
# relative to /var.
_HOME = r"""(?:/home/|(?<![^\s"'`(\[=,:])home/)"""
# Hidden folders of a home stay only when they are this app's own.
_OWN_FILES = r"\.cache/tunaos-media-writer/|\.var/app/org\.tunaos\."
# Lists of the computer's accounts, as the move tool prints them.
_ACCOUNT_LIST = (r"(?:Source-only accounts carried verbatim|added account\(s\) use this system's id for their group)"
                 r": ")
# Folders and files that are named after an account.
_ACCOUNT_FILES = r"(?:AccountsService/(?:users|icons)|spool/(?:mail|cron)|systemd/linger|sudo/lectured)/"


# The top folders of /var that may stay: they say enough.
_VAR_NAMES = r"(?:home|lib|log|mnt|opt|roothome|spool|srv|usrlocal)"
_VAR_TOPS = _VAR_NAMES + "/"
# What the move tool prints before a full path, mostly while it copies /var
# (bootc-migrate-core/src/xattr.rs). The plain verbs count only before a path
# into a var folder.
_PATH_MESSAGE = (r"(?:(?:copying (?:file|directory|symlink)|reading (?:directory|the type of)|"
                 r"failed to (?:open src|create dst) for xattr copy:|failed to set (?:ownership|times) on the copy of|"
                 r"failed to set xattr '[^\r\n]*?' on(?: the copy of)?|skipping special file at) (?=\"?/)|"
                 r"(?:reading|copying|deleting|measuring) (?=(?:/[\w.-]+)*/var/))")
# Where such a path ends: before the cause, and before the next such message
# of the same line. Names hold colons and semicolons, so only those count.
_PATH_END = (r"(?=(?:: (?:[^:/\r\n]+ \(os error \d+\)|it is not a regular file))?"
             rf"(?:$|[:;] {_PATH_MESSAGE}))")
# The start of a path in /var that the package move names
# (bootc-migrate-core/src/package_data.rs): up to and with its top folder. A
# known top folder with nothing after it does not match.
_CARRIED = (rf"/var/(?!(?:{_VAR_TOPS})?<redacted>|{_VAR_NAMES}(?: -> | to |: \d| \(\d|: |$))"
            rf"(?:{_VAR_TOPS})?")


def _rule(pattern: str, keep: str = "", flags: int = re.IGNORECASE):
    return re.compile(pattern, flags), keep + REDACTED


# In this order: a Bearer value before "Authorization:", and key blocks
# before anything can change their markers.
_RULES = (
    # The helper prints the whole build request, with the custom commands in
    # it. It ends at the "}" that is not indented; one that was cut off goes
    # to the end.
    _rule(r"^(request:\n).*?(?:^\}$|\Z)", r"\1", re.MULTILINE | re.DOTALL),
    _rule(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)", flags=re.DOTALL),
    _rule(r"(<keyMaterial>).*?(?=</keyMaterial>|\Z)", r"\1", re.IGNORECASE | re.DOTALL),
    # Before the rules that take the rest of a line, which would hide the end.
    # The package move names a folder of /var as the source and again as the
    # destination; the counts and the cause stay.
    _rule(rf"""((?:\[var\] carried |\[package-data\] |carrying ){_CARRIED})[^\r\n]+?"""
          r"""(?= -> /|: \d+ files, | to /)""", r"\1"),
    _rule(r"""((?:\[var\] carried|carrying) /var/[^\r\n]{0,300}?(?: -> | to )/[^\r\n]{0,200}?"""
          rf"""{_CARRIED})[^\r\n]+?"""
          rf"""(?:(?= \(\d+ files, )|{_PATH_END})""", r"\1", re.IGNORECASE | re.MULTILINE),
    _rule(rf"""({_PATH_MESSAGE}"?(?:/var/(?:{_VAR_TOPS})?)?)(?!(?:/var/)?(?:{_VAR_TOPS})?<redacted>)"""
          rf"""[^\r\n]+?{_PATH_END}""", r"\1", re.IGNORECASE | re.MULTILINE),
    _rule(r"\b(bearer|basic) +[A-Za-z0-9._~+/=-]{8,}", r"\1 "),
    _rule(r"""\$(?:1|2[abxy]?|5|6|7|y|gy|argon2(?:id|i|d))\$[^\s"':]+"""),
    _rule(r"\b\d{6}(?:-\d{6}){7}\b"),
    _rule(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_\w{20,}|AKIA[0-9A-Z]{16}|xox[abprs]-[A-Za-z0-9-]{10,}|"
          r"eyJ[\w-]+\.[\w-]+\.[\w-]+)", flags=0),
    _rule(r"(://)[^/\s]+(?=@)", r"\1"),
    _rule(r"""([a-z][a-z0-9+.-]{0,30}://[^\s"'<>?#]*[?#])[^\s"'<>]+""", r"\1"),
    _rule(r"((?:^|[^\w-])--?[\w-]*(?:password|passwd|passphrase|secret|token|api-?key|private-key|access-key|psk)"
          r"[ \t]+)[^\r\n]+", r"\1", re.IGNORECASE | re.MULTILINE),
    _rule(rf"({_CAUSE}(?:{_SECRET_WORDS}|{_ACCOUNT_WORDS}|{_SERIAL_WORDS}){_SEP})[^\r\n]+", r"\1"),
    _rule(rf"({_ACCOUNT_LIST})[^\r\n]+", r"\1"),
    # NetworkManager and iwd name a file after the Wi-Fi network, and a
    # sudoers file is often named after a person. Names hold spaces.
    _rule(r"""((?:system-connections|network-scripts|lib/iwd|sudoers\.d)/)[^\r\n]+""", r"\1"),
    _rule(rf"({_ACCOUNT_FILES})(?!<redacted>)[^\r\n]+", r"\1"),
    # The helper's drive id is path|size|serial.
    _rule(r"""(\|\d+\|)(?:'"'"'|'(?=\w)|[^\r\n"'])+""", r"\1"),
    # The helper's device-changed cause prints both drives' serials as
    # "identity %q != %q" (helper/internal/drives/drives.go:111). The rest of
    # the line goes: %q escapes quotes.
    _rule(r"""(\bidentity )(?=\\*")[^\r\n]+""", r"\1"),
    _rule(r"""(/dev/disk/by-[\w-]+/)[^\s"',]+""", r"\1"),
    # Names of files and volumes can hold quotes and colons, so the rest of
    # the line goes. Mounted volumes: the user name and the volume label.
    _rule(r"""(?<![\w.])((?:/run)?/media/)[^\r\n]+""", r"\1"),
    # A file of the person.
    _rule(r"""(/run/user/\d+/doc/)[^\r\n]+""", r"\1"),
    _rule(rf"""({_HOME}[^/\s"':]+/)(?!{_OWN_FILES}|<redacted>)[^\r\n]+""", r"\1"),
    _rule(rf"""({_HOME})[^/\s"':<]+""", r"\1"),
    # The home of root.
    _rule(r"""((?:(?<![\w.])/root|\broothome)/)(?!\.cache/|<redacted>)[^\r\n]+""", r"\1"),
    _rule(r"""([\\/]+users[\\/]+)[^\\/"<>|:*?\r\n\t]+""", r"\1"),
    _rule(r"\b(?:[0-9A-F]{2}[:-]){5}[0-9A-F]{2}\b"),
    _rule(r"\b(?:\d{1,3}\.){3}\d{1,3}\b"),
    # IPv6: with "::", or long enough not to be a time of day.
    _rule(r"(?<![\w:])(?=[0-9A-F:]*::|(?:[0-9A-F]{1,4}:){5})[0-9A-F]{0,4}(?::[0-9A-F]{0,4}){2,7}(?![\w:])"),
    # Disk, partition and machine ids. Image digests are longer and stay.
    _rule(r"\b(?:[0-9A-F]{8}-(?:[0-9A-F]{4}-){3}[0-9A-F]{12}|[0-9A-F]{32})\b"),
    # The short ids of FAT, NTFS and MBR are known by what is before them.
    _rule(rf"""(UUID(?:_SUB|_ENC)?{_SEP}(?:\\*["'])?)[^\s"',;()<>\\]+""", r"\1"),
    _rule(r"""(--(?:fs-|boot-)?uuid[ =](?:--set=\S+ )?)[0-9A-F][0-9A-F-]+""", r"\1"),
    _rule(r"""(by\\x2d(?:part)?uuid-)[^\s"',]+""", r"\1"),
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
    (_HOME + r"""([^/\s"':<>]+)""", 0),
    (_ACCOUNT_FILES + r"""([^/\s"':<>]+)""", 0),
    # The Wi-Fi network of a profile file.
    (r"system-connections/([^/\r\n]+?)\.nmconnection", 0),
    (r"""(?:network-scripts/(?:ifcfg|keys)-|lib/iwd/)([^/\r\n]+?)(?:\.(?:psk|8021x|open))?(?=[\r\n]|$)""", 0),
    # Every account of the computer, as a move with --de-migrate prints them.
    ((r"""(?<![^\s:'"<>/])([^\s:'"<>/]+): (?:no [^\r\n:]*?config to stash|stashed \d+ path|"""
     r"""no previous [^\r\n:]*?stash|restored \d+ previously)"""), 0),
    (r"""(?:stashing|restoring) [^\r\n:]*?config for ([^\s:,'"<]+)""", 0),
    (r"""running (?:pre|post)-switch hooks for ([^\s:,'"<]+)""", 0),
    (r"human account `([^`\r\n<]+)", 0),
))

# It starts only at the start of a word: a very long word would stall the window.
_EMAIL = re.compile(r"(?<![\w.%+'-])[\w.%+'-]+@[\w.-]+\.[^\W\d_]{2,}")
# getty@tty1.service is a systemd unit, not an address.
_UNIT = re.compile(r"\.(?:service|socket|target|timer|mount|device|slice|scope|path|swap)$")

# Names that many installs have say nothing about the person.
_GENERIC = frozenset({"root", "system", "public", "default", "localhost", "localhost-live", "unknown", "user",
                      "linux", "fedora", "ubuntu", "debian", "arch", "archlinux", "bazzite", "bluefin", "aurora",
                      "tunaos", REDACTED})

# Any other path through a var folder, whatever text is before it: setfiles
# and other tools of the move print them too. Only a known top folder stays.
# Home folders have their own rules. The rest of the line goes, because a
# name can hold any character. What follows "(?!" stays: this tool's own
# state and /var/tmp.
_VAR_PATH = re.compile(
    rf"(/var/(?!(?:home|roothome)/|tmp(?![\w.-])|(?:lib|log)/bootc-(?:rebase|migrate)(?![\w-])|"
    rf"(?:{_VAR_TOPS})?<redacted>|{_VAR_NAMES}(?=$|[\"':),]| -> | to | \(\d))(?:{_VAR_TOPS})?)[^\r\n]+",
    re.IGNORECASE | re.MULTILINE)

# The same for the accounts of a list, which holds system ones too.
_SYSTEM_ACCOUNTS = frozenset(
    "adm audio avahi bin brlapi cdrom chrony clevis cockpit-ws colord daemon dbus dialout dip disk dnsmasq docker "
    "flatpak floppy ftp games gdm geoclue gnome-initial-setup input kmem kvm libvirt lock lp mail man messagebus "
    "nfsnobody nm-openconnect nm-openvpn nobody nogroup openvpn pipewire polkitd power qemu render rpc rpcuser "
    "saslauth sddm shutdown sshd sssd sudo sync sys tape tcpdump tss tty usbmuxd users utempter utmp video wheel "
    "wsdd".split())  # noqa: SIM905
# The listings of the /var verification: file names of the person. The top
# folder says enough.
_VAR_LISTING = re.compile(
    r"(path\(s\) (?:missing from the live /var|different (?:size|file type) \(informational\)):\r?\n)"
    r"((?: {4}[^\n]*(?:\n|$))+)")
_LISTED = re.compile(rf"^( {{4}}(?:{_VAR_TOPS})?)(?!… and \d)[^\r\n]+", re.MULTILINE)


# Folders that say nothing about the person. Removing them everywhere would
# take the start of most paths.
_GENERAL_FOLDERS = frozenset({"/", "/home", "/media", "/mnt", "/opt", "/run", "/run/media", "/run/user", "/srv",
                              "/tmp", "/var", "/var/home", "/var/mnt", "/var/tmp"})


def _forms(value: str) -> tuple[str, str, str]:
    """The second form is the inside of a shlex-quoted word. The third is
    how Python's own errors show a path."""
    return value, value.replace("'", """'"'"'"""), repr(value)[1:-1]


def _apply_rules(text: str) -> str:
    for rule, replacement in _RULES:
        text = rule.sub(replacement, text)
    return text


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
    # The other people of this computer. The Flatpak sees only its own account.
    for entry in pwd.getpwall():
        if 1000 <= entry.pw_uid < 65534:
            users += [entry.pw_name, os.path.basename(entry.pw_dir)]
            full.append(entry.pw_gecos.split(",")[0])
    return Names(tuple(users), tuple(full), (socket.gethostname(),))


def scrub(text: str, names: Names, private: tuple[str, ...] = ()) -> str:
    """private are exact values, such as the paths the person chose."""
    known = [*names.users, *names.hosts, *(host.split(".")[0] for host in names.hosts)]
    for name in names.full:
        known += [name, *(part for part in name.split() if len(part) > 2)]
    for rule in _NAME_RULES:
        known += rule.findall(text)
    for listed in re.findall(_ACCOUNT_LIST + r"([^\r\n]+)", text):
        known += [name for name in listed.split(", ")
                  if name not in _SYSTEM_ACCOUNTS and not name.startswith(("_", "systemd-"))]

    # Before the rules, which would take the rest of the line with a path.
    exact = {form for value in private if len(value) > 3 for form in _forms(value)}
    for form in sorted(exact, key=len, reverse=True):
        text = text.replace(form, REDACTED)
    text = _VAR_LISTING.sub(lambda m: m[1] + _LISTED.sub(lambda p: p[1] + REDACTED, m[2]), text)
    text = _apply_rules(text)
    # The folder of a chosen file is printed alone and with other files in
    # it. After the rules: removed first, a folder of a home would keep them
    # from seeing the file names behind it. A rule may have changed a part
    # of the folder, so that form counts too.
    folders = {os.path.dirname(value) for value in private if os.path.isabs(value)} - _GENERAL_FOLDERS
    folders = {form for folder in folders for form in _forms(folder)}
    folders = sorted(folders | set(map(_apply_rules, folders)), key=len, reverse=True)
    # First the folder alone or before a hidden file of this app, so that the
    # cause after it stays. The /var rule then sees the other files of a
    # folder there, also behind a longer start such as the new system's.
    for form in folders:
        text = re.sub(re.escape(form) + r"(?!/(?!\.(?:tacklebox|sigstore)-))", REDACTED, text)
    text = _VAR_PATH.sub(rf"\1{REDACTED}", text)
    for form in folders:
        text = text.replace(form, REDACTED)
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
    picked = tuple(value.encode("utf-8", "replace").decode("utf-8") for value in flow.picked)
    return scrub(text, names or local_names(), picked)


def save(file: Gio.File, text: str) -> None:
    """Write exactly the previewed text. Raises GLib.Error."""
    file.replace_contents(text.encode("utf-8"), None, False, Gio.FileCreateFlags.NONE, None)
