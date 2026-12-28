#!/usr/bin/env python3
"""Check an installed TunaOS against what was seeded on Windows.

usage: migration-check.py <phase2|native> <manifest.tsv>

Runs as root inside the installed system: through the guest agent in Phase 2,
and from wootc-e2e-native-migration.service on the Phase-3 native disk (the
confined agent there cannot read homes). Everything a user owns is read in a
child that has become that user, so "the bytes exist" and "the user can open
them" are one observation.

The manifest is written on Windows by tests/e2e/oem/seed-profile.ps1
("#key=value" header, then category<TAB>profile path<TAB>size<TAB>sha256<TAB>
mtime rows); the harness appends the keys only it knows (linuxUser, password,
hostname, wifi, flatpaksSelected/Deselected, windowsLook, settingsPath,
localeHandoff, slurp,
slurpWallpaperSha256, renderedWallpaperSha256/Source, seededBeforeInstall,
ippResponder, actions it ran).

Output, one line per observation:
    RESULT<TAB>PASS|FAIL|SKIP<TAB><category><TAB><message>
SKIP is an observation this cell cannot make (named in the message), never a
pass. The last line is "MIGRATION_CHECK_DONE"; its absence means the check
did not run to completion. Exit status is 0 when it completed, whatever it
found.
"""
import base64
import configparser
import contextlib
import ctypes
import ctypes.util
import grp
import hashlib
import importlib.machinery
import importlib.util
import json
import os
import pty
import pwd
import re
import select
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import time
import traceback
import xml.etree.ElementTree as ET

PHASE = sys.argv[1] if len(sys.argv) > 1 else ""
MANIFEST = sys.argv[2] if len(sys.argv) > 2 else ""
HOST_PRIVATE = "/run/initramfs/wootc-host"
HOST_VIEW = "/run/wootc/host"
NM_CONNECTIONS = "/etc/NetworkManager/system-connections"


def emit(verdict, category, message):
    message = " ".join(str(message).split())
    print(f"RESULT\t{verdict}\t{category}\t{message}", flush=True)


def read_manifest(path):
    header, rows = {}, []
    with open(path, encoding="utf-8") as stream:
        for line in stream:
            line = line.rstrip("\n").rstrip("\r")
            if not line:
                continue
            if line.startswith("#"):
                key, _, value = line[1:].partition("=")
                header.setdefault(key, []).append(value)
                continue
            category, relative, size, digest, mtime = line.split("\t")
            rows.append({"category": category, "path": relative, "size": int(size),
                         "sha256": digest, "mtime": int(mtime)})
    return {k: v[-1] for k, v in header.items()}, header, rows


def read_text(path):
    """The text of a file, or "" when it does not exist."""
    if not os.path.exists(path):
        return ""
    with open(path, encoding="utf-8", errors="replace") as stream:
        return stream.read()


def sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def as_user(account, function, *args):
    """Run function(*args) as the account (uid, gid, supplementary groups)
    in a forked child; return its JSON-serialisable result."""
    read_fd, write_fd = os.pipe()
    pid = os.fork()
    if pid == 0:
        os.close(read_fd)
        code = 0
        try:
            if os.getuid() != account.pw_uid:  # already the user: nothing to drop
                groups = [g.gr_gid for g in grp.getgrall() if account.pw_name in g.gr_mem]
                os.setgroups(groups)
                os.setgid(account.pw_gid)
                os.setuid(account.pw_uid)
            os.environ.update(HOME=account.pw_dir, USER=account.pw_name, LOGNAME=account.pw_name)
            payload = {"ok": function(*args)}
        except BaseException as error:  # reported to the parent, never raised there
            payload = {"error": f"{type(error).__name__}: {error}"}
            code = 1
        with os.fdopen(write_fd, "w") as stream:
            json.dump(payload, stream)
        os._exit(code)
    os.close(write_fd)
    with os.fdopen(read_fd) as stream:
        raw = stream.read()
    os.waitpid(pid, 0)
    payload = json.loads(raw or '{"error": "child produced nothing"}')
    if "error" in payload:
        raise RuntimeError("as " + account.pw_name + ": " + payload["error"])
    return payload["ok"]


def observe_files(paths):
    """In the user's context: size, sha256, whole-second mtime, owner."""
    seen = {}
    for path in paths:
        try:
            info = os.stat(path)
            seen[path] = {"size": info.st_size, "sha256": sha256(path),
                          "mtime": int(info.st_mtime), "uid": info.st_uid}
        except OSError as error:
            seen[path] = {"error": f"{type(error).__name__}: {error.strerror or error}"}
    return seen


def compare(category, expected, observed, path, check_mtime=True, owner=None):
    got = observed.get(path, {})
    if "error" in got:
        return f"{path}: {got['error']}"
    problems = []
    if got["size"] != expected["size"]:
        problems.append(f"size {got['size']} != {expected['size']}")
    if got["sha256"] != expected["sha256"]:
        problems.append("content differs")
    if check_mtime and got["mtime"] != expected["mtime"]:
        problems.append(f"mtime {got['mtime']} != {expected['mtime']}")
    if owner is not None and got["uid"] != owner:
        problems.append(f"owner uid {got['uid']} != {owner}")
    return f"{path}: " + ", ".join(problems) if problems else None


def run(argv, timeout=120, **kwargs):
    return subprocess.run(argv, capture_output=True, text=True, timeout=timeout, **kwargs)


def check_rows(category, rows, account, destination, check_mtime=True, owner=None, label=""):
    """Each row's Linux destination (destination(row) → path or list of
    candidate paths) must hold the seeded bytes."""
    if not rows:
        emit("SKIP", category, "nothing seeded for this category")
        return False
    resolved = []
    for row in rows:
        candidates = destination(row)
        candidates = candidates if isinstance(candidates, list) else [candidates]
        resolved.append((row, candidates))
    observed = as_user(account, observe_files, [p for _, c in resolved for p in c])
    failures = []
    for row, candidates in resolved:
        errors = [compare(category, row, observed, c, check_mtime, owner) for c in candidates]
        if all(errors):
            failures.append(errors[0] if len(candidates) == 1 else
                            f"{row['path']}: no candidate matches ({'; '.join(errors)})")
    if failures:
        emit("FAIL", category, f"{len(failures)}/{len(rows)} {label}items differ: " + " | ".join(failures[:6]))
        return False
    emit("PASS", category, f"{len(rows)} {label}items byte-identical"
         + (" with original mtimes" if check_mtime else "") + (" and owned by the user" if owner is not None else ""))
    return True


# ── account ─────────────────────────────────────────────────────────────────
def crypt_verify(password, stored):
    library = ctypes.util.find_library("crypt") or "libcrypt.so.2"
    libcrypt = ctypes.CDLL(library)
    libcrypt.crypt.restype = ctypes.c_char_p
    libcrypt.crypt.argtypes = [ctypes.c_char_p, ctypes.c_char_p]
    result = libcrypt.crypt(password.encode(), stored.encode())
    return result is not None and result.decode() == stored


# su prompts in the caller's locale, and the suite seeds a German Windows
# (probe 44889931801: "Passwort:" never matched "Password", so no password was
# sent and a working login read as failed). Run su in the C locale.
SU_ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C", "LC_ALL": "C"}


def su_login(user, password, nonce, su=None, drop_privileges=True, caller=None):
    """A real PAM password login: an unprivileged process runs su, which
    must authenticate the password through PAM before running anything.

    caller is the account su runs from (default nobody). Dakota's su
    requires pam_wheel use_uid: su from nobody is refused with "Permission
    denied" before the password matters (run 48860901034), so check_account
    runs su as the account itself, an administrator, which still has to give
    its password."""
    su = su or shutil.which("su") or "/usr/bin/su"
    pid, fd = pty.fork()
    if pid == 0:
        try:
            if drop_privileges:
                if caller is None:
                    os.setgroups([])
                    os.setgid(65534)
                    os.setuid(65534)
                else:
                    os.setgroups([g.gr_gid for g in grp.getgrall() if caller.pw_name in g.gr_mem])
                    os.setgid(caller.pw_gid)
                    os.setuid(caller.pw_uid)
            os.execve(su, [su, "-", user, "-c", f"echo {nonce}"], SU_ENV)
        finally:
            os._exit(127)
    output, sent, deadline = b"", False, time.monotonic() + 60
    while time.monotonic() < deadline:
        ready, _, _ = select.select([fd], [], [], 1)
        if fd in ready:
            try:
                chunk = os.read(fd, 4096)
            except OSError:
                break
            if not chunk:
                break
            output += chunk
            if not sent and re.search(rb"assword[^\n]*:\s*$", output):
                os.write(fd, password.encode() + b"\n")
                sent = True
    try:
        os.kill(pid, 9)
    except ProcessLookupError:
        pass
    os.waitpid(pid, 0)
    return sent and nonce.encode() in output, output.decode(errors="replace")[-300:]


def check_account(header, account):
    category = "account"
    problems = []
    if account.pw_uid < 1000:
        problems.append(f"uid {account.pw_uid} is a system uid")
    home = account.pw_dir
    if not os.path.isdir(home):
        problems.append(f"home {home} missing")
    elif os.stat(home).st_uid != account.pw_uid:
        problems.append(f"home {home} not owned by the user")
    groups = {g.gr_name for g in grp.getgrall() if account.pw_name in g.gr_mem}
    if "wheel" not in groups and "sudo" not in groups:
        problems.append(f"not an administrator (groups: {sorted(groups)})")
    sudo = run(["sudo", "-l", "-U", account.pw_name]) if shutil.which("sudo") else None
    if sudo is None:
        problems.append("sudo missing")
    elif not re.search(r"\(ALL(\s*:\s*ALL)?\)\s+(NOPASSWD:\s*)?ALL", sudo.stdout):
        problems.append("sudo does not grant ALL: " + sudo.stdout.strip()[-160:])
    password = header.get("password", "")
    stored = ""
    with open("/etc/shadow") as stream:
        for line in stream:
            fields = line.split(":")
            if fields[0] == account.pw_name:
                stored = fields[1]
    if not password:
        problems.append("harness gave no password to verify")
    elif not stored.startswith("$"):
        problems.append(f"no usable password hash (shadow field starts {stored[:2]!r})")
    elif not crypt_verify(password, stored):
        problems.append("the Windows-chosen password does not match the account's hash")
    else:
        nonce = "WOOTC_LOGIN_" + os.urandom(6).hex()
        ok, transcript = su_login(account.pw_name, password, nonce, caller=account)
        if not ok:
            problems.append("PAM login with the chosen password failed: " + transcript)
        bad_ok, _ = su_login(account.pw_name, password + "-wrong", nonce, caller=account)
        if bad_ok:
            problems.append("PAM accepted a WRONG password: the login check proves nothing")
    if problems:
        emit("FAIL", category, "; ".join(problems))
    else:
        emit("PASS", category, f"{account.pw_name} (uid {account.pw_uid}) is an administrator; "
             "the password chosen on Windows logs in through PAM and a wrong one is refused")
    wanted = header.get("hostname", "")
    if wanted:
        actual = run(["hostnamectl", "hostname", "--static"]).stdout.strip() if shutil.which("hostnamectl") else ""
        if not actual:
            with open("/etc/hostname") as stream:
                actual = stream.read().strip()
        emit("PASS" if actual == wanted else "FAIL", "hostname",
             f"static hostname {actual!r}" + ("" if actual == wanted else f", chosen on Windows {wanted!r}"))
    check_fullname(header, account)


# The login keyring (#230). GDM's password login must hand the password to
# the keyring daemon, or the first program that stores a secret asks "An
# application wants access to the keyring Login, but it is locked". Dakota
# ships oo7 (pam_oo7.so, /usr/libexec/oo7-daemon); other GNOME images ship
# gnome-keyring. A daemon started with no password (GDM autologin) keeps the
# Login keyring locked by design.
PAM_DIRS = ("/etc/pam.d", "/usr/lib/pam.d")
KEYRING_MODULES = ("pam_oo7.so", "pam_gnome_keyring.so")
OO7_DAEMON = "/usr/libexec/oo7-daemon"
LOGIN_COLLECTION = "/org/freedesktop/secrets/collection/login"


def pam_lines(service, dirs=PAM_DIRS, depth=0):
    """(type, tokens) for each rule of a PAM service, with include and
    substack followed. The first directory that has the service wins."""
    for directory in dirs:
        path = os.path.join(directory, service)
        if os.path.exists(path):
            break
    else:
        return []
    out = []
    with open(path, encoding="utf-8", errors="replace") as stream:
        for line in stream:
            tokens = line.split("#", 1)[0].split()
            if len(tokens) < 2:
                continue
            kind = tokens[0].lstrip("-")
            if tokens[1] in ("include", "substack") and len(tokens) > 2 and depth < 4:
                out += [(t, x) for t, x in pam_lines(tokens[2], dirs, depth + 1) if t == kind]
            else:
                out.append((kind, tokens))
    return out


def pam_keyring_module(service="gdm-password", dirs=PAM_DIRS):
    """The keyring module the service runs in both auth (to read the
    password) and session (to start or unlock the daemon), or None."""
    rules = pam_lines(service, dirs)
    for module in KEYRING_MODULES:
        kinds = {kind for kind, tokens in rules if module in tokens}
        if {"auth", "session"} <= kinds:
            return module
    return None


OO7_PROBE = r"""
IFS= read -r pw || true
printf '%s' "$pw" | "$1" --login >"$2" 2>&1 &
daemon=$!
i=0
until busctl --user status org.freedesktop.secrets >/dev/null 2>&1 || [ "$i" -ge 50 ]; do
    sleep 0.2; i=$((i + 1))
done
echo "LOCKED=$(busctl --user get-property org.freedesktop.secrets "$3" org.freedesktop.Secret.Collection Locked 2>&1)"
if [ "$4" = store ]; then
    echo wootc-e2e | secret-tool store --label=wootc-e2e-probe wootc-e2e probe >/dev/null 2>&1
    echo "STORED=$?"
fi
kill "$daemon" 2>/dev/null
wait "$daemon" 2>/dev/null
true
"""


# The probe runs on a new session bus that only it uses, never the user's own
# bus: a second oo7-daemon there would take the name from the real one.
# dbus-run-session (dbus-daemon) starts such a bus. Images that ship only
# dbus-broker (Bluefin, Aurora) have no dbus-run-session; there
# dbus-broker-launch serves the bus on a listening socket that it receives the
# way systemd socket activation hands it over (fd 3, LISTEN_FDS, LISTEN_PID).
# The launcher's own session.conf makes every service file activatable through
# systemd. On this bus there is no systemd: a call to such a name (secret-tool
# asks org.freedesktop.systemd1) waits for the activation until it times out.
# This configuration has no service directories, so nothing is activatable
# and such a call fails at once, as it does under dbus-run-session.
BROKER_LAUNCH = 'LISTEN_PID=$$ LISTEN_FDS=1 exec dbus-broker-launch --scope user --config-file "$0"'
BROKER_CONFIG = """<!DOCTYPE busconfig PUBLIC "-//freedesktop//DTD D-Bus Bus Configuration 1.0//EN"
 "http://www.freedesktop.org/standards/dbus/1.0/busconfig.dtd">
<busconfig>
  <type>session</type>
  <policy context="default">
    <allow send_destination="*" eavesdrop="true"/>
    <allow eavesdrop="true"/>
    <allow own="*"/>
  </policy>
</busconfig>
"""


def broker_command(fd):
    """The shell command that hands the listening socket fd to
    dbus-broker-launch as fd 3. The shell moves it: Popen closes the fds that
    are not in pass_fds after preexec_fn runs, so a dup2 there is lost."""
    move = "" if fd == 3 else f"exec 3<&{int(fd)} {int(fd)}<&-; "
    return move + BROKER_LAUNCH


def private_bus_tool():
    """The command that can start a private session bus here, or None."""
    for tool in ("dbus-run-session", "dbus-broker-launch"):
        if shutil.which(tool):
            return tool
    return None


@contextlib.contextmanager
def private_session_bus(directory, env):
    """Yield (argv prefix, env): a command run with them talks to a new
    session bus that exists only for it. The bus socket goes in directory."""
    if private_bus_tool() == "dbus-run-session":
        yield ["dbus-run-session", "--"], env
        return
    sockets = tempfile.mkdtemp(prefix="bus-", dir=directory)
    path = os.path.join(sockets, "bus")
    config = os.path.join(sockets, "session.conf")
    with open(config, "w", encoding="utf-8") as stream:
        stream.write(BROKER_CONFIG)
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listener.bind(path)
    listener.listen(64)
    fd = listener.fileno()
    # The launcher connects to the bus it serves (under systemd that is
    # $XDG_RUNTIME_DIR/bus); without an address it stops with ENOMEDIUM.
    env = {**env, "DBUS_SESSION_BUS_ADDRESS": f"unix:path={path}"}
    broker = subprocess.Popen(["sh", "-c", broker_command(fd), config], env=env, pass_fds=(fd,),
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    listener.close()
    try:
        yield [], env
    finally:
        broker.terminate()
        try:
            broker.wait(timeout=10)
        except subprocess.TimeoutExpired:
            broker.kill()
            broker.wait()
        shutil.rmtree(sockets, ignore_errors=True)


def oo7_login(account, data_home, password, store=False):
    """Start oo7-daemon the way pam_oo7 does after a password login, on a
    private session bus, and report whether the Login keyring is locked."""
    env = {"PATH": "/usr/bin:/bin", "LANG": "C", "HOME": account.pw_dir, "XDG_DATA_HOME": data_home,
           "USER": account.pw_name, "LOGNAME": account.pw_name}
    log = os.path.join(data_home, "oo7-daemon.log")
    with private_session_bus(data_home, env) as (prefix, bus_env):
        out = run(prefix + ["sh", "-c", OO7_PROBE, "sh", OO7_DAEMON, log, LOGIN_COLLECTION,
                            "store" if store else "lookup"], input=password + "\n", env=bus_env, timeout=60)
    locked = re.search(r"^LOCKED=b (true|false)$", out.stdout, re.M)
    stored = re.search(r"^STORED=(\d+)$", out.stdout, re.M)
    try:
        with open(log, encoding="utf-8", errors="replace") as stream:
            text = re.sub(r"\x1b\[[0-9;]*m", "", stream.read())
        tail = " | ".join(line.split(" ", 1)[-1] for line in text.splitlines()
                          if (" WARN " in line or " ERROR " in line) and "keyring" in line)[-240:]
    except OSError:
        tail = ""
    return {"locked": locked.group(1) if locked else None, "stored": stored.group(1) if stored else None,
            "out": " ".join(re.findall(r"^(?:LOCKED|STORED)=.*$", out.stdout, re.M)) or out.stderr[-160:],
            "log": tail}


def oo7_probe(account, password):
    """In the user's context, on a copy of the user's keyrings: the chosen
    password opens the Login keyring (a new one, or the one already there),
    and a wrong password does not."""
    data_home = tempfile.mkdtemp(prefix="wootc-e2e-keyring-")
    try:
        existing = os.path.join(account.pw_dir, ".local/share/keyrings")
        found = sorted(os.listdir(os.path.join(existing, "v1"))) if os.path.isdir(os.path.join(existing, "v1")) else []
        if os.path.isdir(existing):
            shutil.copytree(existing, os.path.join(data_home, "keyrings"))
        right = oo7_login(account, data_home, password, store=True)
        written = os.path.exists(os.path.join(data_home, "keyrings/v1/login.keyring"))
        wrong = oo7_login(account, data_home, password + "-wrong")
        return {"existing": found, "right": right, "written": written, "wrong": wrong}
    finally:
        shutil.rmtree(data_home, ignore_errors=True)


def user_runs(uid, name):
    """A process of this uid whose command name is name (from /proc)."""
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        try:
            if os.stat(f"/proc/{pid}").st_uid == uid and open(f"/proc/{pid}/comm").read().strip() == name[:15]:
                return True
        except OSError:
            continue
    return False


def check_login_keyring(header, account):
    category = "login-keyring"
    if not any(os.path.exists(os.path.join(d, "gdm-password")) for d in PAM_DIRS):
        emit("SKIP", category, "no GDM password login on this image (not GNOME)")
        return
    module = pam_keyring_module()
    if not module:
        emit("FAIL", category, "gdm-password runs no keyring module in auth and session: "
             "the first login would ask for the Login keyring password")
        return
    password = header.get("password", "")
    if module != "pam_oo7.so" or not os.access(OO7_DAEMON, os.X_OK):
        emit("PASS", category, f"gdm-password unlocks the login keyring with {module} "
             "(the daemon check runs on oo7 images only)")
        return
    if not password or not private_bus_tool() or not shutil.which("busctl"):
        emit("FAIL", category, "cannot run the oo7 check: no password, no dbus-run-session or "
             "dbus-broker-launch for a private session bus, or no busctl")
        return
    if user_runs(account.pw_uid, "oo7-daemon"):
        emit("SKIP", category, "an oo7-daemon of the user runs already; a second one would take its PAM socket")
        return
    seen = as_user(account, oo7_probe, account, password)
    right, wrong = seen["right"], seen["wrong"]
    problems = []
    if right["locked"] != "false":
        problems.append(f"the password chosen on Windows leaves the Login keyring locked ({right['out']} {right['log']})")
    elif right["stored"] != "0" or not seen["written"]:
        problems.append(f"no secret could be stored in the unlocked Login keyring ({right['out']})")
    if wrong["locked"] != "true":
        problems.append(f"a wrong password did not leave the Login keyring locked ({wrong['out']}): the check proves nothing")
    what = ("the keyring already in the home (" + ", ".join(seen["existing"]) + ")") if seen["existing"] else "a new Login keyring"
    emit("FAIL" if problems else "PASS", category, "; ".join(problems) if problems else
         f"gdm-password hands the password to {module}; oo7-daemon opens {what} with the password "
         "chosen on Windows, and keeps it locked for a wrong one")


def check_fullname(header, account):
    """The Windows account's full name is the Linux account's GECOS name."""
    wanted = header.get("fullName", "")
    if header.get("seededBeforeInstall") != "1":
        emit("SKIP", "account-fullname", "this cell seeds after the installer collected the account (OEM path)")
        return
    if not wanted:
        emit("FAIL", "account-fullname", "the seed recorded no Windows full name")
        return
    actual = account.pw_gecos.split(",", 1)[0]
    emit("PASS" if actual == wanted else "FAIL", "account-fullname",
         f"GECOS name {actual!r}" + ("" if actual == wanted else f", Windows full name {wanted!r}"))


# ── known folders ───────────────────────────────────────────────────────────
def check_folders(header, rows, account):
    home = account.pw_dir
    files = [r for r in rows if r["category"] == "file"]
    owner = account.pw_uid if PHASE == "native" else None
    # BitLocker: Documents is a persistent copy under ~/Documents/<subdir>.
    subdir = header.get("documentsSubdir", "")

    def destination(row):
        path = row["path"]
        if subdir and path.startswith("Documents/"):
            path = "Documents/" + subdir + path[len("Documents"):]
        return os.path.join(home, path)
    check_rows("folders", files, account, destination, check_mtime=True, owner=owner, label="known-folder ")
    if PHASE == "phase2":
        # The bridge is the user's live Windows folders (SPEC §4.1): binds of
        # the Windows profile, writable by the user.
        unbound = []
        for folder in ("Documents", "Pictures", "Downloads", "Music", "Videos", "Desktop"):
            if folder == header.get("convertedFolder") or (subdir and folder == "Documents"):
                continue
            target = os.path.join(home, folder)
            source = run(["findmnt", "-n", "-o", "SOURCE", "--mountpoint", target]).stdout.strip()
            if not source:
                unbound.append(folder)
        if unbound:
            emit("FAIL", "folders-bridge", "not bridged from Windows: " + ", ".join(unbound))
        else:
            probe = os.path.join(home, "Documents", ".wootc-e2e-write-" + os.urandom(4).hex())

            def write_probe(path):
                with open(path, "w") as stream:
                    stream.write("probe")
                os.unlink(path)
                return True
            try:
                as_user(account, write_probe, probe)
                emit("PASS", "folders-bridge", "all six known folders are bound from the Windows profile and the user can write to Documents")
            except RuntimeError as error:
                emit("FAIL", "folders-bridge", f"the user cannot write to the bridged Documents: {error}")
        # Read-only Windows volume view with the installer's state masked.
        options = run(["findmnt", "-n", "-o", "OPTIONS", "--mountpoint", HOST_VIEW]).stdout.strip()
        problems = []
        if not options:
            problems.append(f"{HOST_VIEW} not mounted")
        elif "ro" not in options.split(","):
            problems.append(f"{HOST_VIEW} is not read-only ({options})")
        masked = os.path.join(HOST_VIEW, "wootc")
        if os.path.isdir(masked) and os.listdir(masked):
            problems.append(f"{masked} exposes installer state: {sorted(os.listdir(masked))[:5]}")
        # A BitLocker profile lives on the encrypted C:, not the storage
        # volume the view shows.
        canary = os.path.join(HOST_VIEW, "Users", header.get("windowsUser", account.pw_name), "Documents", "wootc-e2e-userdata.txt")
        try:
            if not subdir:
                with open(canary) as stream:
                    if header.get("runId", "") not in stream.read():
                        problems.append("the Windows drive view shows a different canary")
        except OSError as error:
            problems.append(f"the Windows drive view cannot read the canary: {error}")
        emit("FAIL" if problems else "PASS", "windows-volume",
             "; ".join(problems) or f"Windows drive readable at {HOST_VIEW}, read-only, installer state masked")
    if header.get("convertedFolder"):
        folder = header["convertedFolder"]
        target = os.path.join(home, folder)
        mounted = run(["findmnt", "-n", "--mountpoint", target]).stdout.strip()
        marker = os.path.join(home, ".config", "wootc", "converted-" + folder)
        problems = []
        if mounted:
            problems.append(f"~/{folder} is still a mount ({mounted.split()[1] if len(mounted.split()) > 1 else mounted})")
        if not os.path.exists(marker):
            problems.append(f"no conversion marker {marker}")
        emit("FAIL" if problems else "PASS", "convert",
             "; ".join(problems) or f"~/{folder} converted to native storage (marker present, no bind); its files are checked under folders")


# ── office, fonts ───────────────────────────────────────────────────────────
def check_office(header, rows, account):
    home = account.pw_dir
    lo = os.path.join(home, ".config/libreoffice/4/user")
    check_rows("office-templates", [r for r in rows if r["category"] == "template"], account,
               lambda r: os.path.join(lo, "template", os.path.basename(r["path"])), check_mtime=False)
    words = [w for w in header.get("dictionary", "").split(",") if w]

    def read_text(path):
        with open(path, encoding="utf-8", errors="replace") as stream:
            return stream.read()
    try:
        text = as_user(account, read_text, os.path.join(lo, "wordbook/standard.dic"))
        missing = [w for w in words if w not in text.split()]
        emit("FAIL" if missing else "PASS", "office-dictionary",
             f"missing words {missing}" if missing else f"all {len(words)} custom dictionary words in LibreOffice standard.dic")
    except RuntimeError as error:
        emit("FAIL", "office-dictionary", str(error))
    try:
        text = as_user(account, read_text, os.path.join(lo, "wootc-office-autocorrect.txt"))
        emit("PASS" if "tehm" in text and "them" in text else "FAIL", "office-autocorrect",
             "AutoCorrect pairs recovered for review" if "tehm" in text else "AutoCorrect review file lacks the seeded pairs")
    except RuntimeError as error:
        emit("FAIL", "office-autocorrect", str(error))
    fonts = [r for r in rows if r["category"] == "font"]
    if check_rows("fonts", fonts, account,
                  lambda r: os.path.join(home, ".local/share/fonts", os.path.basename(r["path"])), check_mtime=False):
        if shutil.which("fc-list"):
            def fc_files():
                return subprocess.run(["fc-list", "--format", "%{file}\n"], capture_output=True, text=True, timeout=120).stdout
            listed = as_user(account, fc_files)
            missing = [r["path"] for r in fonts if os.path.join(home, ".local/share/fonts", os.path.basename(r["path"])) not in listed]
            emit("FAIL" if missing else "PASS", "fonts-usable",
                 f"fontconfig does not list {missing}" if missing else "fontconfig lists the migrated font for the user")
        else:
            emit("SKIP", "fonts-usable", "fc-list not in the image")


# ── apps ────────────────────────────────────────────────────────────────────
def check_apps(header, rows, account):
    home = account.pw_dir

    def read_json(path):
        with open(path, encoding="utf-8") as stream:
            return json.load(stream)
    expected = {"com.visualstudio.code", "org.telegram.desktop", "com.obsproject.Studio", "org.gimp.GIMP",
                "org.videolan.VLC", "com.discordapp.Discord", "com.spotify.Client", "com.slack.Slack",
                "com.valvesoftware.Steam", "org.inkscape.Inkscape", "org.audacityteam.Audacity"}
    try:
        report = as_user(account, read_json, os.path.join(home, ".config/wootc/bridge-apps.json"))
        found = {a.get("flatpak") for a in report.get("apps", [])}
        missing = sorted(expected - found)
        emit("FAIL" if missing else "PASS", "apps-detected",
             f"Windows apps not mapped to Flatpaks: {missing}" if missing else f"{len(expected)} seeded Windows apps mapped to their Flathub IDs")
    except RuntimeError as error:
        emit("FAIL", "apps-detected", f"no app-detection report: {error}")
    check_rows("apps-vscode", [r for r in rows if r["category"] == "vscode"], account,
               lambda r: os.path.join(home, ".config/Code/User", r["path"].split("Code/User/", 1)[1]), check_mtime=False)
    try:
        listed = as_user(account, lambda p: open(p).read().split(), os.path.join(home, ".config/wootc/vscode-extensions.txt"))
        wanted = [e for e in header.get("vscodeExtensions", "").split(",") if e]
        missing = [e for e in wanted if e not in listed]
        emit("FAIL" if missing else "PASS", "apps-vscode-extensions",
             f"extension inventory lacks {missing}" if missing else f"extension inventory lists {wanted}")
    except RuntimeError as error:
        emit("FAIL", "apps-vscode-extensions", str(error))
    check_rows("apps-telegram", [r for r in rows if r["category"] == "telegram"], account,
               lambda r: os.path.join(home, ".var/app/org.telegram.desktop/data/TelegramDesktop/tdata",
                                      r["path"].split("tdata/", 1)[1]), check_mtime=False)
    check_rows("apps-obs", [r for r in rows if r["category"] == "obs"], account,
               lambda r: os.path.join(home, ".var/app/com.obsproject.Studio/config/obs-studio",
                                      r["path"].split("obs-studio/", 1)[1]), check_mtime=False)
    check_flatpaks(header, account)


RUNTIME_DIRS = "/run/user"
RUNTIME_DIR_WAIT = 30  # seconds
LAUNCH_TIMEOUT = 300  # seconds


def runtime_dir_state(path):
    """The runtime directory as the calling user sees it."""
    try:
        info = os.stat(path)
    except OSError as error:
        return {"usable": False, "exists": not isinstance(error, FileNotFoundError),
                "text": f"{path} exists={not isinstance(error, FileNotFoundError)} ({error.strerror})"}
    mode = stat.S_IMODE(info.st_mode)
    writable = os.access(path, os.W_OK | os.X_OK)
    usable = stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid() and mode & 0o700 == 0o700 and writable
    return {"usable": usable, "exists": True,
            "text": f"{path} exists=True owner={info.st_uid} mode={mode:04o} writable={writable} usable={usable}"}


def session_state(account):
    """What logind and systemd say about the user's session, on one line."""
    uid = account.pw_uid
    seen = []
    for argv in (["loginctl", "show-user", account.pw_name, "-p", "State", "-p", "Sessions", "-p", "Linger"],
                 ["systemctl", "show", f"user-runtime-dir@{uid}.service", f"user@{uid}.service",
                  "-p", "Id", "-p", "ActiveState"]):
        try:
            result = run(argv, timeout=30)
            seen.append(f"{argv[0]}: " + " ".join((result.stdout + result.stderr[-160:]).split()))
        except (OSError, subprocess.TimeoutExpired) as error:
            seen.append(f"{argv[0]}: {error}")
    return "; ".join(seen)


def launch_flatpak(app, account):
    """In the user's context: start the app's sandbox with `true`, and return
    every launch, the last one last.

    flatpak makes its instance directory below XDG_RUNTIME_DIR. The user has
    /run/user/<uid> only while a session or the lingering manager runs, and it
    goes away soon after the last session (such as the su of check_account)
    ends. So wait for it; if there is none, use a private directory. A
    directory that exists but is unusable is a fault of the installed system:
    launch with it and let that fail."""
    path = os.path.join(RUNTIME_DIRS, str(os.getuid()))
    deadline = time.monotonic() + RUNTIME_DIR_WAIT
    first = state = runtime_dir_state(path)
    while not state["usable"] and time.monotonic() < deadline:
        time.sleep(1)
        state = runtime_dir_state(path)
    launches = []
    while True:
        before, private, used, stderr = state, None, "the user's own directory", ""
        try:
            if not before["exists"]:
                used = "a private directory"
                private = tempfile.mkdtemp(prefix="wootc-e2e-runtime-")
                used += f" ({runtime_dir_state(private)['text']})"
            result = subprocess.run(["flatpak", "run", "--command=true", app], capture_output=True, text=True,
                                    timeout=LAUNCH_TIMEOUT, env=dict(os.environ, XDG_RUNTIME_DIR=private or path))
            code, stderr = result.returncode, result.stderr
        except subprocess.TimeoutExpired as error:  # its stderr is bytes or None
            code, stderr = f"never (stopped after {LAUNCH_TIMEOUT} s)", (error.stderr or b"").decode(errors="replace")
        except OSError as error:  # must not lose the launches before it
            code = f"never ({error})"
        finally:
            if private:
                shutil.rmtree(private, ignore_errors=True)
        state = runtime_dir_state(path)
        runtime = f"used {used}; before: {before['text']}; after: {state['text']}"
        if not launches and first["text"] != before["text"]:
            runtime = f"before the wait: {first['text']}; " + runtime
        launches.append({"code": code, "private": not before["exists"], "late": not first["usable"] and before["usable"],
                         "text": f"exits {code}: {stderr[-300:].strip()} (runtime directory: {runtime}"
                                 + (f"; session: {session_state(account)})" if code != 0 else ")")})
        # Only a directory that went away during the launch earns another one.
        if code == 0 or not before["usable"] or state["exists"]:
            return launches


def check_flatpaks(header, account):
    selected = [x for x in header.get("flatpaksSelected", "").split(",") if x]
    deselected = [x for x in header.get("flatpaksDeselected", "").split(",") if x]
    if not selected and not deselected:
        emit("SKIP", "apps-flatpak-install",
             "this cell chose no apps on Windows (only the native GUI directive keeps and unchecks detected apps)")
        return
    if not shutil.which("flatpak"):
        emit("FAIL", "apps-flatpak-install", "flatpak is not installed in the image")
        return
    problems, ok, notes = [], [], []
    for app in selected:
        info = run(["flatpak", "info", "--system", app])
        if info.returncode != 0:
            problems.append(f"{app} not installed system-wide ({info.stderr.strip()[-120:]})")
            continue
        launches = as_user(account, launch_flatpak, app, account)
        texts = "; ".join(f"launch {number} {launch['text']}" for number, launch in enumerate(launches, 1))
        if launches[-1]["code"] != 0:
            problems.append(f"{app} installed but `flatpak run --command=true` fails: {texts}")
            continue
        ok.append(app)
        if len(launches) > 1:
            notes.append(f"{app}: the user's runtime directory went away during a launch: {texts}")
        elif launches[0]["private"]:
            notes.append(f"{app}: the user had no runtime directory: {texts}")
        elif launches[0]["late"]:
            notes.append(f"{app}: the user's runtime directory became usable only during the wait: {texts}")
    for app in deselected:
        if run(["flatpak", "info", "--system", app]).returncode == 0:
            problems.append(f"{app} was deselected on Windows but is installed")
    receipt = "/etc/wootc/flatpak-install.json"
    if PHASE == "phase2":
        try:
            with open(receipt) as stream:
                data = json.load(stream)
            unclaimed = [a for a in selected if a not in data.get("installed", [])]
            if unclaimed:
                problems.append(f"install receipt does not list {unclaimed} as installed")
        except (OSError, ValueError) as error:
            problems.append(f"no install receipt {receipt}: {error}")
    emit("FAIL" if problems else "PASS", "apps-flatpak-install",
         "; ".join(problems or [f"{ok} installed system-wide and launch headless for the user; "
                                f"deselected {deselected} absent"]) + "".join(f"; note: {note}" for note in notes))


# ── identity, steam ─────────────────────────────────────────────────────────
def check_identity(rows, account):
    home = account.pw_dir
    face = [r for r in rows if r["category"] == "face"]
    check_rows("identity-picture", face, account, lambda r: os.path.join(home, ".face"), check_mtime=False)
    if PHASE == "phase2" and face:
        users = f"/var/lib/AccountsService/users/{account.pw_name}"
        try:
            parser = configparser.RawConfigParser()
            parser.read(users)
            icon = parser.get("User", "Icon", fallback="")
            ok = bool(icon) and os.path.exists(icon) and sha256(icon) == face[0]["sha256"]
            emit("PASS" if ok else "FAIL", "identity-accountsservice",
                 f"login-screen icon {icon} is the Windows account picture" if ok else f"AccountsService Icon={icon!r} is not the Windows picture")
        except (OSError, configparser.Error) as error:
            emit("FAIL", "identity-accountsservice", str(error))


def check_steam(header, account):
    def read_json(path):
        with open(path, encoding="utf-8") as stream:
            return json.load(stream)
    try:
        report = as_user(account, read_json, os.path.join(account.pw_dir, ".config/wootc/bridge-steam.json"))
    except RuntimeError as error:
        emit("FAIL", "steam", f"no Steam bridge report: {error}")
        return
    paths = [lib.get("path", "") for lib in report.get("libraries", [])]
    wanted = [w for w in header.get("steamLibraries", "").split(",") if w]
    missing = [w for w in wanted if not any(p.endswith("/" + w) for p in paths)]
    if missing:
        emit("FAIL", "steam", f"Steam libraries not found on the Windows drive: {missing} (saw {paths})")
    else:
        emit("PASS", "steam", f"both Windows Steam libraries found; registered={report.get('registered')}")
    # Registration needs Linux Steam's own metadata, which exists only after
    # Steam's first start (and then is never rewritten): the bridge record
    # and the chooser the user sees must say how to add each library instead
    # of claiming the games appear (docs/SPEC.md §4.1).
    if report.get("registered"):
        return
    problems = []
    failed = report.get("failed", [])
    if not failed or any("Settings > Storage" not in json.dumps(f) for f in failed):
        problems.append("unregistered libraries without Add Library guidance in bridge-steam.json: " + json.dumps(failed)[:200])
    if PHASE == "phase2":
        def chooser():
            result = subprocess.run(["/var/usrlocal/bin/wootc-manifest", "scan", "--all"], capture_output=True,
                                    text=True, timeout=120, env=dict(os.environ, WOOTC_HOST=HOST_VIEW))
            return result.stdout
        try:
            catalog = json.loads(as_user(account, chooser))
            games = [i for u in catalog.get("users", []) for c in u.get("categories", [])
                     if c.get("id") == "games" for i in c.get("items", [])]
            if not any("Settings > Storage" in i.get("detail", "") for i in games):
                problems.append(f"the migration chooser's Steam entry gives no Add Library step: {json.dumps(games)[:200]}")
        except (RuntimeError, ValueError) as error:
            problems.append(f"migration chooser unreadable: {error}")
    emit("FAIL" if problems else "PASS", "steam-guidance",
         "; ".join(problems) or f"Steam not initialised yet: the bridge record and the migration chooser tell the user "
         f"to add the {len(failed)} Windows libraries in Steam Settings > Storage")


# ── games outside Steam (#79) ───────────────────────────────────────────────
# What oem/seed-profile.ps1 puts in the primary play task of the mock GOG game.
GOG_GAME = {"executable": "DOSBOX\\dosbox.exe", "arguments": '-conf "..\\quest.conf" -c exit', "workingDir": "DOSBOX"}
# Where wootc-mount-user-dirs mounts an unlocked BitLocker C:.
BITLOCKER_VIEW = "/run/wootc/bitlk-tmp"
GAMES_STORE = ".local/share/wootc/games"
SIDELOAD = ".config/wootc/heroic-sideload.json"


def mismatches(got, want):
    return [f"{key} {got.get(key)!r} != {value!r}" for key, value in want.items() if got.get(key) != value]


def judge_games_inventory(record, title):
    """The seeded game in bridge-games.json (or None), and what is wrong with it."""
    game = next((g for g in record.get("games") or [] if g.get("title") == title), None)
    if game is None:
        return None, [f"{title!r} is not in bridge-games.json (status {record.get('status')}, "
                      f"unreadable {json.dumps(record.get('unreadable'))[:200]})"]
    problems = mismatches(game, {"launcher": "gog", "linuxTarget": "heroic-gog", "state": "found", **GOG_GAME})
    if game.get("path") not in [f"{view}/GOG Games/{title}" for view in (HOST_VIEW, BITLOCKER_VIEW)]:
        problems.append(f"path {game.get('path')!r} is not the seeded folder on the Windows drive")
    return game, problems


def judge_games_entry(manifest, title):
    """The game's entry in heroic-sideload.json (or None), and what is wrong with it."""
    entry = next((e for e in manifest.get("entries") or [] if e.get("title") == title), None)
    if entry is None:
        reasons = [s.get("reason") for s in manifest.get("skipped") or [] if s.get("title") == title]
        return None, [f"{title!r} was skipped: {reasons[0]}" if reasons else f"{title!r} is not in heroic-sideload.json"]
    folder = entry.get("gameFolder")
    if not isinstance(folder, str) or not os.path.isabs(folder):
        return None, [f"gameFolder is {folder!r}"]
    return entry, mismatches(entry, {
        "launcher": "gog", "arguments": GOG_GAME["arguments"], "needsExecutable": False,
        "executable": os.path.join(folder, *GOG_GAME["executable"].split("\\")),
        "workingFolder": os.path.join(folder, GOG_GAME["workingDir"])})


def judge_games_layer(seen):
    """The game folder must be a writable layer that keeps Windows unchanged."""
    if seen["fstype"] != "overlay":
        return [f"gameFolder is not an overlay mount (found {seen['fstype'] or 'no mount'})"]
    problems = list(seen["errors"])
    if not seen["inMerged"]:
        problems.append("a file written as the user does not appear in the game folder")
    if seen["inWindows"]:
        problems.append("a file written on Linux appeared in the Windows game folder")
    return problems


def observe_game(executable, folder, probe):
    """In the user's context: open the executable, write a file, list it."""
    errors = []
    try:
        with open(executable, "rb") as stream:
            stream.read(1)
        with open(probe, "x", encoding="utf-8") as stream:
            stream.write("wootc-e2e\n")
    except OSError as error:
        errors.append(f"{type(error).__name__}: {error}")
    try:
        listed = os.path.basename(probe) in os.listdir(folder)
    except OSError as error:
        listed = False
        errors.append(f"{type(error).__name__}: {error}")
    return {"errors": errors, "inMerged": listed}


def mounts_below(folder):
    """{mount point: filesystem type} below a folder."""
    result = run(["findmnt", "-rn", "-o", "TARGET,FSTYPE"])
    if result.returncode != 0:
        raise RuntimeError(f"findmnt exits {result.returncode}: {result.stderr.strip()[-200:]}")
    mounts = dict(line.rsplit(" ", 1) for line in result.stdout.splitlines() if " " in line)
    return {target: kind for target, kind in mounts.items() if target.startswith(folder + "/")}


GAMES_REPORT = "/var/usrlocal/bin/wootc-games-report"


def addable_id(report, title):
    """The id of a game that the report offers for adoption, or None."""
    return next((game["id"] for group in report["groups"].values() for game in group
                 if game["title"] == title and game["canAdd"] is True), None)


def read_games_report():
    """In the user's context: what the installed report prints."""
    return json.loads(subprocess.run([GAMES_REPORT, "--json"], capture_output=True, text=True, timeout=60,
                                     check=True).stdout)


def adopt_game(title, windows_folder, account, store):
    """Adopt this one game by its id, as the Your Games page does, and return
    what is wrong with the result."""
    identifier = addable_id(as_user(account, read_games_report), title)
    if identifier is None:
        return [f"wootc-games-report does not offer {title!r} for adoption"]
    before = set(os.listdir(store)) if os.path.isdir(store) else set()
    adopted = run(["/var/usrlocal/bin/wootc-games-adopt", account.pw_name, identifier], timeout=300,
                  env=dict(os.environ, WOOTC_HOST=HOST_VIEW))
    if adopted.returncode != 0:  # the reason is JSON on stdout, or a traceback on stderr
        return [f"wootc-games-adopt exits {adopted.returncode}: "
                f"{adopted.stdout.strip()[-200:]} {adopted.stderr.strip()[-300:]}"]
    others = sorted(set(os.listdir(store) if os.path.isdir(store) else []) - before - {identifier})
    if others:
        return [f"wootc-games-adopt also adopted {others}; only {identifier} was asked for"]

    def read_json(path):
        with open(path, encoding="utf-8") as stream:
            return json.load(stream)
    entry, problems = judge_games_entry(as_user(account, read_json, os.path.join(account.pw_dir, SIDELOAD)), title)
    if entry is None and adopted.stderr.strip():
        problems.append(f"wootc-games-adopt stderr: {adopted.stderr.strip()[-300:]}")
    if problems:
        return problems
    folder, working = entry["gameFolder"], entry["workingFolder"]
    seen = {"fstype": mounts_below(store).get(folder, ""), "errors": [], "inMerged": False, "inWindows": False}
    if seen["fstype"] == "overlay":  # never write into anything else
        windows_working = os.path.join(windows_folder, GOG_GAME["workingDir"])
        probe = os.path.join(working, f"wootc-e2e-{os.getpid()}.tmp")
        try:
            seen.update(as_user(account, observe_game, entry["executable"], working, probe))
            # A listing, not exists(): an unreadable Windows folder proves nothing.
            seen["inWindows"] = os.path.basename(probe) in os.listdir(windows_working)
        finally:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(probe)
    return judge_games_layer(seen)


GAMES_UNIT = "wootc-games-overlay.service"


def games_unit_state(wait=0):
    """ActiveState of the unit. Waits up to `wait` seconds while the boot has not finished it."""
    deadline = time.monotonic() + wait
    while True:
        state = run(["systemctl", "show", "-p", "ActiveState", "--value", GAMES_UNIT]).stdout.strip()
        if state in ("active", "failed") or time.monotonic() >= deadline:
            return state
        time.sleep(3)


def remount_games(store):
    """Stop and start the unit that mounts adopted games at boot, and return
    what is wrong. This simulates the boot step; it is not a reboot."""
    def overlays():
        return {target for target, kind in mounts_below(store).items() if kind == "overlay"}
    problems = []

    def systemctl(verb, timeout):
        try:
            result = run(["systemctl", verb, GAMES_UNIT], timeout=timeout)
        except subprocess.TimeoutExpired as error:
            problems.append(str(error))
            return
        if result.returncode != 0:
            problems.append(f"systemctl {verb} exits {result.returncode}: {result.stderr.strip()[-200:]}")
    adopted = overlays()
    if not adopted:
        return ["no overlay is mounted before the test"]
    state = games_unit_state(wait=60)
    if state != "active":
        problems.append(f"the boot left {GAMES_UNIT} {state!r}")
    try:
        systemctl("stop", 120)
        left = sorted(overlays())
        if left:
            problems.append(f"still mounted after the stop: {left}")
    finally:  # the unit must be active when the check ends
        systemctl("start", 330)  # longer than its own TimeoutStartSec=
    missing = sorted(adopted - overlays())
    if missing:
        problems.append(f"not mounted again after the start: {missing}")
    state = games_unit_state()
    if state != "active":
        problems.append(f"{GAMES_UNIT} is {state!r} after the start")
    return problems


def drop_adopted_games(account, store, before):
    """Unmount, then delete what this check adopted. wootc-go-native and
    wootc-graduate refuse to remove Windows while an adopted game has no
    native copy, so a game left here would stop the later stages of the run."""
    result = run(["/var/usrlocal/bin/wootc-games-overlay", "umount", account.pw_name])
    # The command names a mount that it could not release only on stderr.
    left = sorted(mounts_below(store))
    if result.returncode != 0 or left:
        return [f"wootc-games-overlay umount exits {result.returncode}, still mounted: {left} "
                f"{result.stderr.strip()[-200:]}"]
    for name in sorted(set(os.listdir(store) if os.path.isdir(store) else []) - before):
        shutil.rmtree(os.path.join(store, name))
    if not before and os.path.isdir(store) and not os.listdir(store):
        os.rmdir(store)
    with contextlib.suppress(FileNotFoundError):
        os.unlink(os.path.join(account.pw_dir, SIDELOAD))
    return []


GO_NATIVE = "/var/usrlocal/bin/wootc-go-native"
GAMES_BLOCK = "[block] adopted games not verified native"


def go_native_gate():
    """`wootc-go-native check`: its exit status, the lines of its adopted-games
    gate, and the end of its output."""
    result = run([GO_NATIVE, "check"], timeout=300)
    blocks = [line for line in result.stdout.splitlines() if line.startswith(GAMES_BLOCK)]
    return result.returncode, blocks, f"{result.stdout.strip()[-300:]} {result.stderr.strip()[-200:]}"


def copy_game(title, account, store):
    """Copy the adopted game to Linux with the command of the Copy to Linux
    button, and return what is wrong with the removal gate before and after,
    with the copy, and with the launcher entry."""
    def read_entry():
        with open(os.path.join(account.pw_dir, SIDELOAD), encoding="utf-8") as stream:
            return judge_games_entry(json.load(stream), title)
    entry, problems = as_user(account, read_entry)
    if entry is None:
        return problems
    identifier = os.path.basename(os.path.dirname(entry["gameFolder"]))
    code, blocks, output = go_native_gate()
    if code == 0 or not any(f"({identifier})" in line for line in blocks):
        problems.append(f"before the copy `wootc-go-native check` does not block on {identifier} "
                        f"(exit {code}): {output}")
    copied = run(["/var/usrlocal/bin/wootc-games-overlay", "copy", account.pw_name], timeout=300,
                 env=dict(os.environ, WOOTC_HOST=HOST_VIEW))
    if copied.returncode != 0:
        return problems + [f"wootc-games-overlay copy exits {copied.returncode}: "
                           f"{copied.stdout.strip()[-300:]} {copied.stderr.strip()[-200:]}"]
    entry, wrong = as_user(account, read_entry)
    problems += wrong
    if entry is not None:
        native = os.path.join(store, identifier, "native")
        if os.path.realpath(entry["gameFolder"]) != native:
            problems.append(f"after the copy the launcher entry leads to {entry['gameFolder']!r}, not to {native!r}")
        elif entry["executable"]:
            seen = as_user(account, observe_files, [entry["executable"]])[entry["executable"]]
            if "error" in seen:
                problems.append(f"the user cannot read {entry['executable']}: {seen['error']}")
    code, blocks, output = go_native_gate()
    if code != 0 or blocks:
        problems.append(f"after the copy `wootc-go-native check` still blocks or fails (exit {code}): {output}")
    return problems


# The "Your Games" window. This check runs before a graphical login, so it does
# not open the window: it runs the installed window's own engine as the user and
# loads the libraries that the window needs.
GAMES_GUI = "/var/usrlocal/bin/wootc-games-gui"
GAMES_DESKTOP = "/var/usrlocal/share/applications/wootc-games.desktop"
GTK_PROBE = ("import gi; gi.require_version('Gtk', '4.0'); gi.require_version('Adw', '1'); "
             "from gi.repository import Adw, GLib, Gtk, Pango")


def gtk_problem():
    """Why the window's libraries do not load, or "" when they do."""
    probe = subprocess.run([sys.executable, "-c", GTK_PROBE], capture_output=True, text=True, timeout=60)
    return "" if probe.returncode == 0 else f"exit {probe.returncode}: {probe.stderr.strip()[-200:]}"


def observe_games_page(gui):
    """In the user's context: what the window would show, and if GTK loads."""
    sys.dont_write_bytecode = True  # leave nothing beside the installed program
    loader = importlib.machinery.SourceFileLoader("wootc_games_gui", gui)
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return {"executable": os.access(gui, os.X_OK), "page": module.GamesEngine().page(), "gtk": gtk_problem()}


def judge_games_page(seen, record, title):
    """The page must list exactly the games of the inventory, with the seeded one."""
    page, problems = seen["page"], []
    if not seen["executable"]:
        problems.append(f"the user cannot run {GAMES_GUI}")
    if seen["gtk"]:
        problems.append(f"GTK 4 and libadwaita do not load ({seen['gtk']})")
    if page["state"] != "games":
        return problems + [f"the page state is {page['state']!r}: {page['detail'][-200:]}"]
    shown = sorted(game["title"] for group in page["groups"] for game in group["games"])
    listed = sorted(game.get("title") or "(unknown)" for game in record.get("games") or [])
    if shown != listed:
        problems.append(f"the page shows {shown[:10]}, the inventory lists {listed[:10]}")
    if title not in shown:
        problems.append(f"the page does not show {title!r}")
    return problems


def check_games_page(record, title, account):
    try:
        problems = judge_games_page(as_user(account, observe_games_page, GAMES_GUI), record, title)
    except RuntimeError as error:
        problems = [str(error)]
    entry = configparser.RawConfigParser(interpolation=None, strict=False)
    entry.read(GAMES_DESKTOP, encoding="utf-8")  # a missing file reads as empty
    command = entry.get("Desktop Entry", "Exec", fallback=None)
    if command != GAMES_GUI:
        problems.append(f"the menu entry {GAMES_DESKTOP} starts {command!r}")
    emit("FAIL" if problems else "PASS", "games-page",
         "; ".join(problems) or f"the Your Games page lists the inventory with {title!r} for the user, its menu entry "
         "starts it, and GTK 4 and libadwaita load; the window itself was not opened")


def check_games(header, account):
    title = header.get("gogGame")
    if not title:
        emit("SKIP", "games", "the seed recorded no GOG game")
        return
    if PHASE == "native":
        emit("SKIP", "games", "the native disk is checked without the Windows drive that holds the game")
        return

    def read_json(path):
        with open(path, encoding="utf-8") as stream:
            return json.load(stream)
    try:
        record = as_user(account, read_json, os.path.join(account.pw_dir, ".config/wootc/bridge-games.json"))
    except RuntimeError as error:
        emit("FAIL", "games-inventory", f"no game inventory: {error}")
        return
    game, problems = judge_games_inventory(record, title)
    emit("FAIL" if problems else "PASS", "games-inventory",
         "; ".join(problems) or f"the GOG game {title!r} is listed with its start arguments and working folder")
    check_games_page(record, title, account)
    if game is None or not game.get("path"):
        emit("FAIL", "games-adopt", "not run: the inventory does not give the folder of the game")
        return
    # Fedora's /home is a link to /var/home; mounts and the manifest use the real path.
    store = os.path.join(os.path.realpath(account.pw_dir), GAMES_STORE)
    before = set(os.listdir(store)) if os.path.isdir(store) else set()
    problems, remount = [], ["not run: the adoption gave no game folder that works"]
    copy = list(remount)
    try:
        problems += adopt_game(title, game["path"], account, store)
        if not problems:
            try:
                remount = remount_games(store)
            except (OSError, RuntimeError, subprocess.SubprocessError) as error:
                remount = [f"{type(error).__name__}: {error}"]
            try:
                copy = copy_game(title, account, store)
            except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
                copy = [f"{type(error).__name__}: {error}"]
    except (OSError, RuntimeError, subprocess.SubprocessError) as error:
        problems.append(f"{type(error).__name__}: {error}")
    finally:
        try:
            problems += drop_adopted_games(account, store, before)
        except (OSError, RuntimeError, subprocess.SubprocessError) as error:
            problems.append(f"clean-up: {type(error).__name__}: {error}")
    emit("FAIL" if problems else "PASS", "games-adopt",
         "; ".join(problems) or f"{title!r} has a Heroic entry with its arguments; its game folder is an overlay where "
         "the user can write, the Windows folder stayed unchanged, and the overlay was unmounted")
    emit("FAIL" if remount else "PASS", "games-remount",
         "; ".join(remount) or f"a stop of {GAMES_UNIT} released the overlay of {title!r} and a start mounted it "
         "again; this simulates the boot step, it is not a reboot")
    emit("FAIL" if copy else "PASS", "games-copy",
         "; ".join(copy) or f"`wootc-go-native check` blocked while {title!r} had no native copy; the copy moved its "
         "launcher entry to native/, and the check then passed")


# ── browsers ────────────────────────────────────────────────────────────────
def check_browsers(header, rows, account):
    # The Phase-2 boot bridge imports browsers once per user (no harness step).
    home = account.pw_dir
    chromium = [os.path.join(home, ".config/google-chrome/Default"),
                os.path.join(home, ".var/app/com.google.Chrome/config/google-chrome/Default")]
    check_rows("browsers-chrome", [r for r in rows if r["category"] == "chrome"], account,
               lambda r: [os.path.join(d, os.path.basename(r["path"])) for d in chromium], check_mtime=False)
    edge_rows = [r for r in rows if r["category"] == "edge"]
    edge_targets = chromium + [os.path.join(home, ".config/microsoft-edge/Default"),
                               os.path.join(home, ".var/app/com.microsoft.Edge/config/microsoft-edge/Default")]
    check_rows("browsers-edge", edge_rows, account,
               lambda r: [os.path.join(d, os.path.basename(r["path"])) for d in edge_targets], check_mtime=False)
    firefox = [os.path.join(home, ".mozilla/firefox/windows-import.wootc"),
               os.path.join(home, ".var/app/org.mozilla.firefox/.mozilla/firefox/windows-import.wootc")]
    check_rows("browsers-firefox", [r for r in rows if r["category"] == "firefox"], account,
               lambda r: [os.path.join(d, os.path.basename(r["path"])) for d in firefox], check_mtime=False)


# ── Wi-Fi ───────────────────────────────────────────────────────────────────
def keyfiles():
    found = {}
    directory = NM_CONNECTIONS
    for name in os.listdir(directory) if os.path.isdir(directory) else []:
        parser = configparser.RawConfigParser(interpolation=None)
        parser.optionxform = str
        try:
            parser.read(os.path.join(directory, name), encoding="utf-8")
        except configparser.Error:
            continue
        ssid = parser.get("wifi", "ssid", fallback=None)
        if ssid is not None:
            found[ssid] = {"file": name, "keyMgmt": parser.get("wifi-security", "key-mgmt", fallback="none"),
                           "psk": parser.get("wifi-security", "psk", fallback=""),
                           "mode": os.stat(os.path.join(directory, name)).st_mode & 0o777}
    return found


def check_wifi(header, raw_header):
    profiles = [json.loads(base64.b64decode(v)) for v in raw_header.get("wifi", [])]
    if not profiles:
        emit("SKIP", "wifi", "no Wi-Fi profiles were seeded")
        return
    have = keyfiles()
    known = run(["nmcli", "-t", "-f", "NAME", "connection", "show"]).stdout.splitlines() if shutil.which("nmcli") else []
    problems = []
    for profile in profiles:
        ssid, expect = profile["ssid"], profile["expect"]
        got = have.get(ssid)
        if expect == "skip":
            if got:
                problems.append(f"{ssid!r} ({profile['auth']}) should need a fresh sign-in but was imported")
            continue
        if not got:
            problems.append(f"{ssid!r} not imported")
            continue
        if got["keyMgmt"] != expect:
            problems.append(f"{ssid!r} key-mgmt {got['keyMgmt']} != {expect}")
        if profile.get("key") and got["psk"] != profile["key"]:
            problems.append(f"{ssid!r} passphrase differs")
        if got["mode"] & 0o077:
            problems.append(f"{ssid!r} keyfile is mode {oct(got['mode'])}, readable beyond root")
        if known and got["file"].rsplit(".", 1)[0] not in known and ssid not in known:
            problems.append(f"NetworkManager has not loaded {ssid!r}")
    imported = [p["ssid"] for p in profiles if p["expect"] != "skip"]
    emit("FAIL" if problems else "PASS", "wifi",
         "; ".join(problems) or f"{len(imported)} personal networks with their passphrases are NetworkManager connections; enterprise left for sign-in")
    if PHASE == "phase2":
        leftovers = [p for p in ("/var/lib/wootc/wifi-import",) if os.path.isdir(p) and any(n.endswith(".xml") for n in os.listdir(p))]
        ntfs = os.path.join(HOST_PRIVATE, "wootc/install/wifi")
        if os.path.isdir(ntfs):
            leftovers += [os.path.join(ntfs, n) for n in os.listdir(ntfs) if n.endswith(".xml")]
        emit("FAIL" if leftovers else "PASS", "wifi-cleartext",
             f"cleartext Wi-Fi exports with passphrases remain after import: {leftovers[:4]}" if leftovers
             else "no cleartext Wi-Fi export remains on Linux or the Windows drive")
        if run(["modinfo", "mac80211_hwsim"]).returncode != 0:
            emit("SKIP", "wifi-connect", "association not testable: the VM has no radio and the image lacks mac80211_hwsim")


# ── look, time zone, locale, keyboard ───────────────────────────────────────
def wallpaper_reference(header, rows):
    """The bytes of the wallpaper the Windows user saw → (sha256, problem).

    The seed writes its image as TranscodedWallpaper, but Windows re-renders
    that file from the WallPaper value at the next logon (a JPEG re-encode),
    and the GUI path logs the user on between the seed and the installer.
    The harness re-hashes TranscodedWallpaper when it reads the handoff
    (renderedWallpaperSha256) together with the source Windows recorded for
    it in TranscodedImageCache (renderedWallpaperSource). A re-rendered file
    counts only when Windows rendered it from the seeded image
    (wallpaperSource); without the re-hash the seed's own bytes are the
    reference."""
    seeded = [r for r in rows if r["category"] == "wallpaper"]
    if not seeded:
        return "", ""
    rendered = header.get("renderedWallpaperSha256", "")
    if not rendered or rendered == seeded[0]["sha256"]:
        return seeded[0]["sha256"], ""
    source, wanted = header.get("renderedWallpaperSource", ""), header.get("wallpaperSource", "")
    if not wanted or source.lower() != wanted.lower():
        return "", (f"Windows re-rendered TranscodedWallpaper from {source or 'an unrecorded source'!r}, "
                    f"not the seeded {wanted or 'wallpaper'!r}")
    return rendered, ""


def check_look(header, rows, account):
    if header.get("settingsPath") == "handoff":
        # The windows_style=off cell: no look, but the language, keyboard and
        # time zone still arrive, from locale.json and clock.json.
        check_locale_handoff(header)
        check_system_settings(header)
        return
    if header.get("windowsLook") != "1":
        emit("SKIP", "look", "Windows-Style Mode was not selected on Windows (native shell default: off)")
        return
    slurp = {}
    if header.get("slurp"):
        slurp = json.loads(base64.b64decode(header["slurp"]))
    # Windows-side collection, judged against what the seed set.
    problems = []
    for key, wanted in (("timezone", header.get("timezone")), ("darkMode", header.get("darkMode")),
                        ("accentColor", header.get("accentColor")), ("language", header.get("language"))):
        if wanted and str(slurp.get(key, "")).lower() != wanted.lower():
            problems.append(f"{key}: collected {slurp.get(key)!r}, Windows had {wanted!r}")
    reference, unseeded = wallpaper_reference(header, rows)
    collected = header.get("slurpWallpaperSha256", "")
    if unseeded:
        problems.append(unseeded)
    elif reference and collected != reference:
        problems.append("collected wallpaper is not the Windows wallpaper" if collected else "no wallpaper was collected")
    if PHASE == "phase2":
        emit("FAIL" if problems else "PASS", "look-collected",
             "; ".join(problems) or "Windows time zone, language, dark mode, accent and wallpaper collected")
    check_system_settings(header)
    if PHASE == "phase2":
        check_apply_look(header, rows, account, slurp)


# Layouts that type no Latin letters get us first (deploy.sh
# slurp_recipe_settings); the seed offers one of them, ru-RU.
SYSTEM_LAYOUTS = {"ru": "us,ru"}


def check_locale_handoff(header):
    """What the engine handed over with Windows-Style Mode off. A slurp.json
    would win over locale.json, so with one the checks after this would prove
    the other path."""
    if PHASE != "phase2":
        return
    language = header.get("language", "")
    problems = []
    if header.get("slurp"):
        problems.append("the installer wrote slurp.json with Windows-Style Mode off")
    try:
        record = json.loads(base64.b64decode(header.get("localeHandoff", "")))
    except ValueError:
        record = None
    wanted = {"schemaVersion": 1, "language": language, "keyboardLayout": language.split("-")[0].lower()}
    if record is None:
        problems.append("the installer wrote no readable locale.json")
    elif record != wanted:
        problems.append(f"locale.json is {record!r}, Windows had {wanted!r}")
    emit("FAIL" if problems else "PASS", "locale-handoff",
         "; ".join(problems) or f"locale.json names {language}, and there is no slurp.json")


def system_keyboard_is(layout, localectl, vconsole):
    """Whether the installed system's X11 layout list is exactly layout. The
    console keymap alone counts only for one layout: of two it names the
    first, which is the default of every image."""
    found = re.search(r"X11 Layout:\s*(\S+)", localectl) or re.search(r'^XKBLAYOUT="?([^"\s]+)', vconsole, re.M)
    if found and found[1] == layout:
        return True
    return "," not in layout and bool(re.search(r'KEYMAP="?' + re.escape(layout), vconsole))


def check_system_settings(header):
    """Time zone, locale and keyboard of the installed system, whichever
    record the deployer took them from."""
    zone = os.path.realpath("/etc/localtime")
    wanted = header.get("timezone", "")
    emit("PASS" if zone.endswith("/" + wanted) else "FAIL", "timezone",
         f"/etc/localtime -> {zone}" + ("" if zone.endswith("/" + wanted) else f", Windows used {wanted}"))
    language = header.get("language", "")
    lang = language.replace("-", "_") + ".UTF-8" if language else ""
    current = ""
    for line in read_text("/etc/locale.conf").splitlines():
        if line.startswith("LANG="):
            current = line.split("=", 1)[1].strip().strip('"')
    emit("PASS" if current == lang else "FAIL", "locale",
         f"LANG={current!r}" + ("" if current == lang else f", Windows language {language} wants {lang}"))
    layout = language.split("-")[0].lower() if language else ""
    layout = SYSTEM_LAYOUTS.get(layout, layout)
    keyboard = run(["localectl", "status"]).stdout if shutil.which("localectl") else ""
    has = system_keyboard_is(layout, keyboard, read_text("/etc/vconsole.conf"))
    emit("PASS" if has else "FAIL", "keyboard",
         f"system keyboard layout {layout}" if has else f"system keyboard is not {layout!r}: {' '.join(keyboard.split())[:160]}")


def check_apply_look(header, rows, account, slurp):
    """Run the first-login autostart entry the way a session would, in the
    user's systemd manager, then read the user's settings back."""
    desktop = "/etc/xdg/autostart/wootc-apply-look.desktop"
    try:
        parser = configparser.RawConfigParser(interpolation=None)
        parser.read(desktop)
        command = parser.get("Desktop Entry", "Exec")
    except (configparser.Error, OSError) as error:
        emit("FAIL", "look-applied", f"no autostart entry {desktop}: {error}")
        return
    user = account.pw_name
    run(["loginctl", "enable-linger", user])
    machine = f"{user}@.host"
    for _ in range(30):
        if run(["systemctl", "--user", "-M", machine, "is-system-running"]).stdout.strip() in ("running", "degraded"):
            break
        time.sleep(2)
    env = ["--setenv=XDG_CURRENT_DESKTOP=GNOME"]
    applied = run(["systemd-run", "-M", machine, "--user", "--wait", "--pipe", "--quiet", *env, "/bin/sh", "-c", command], timeout=300)

    def gsettings(schema, key):
        out = run(["systemd-run", "-M", machine, "--user", "--wait", "--pipe", "--quiet", "gsettings", "get", schema, key])
        return out.stdout.strip()
    uri = gsettings("org.gnome.desktop.background", "picture-uri")
    scheme = gsettings("org.gnome.desktop.interface", "color-scheme")
    sources = gsettings("org.gnome.desktop.input-sources", "sources")
    problems = []
    path = uri.strip("'").replace("file://", "")
    reference, unseeded = wallpaper_reference(header, rows)
    if unseeded:
        problems.append(unseeded)
    if not path or not os.path.exists(path) or (reference and sha256(path) != reference):
        problems.append(f"wallpaper {uri} is not the Windows wallpaper")
    if header.get("darkMode") == "true" and "dark" not in scheme:
        problems.append(f"color-scheme {scheme}")
    layout = header.get("language", "-").split("-")[0].lower()
    if f"'{layout}'" not in sources:
        problems.append(f"input sources {sources} lack {layout}")
    if not os.path.exists(os.path.join(account.pw_dir, ".config/wootc/look-applied")):
        problems.append("apply-look left no look-applied marker")
    emit("FAIL" if problems else "PASS", "look-applied",
         "; ".join(problems) + f" (apply-look rc={applied.returncode}: {applied.stdout[-160:]} {applied.stderr[-160:]})" if problems
         else "first-login autostart applied the Windows wallpaper, dark mode and keyboard layout")
    check_wallpaper_gallery(rows, account.pw_dir)


def check_wallpaper_gallery(rows, home):
    """ADVISORY: the extra wallpapers the seed added on Windows (history and a
    custom theme) are in the GNOME wallpaper picker list apply-look writes.
    Never FAIL: no Windows VM run has proven the collection yet. Old seeds
    have no wallpaper-extra rows, and then nothing is checked."""
    extras = [r for r in rows if r["category"] == "wallpaper-extra"]
    if not extras:
        return
    listing = os.path.join(home, ".local/share/gnome-background-properties/wootc-windows.xml")
    try:
        listed = [w.findtext("filename") or "" for w in ET.parse(listing).getroot().iter("wallpaper")]
    except (OSError, ET.ParseError) as error:
        emit("ADVISORY", "wallpaper-gallery", f"no GNOME wallpaper list {listing}: {error}")
        return
    hashes = set()
    for path in listed:
        try:
            hashes.add(sha256(path))
        except OSError:
            pass
    missing = [r["path"] for r in extras if r["sha256"] not in hashes]
    if missing:
        emit("ADVISORY", "wallpaper-gallery",
             f"{len(missing)} of {len(extras)} seeded Windows wallpapers not in the picker list: {missing}")
    else:
        emit("PASS", "wallpaper-gallery",
             f"all {len(extras)} seeded Windows wallpapers are in the GNOME picker list ({len(listed)} listed)")


# ── developer setup (SSH, git) ──────────────────────────────────────────────
def gitconfig(text):
    """git-config(1) sections → {"section.key": value}, enough to read a
    migrated identity without git (bluefin ships no git package)."""
    values, section = {}, ""
    for line in text.lstrip("\ufeff").splitlines():
        line = line.strip()
        if not line or line[0] in "#;":
            continue
        if line.startswith("["):
            section = line.strip("[]").split()[0].lower()
            continue
        key, _, value = line.partition("=")
        values[f"{section}.{key.strip().lower()}"] = value.strip()
    return values


def judge_git(text, header):
    """Problems with a migrated ~/.gitconfig: the Windows identity must be
    there, the Windows-only settings must not."""
    if text is None:
        return ["no ~/.gitconfig"]
    values = gitconfig(text)
    problems = []
    for key, want in (("user.name", header.get("gitName", "")), ("user.email", header.get("gitEmail", ""))):
        if values.get(key) != want:
            problems.append(f"{key} {values.get(key)!r} != {want!r}")
    carried = [k for k in ("credential.helper", "core.autocrlf") if k in values]
    if carried:
        problems.append(f"Windows-only settings carried: {carried}")
    return problems


def check_developer(header, rows, account):
    home = account.pw_dir
    ssh_rows = [r for r in rows if r["category"] in ("ssh-pub", "ssh-config", "ssh-known-hosts")]
    if not ssh_rows:
        emit("SKIP", "dev-ssh", "no SSH files were seeded")
        return
    ssh = os.path.join(home, ".ssh")

    def observe(paths, private):
        seen = {p: os.stat(p).st_mode & 0o777 for p in paths if os.path.exists(p)}
        seen["private-present"] = os.path.exists(private)
        alias = header.get("sshHostAlias", "")
        result = subprocess.run(["ssh", "-G", alias], capture_output=True, text=True, timeout=60)
        seen["ssh-G"] = [result.returncode, result.stdout, result.stderr[-300:]]
        try:
            with open(os.path.join(home, ".gitconfig"), encoding="utf-8") as stream:
                seen["gitconfig"] = stream.read()
        except FileNotFoundError:
            seen["gitconfig"] = None
        return seen
    destinations = [os.path.join(home, r["path"]) for r in ssh_rows]
    private = os.path.join(home, header.get("sshPrivate", ".ssh/id_ed25519"))
    problems = []
    # Bytes, as the user (a file the user cannot open is not migrated).
    check_rows("dev-ssh-files", ssh_rows, account, lambda r: os.path.join(home, r["path"]),
               check_mtime=False, owner=account.pw_uid)
    try:
        seen = as_user(account, observe, [ssh] + destinations, private)
    except RuntimeError as error:
        emit("FAIL", "dev-ssh", str(error))
        emit("FAIL", "dev-git", str(error))
        return
    if os.stat(ssh).st_uid != account.pw_uid or seen.get(ssh, 0o777) & 0o077:
        problems.append(f"~/.ssh is mode {oct(seen.get(ssh, 0))}, not private to the user")
    for row, path in zip(ssh_rows, destinations):
        mode = seen.get(path)
        limit = 0o077 if row["category"] == "ssh-config" else 0o022
        if mode is not None and mode & limit:
            problems.append(f"{row['path']} is mode {oct(mode)}")
    if seen["private-present"]:
        problems.append(f"the private key {header.get('sshPrivate')} was copied (SPEC §4.6: never)")
    code, out, err = seen["ssh-G"]
    wanted = header.get("sshHostName", "")
    if code != 0 or f"hostname {wanted}" not in out.splitlines():
        problems.append(f"`ssh -G {header.get('sshHostAlias')}` as the user does not resolve {wanted} (rc {code}: {err.strip()})")
    if os.path.exists("/sys/fs/selinux/enforce"):
        try:
            label = os.getxattr(ssh, "security.selinux").decode(errors="replace").rstrip("\0")
        except OSError as error:
            label = f"unreadable ({error})"
        if ":ssh_home_t:" not in label:
            problems.append(f"~/.ssh SELinux label {label}, not ssh_home_t")
    try:
        with open(os.path.join(home, ".config/wootc/bridge-developer.json"), encoding="utf-8") as stream:
            record = json.load(stream)
        left = json.dumps(record.get("leftOnWindows", []))
        if os.path.basename(private) not in left:
            problems.append(f"bridge-developer.json does not report the private key left on Windows ({left[:160]})")
    except (OSError, ValueError) as error:
        problems.append(f"no developer bridge record: {error}")
    emit("FAIL" if problems else "PASS", "dev-ssh",
         "; ".join(problems) or "public key, ssh config and known_hosts in ~/.ssh with private modes, ssh resolves the "
         "Windows host alias, the private key stayed on Windows and is reported")
    problems = judge_git(seen["gitconfig"], header)
    emit("FAIL" if problems else "PASS", "dev-git",
         "; ".join(problems) or "~/.gitconfig carries the Windows git identity and none of the Windows-only settings")


# ── printers ────────────────────────────────────────────────────────────────
PRINTER_REPORT = "/var/lib/wootc/printers.json"
IPP_LISTEN = ("127.0.0.2", 631)


def printer_report():
    with open(PRINTER_REPORT, encoding="utf-8") as stream:
        return {p.get("name"): p for p in json.load(stream).get("printers", [])}


def judge_printers(header, report):
    """The importer's per-printer verdicts against what Windows had."""
    expected = {header.get("printerOffice"): "added", header.get("printerLab"): "waiting",
                header.get("printerLabel"): "not-migrated", header.get("printerVirtual"): "not-migrated"}
    problems = []
    for name, status in expected.items():
        if not name:
            continue
        got = report.get(name)
        if not got:
            problems.append(f"{name!r} missing from {PRINTER_REPORT}")
        elif got.get("status") != status:
            problems.append(f"{name!r} is {got.get('status')} ({got.get('reason', '')}), expected {status}")
        elif status != "added" and not got.get("reason"):
            problems.append(f"{name!r} is {status} without a reason the user can read")
    office = report.get(header.get("printerOffice"), {})
    uri = f"ipp://{IPP_LISTEN[0]}:{IPP_LISTEN[1]}/ipp/print"
    if office.get("status") == "added" and office.get("uri") != uri:
        problems.append(f"office printer uri {office.get('uri')!r} != {uri}")
    return problems, office


def check_printer_queue(office):
    problems = []
    queue = office.get("queue", "")
    devices = run(["lpstat", "-v"]).stdout
    if not queue or f"{queue}: ipp://{IPP_LISTEN[0]}:{IPP_LISTEN[1]}/ipp/print" not in devices.replace("device for ", ""):
        problems.append(f"CUPS has no queue {queue!r} at the printer's IPP address: {' '.join(devices.split())[:200]}")
    default = run(["lpstat", "-d"]).stdout.strip()
    if not default.endswith(": " + queue):
        problems.append(f"Windows default printer is not the CUPS default ({default})")
    return problems


def check_printers(header):
    if header.get("seededBeforeInstall") != "1":
        emit("SKIP", "printers", "this cell seeds after the installer collected the printers (OEM path)")
        return
    if not header.get("printerOffice"):
        emit("FAIL", "printers", "the seed recorded no Windows printers")
        return
    responder = None
    spool = "/run/wootc-e2e-ipp-spool"
    try:
        if PHASE == "phase2" and not header.get("ippResponder"):
            emit("FAIL", "printers", "the harness staged no IPP Everywhere responder; the retry cannot be exercised")
            return
        if PHASE == "phase2":
            # A driverless printer at the address Windows used: the boot run
            # found nothing there, so this exercises the importer's retry.
            os.makedirs(spool, exist_ok=True)
            for name in os.listdir(spool):
                os.unlink(os.path.join(spool, name))
            responder = subprocess.Popen([sys.executable, header.get("ippResponder", ""), "--listen",
                                          f"{IPP_LISTEN[0]}:{IPP_LISTEN[1]}", "--spool", spool],
                                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            for _ in range(30):
                with contextlib.suppress(OSError), socket.create_connection(IPP_LISTEN, timeout=1):
                    break
                time.sleep(1)
            retry = run(["systemctl", "start", "wootc-printer-import.service"], timeout=600)
            if retry.returncode != 0:
                emit("FAIL", "printers", f"wootc-printer-import.service failed: {retry.stderr.strip()[-200:]}")
        try:
            report = printer_report()
        except (OSError, ValueError) as error:
            emit("FAIL", "printers", f"no printer report: {error}")
            return
        problems, office = judge_printers(header, report)
        emit("FAIL" if problems else "PASS", "printers",
             "; ".join(problems) or "the network printer became a driverless CUPS queue; the unreachable one waits for a retry, "
             "the cable and virtual printers are reported as not migrated with reasons")
        problems = check_printer_queue(office)
        emit("FAIL" if problems else "PASS", "printers-queue",
             "; ".join(problems) or f"CUPS queue {office.get('queue')} at {office.get('uri')} is the default printer, as on Windows")
        if PHASE == "phase2" and office.get("queue"):
            job = run(["lp", "-d", office["queue"], "-t", "wootc-e2e", "/etc/os-release"], timeout=60)
            delivered = False
            for _ in range(90):
                if os.listdir(spool):
                    delivered = True
                    break
                time.sleep(2)
            emit("PASS" if delivered else "FAIL", "printers-print",
                 "a print job reached the printer through the migrated queue" if delivered
                 else f"no document reached the printer ({job.stdout.strip()} {job.stderr.strip()}; "
                      f"{' '.join(run(['lpstat', '-o', '-l']).stdout.split())[:200]})")
    finally:
        if responder is not None:
            responder.kill()
            responder.wait()


def main():
    if PHASE not in ("phase2", "native") or not MANIFEST:
        print(__doc__, file=sys.stderr)
        return 2
    header, raw_header, rows = read_manifest(MANIFEST)
    account = pwd.getpwnam(header.get("linuxUser", "wootc"))
    for name, check in (("account", lambda: check_account(header, account)),
                        ("login-keyring", lambda: check_login_keyring(header, account)),
                        ("folders", lambda: check_folders(header, rows, account)),
                        ("office", lambda: check_office(header, rows, account)),
                        ("apps", lambda: check_apps(header, rows, account)),
                        ("identity", lambda: check_identity(rows, account)),
                        ("steam", lambda: check_steam(header, account)),
                        ("games", lambda: check_games(header, account)),
                        ("browsers", lambda: check_browsers(header, rows, account)),
                        ("wifi", lambda: check_wifi(header, raw_header)),
                        ("look", lambda: check_look(header, rows, account)),
                        ("developer", lambda: check_developer(header, rows, account)),
                        ("printers", lambda: check_printers(header))):
        try:
            check()
        except Exception:  # one broken check must not hide the others
            emit("FAIL", name, "check crashed: " + traceback.format_exc().strip().splitlines()[-1])
    print("MIGRATION_CHECK_DONE", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
