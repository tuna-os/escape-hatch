#!/usr/bin/env python3
"""Drive and observe Your Games (wootc-games-gui) through AT-SPI inside the guest."""
import argparse
import configparser
import ctypes as C
import json
import os
from pathlib import Path
import pwd
import shutil
import subprocess
import time

USER = "wootc"
HEROIC_APP = "com.heroicgameslauncher.hgl"
HEROIC_REMOTE = "flathub"
INSTALL_UNIT = "wootc-e2e-heroic-install"
GAMES_GUI_BIN = "/var/usrlocal/bin/wootc-games-gui"
GAMES_OVERLAY_SERVICE = "wootc-games-overlay.service"
GO_NATIVE_BIN = "/var/usrlocal/bin/wootc-go-native"
GAMES_STORE_REL = ".local/share/wootc/games"
SIDELOAD_REL = ".config/wootc/heroic-sideload.json"
BRIDGE_GAMES_REL = ".config/wootc/bridge-games.json"
# AT-SPI names one button role "push button"; GTK 4 and newer at-spi2 can say "button".
BUTTON_ROLES = ("push button", "button")


def run(args, timeout=30):
    return subprocess.check_output(args, text=True, timeout=timeout).strip()


def run_result(args, timeout=60):
    done = subprocess.run(args, text=True, capture_output=True, timeout=timeout)
    return {"returncode": done.returncode, "stdout": done.stdout, "stderr": done.stderr}


def user_command(args):
    uid = pwd.getpwnam(USER).pw_uid
    if not uid:
        raise RuntimeError("Desktop user must not be root")
    return ["runuser", "-u", USER, "--", "env", f"XDG_RUNTIME_DIR=/run/user/{uid}",
            f"DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/{uid}/bus"] + args


def desktop():
    for line in run(["loginctl", "list-sessions", "--no-legend"]).splitlines():
        session = line.split()[0]
        values = dict(row.split("=", 1) for row in run([
            "loginctl", "show-session", session, "-p", "Name", "-p", "Active", "-p", "Type", "-p", "Class"
        ]).splitlines() if "=" in row)
        if (values.get("Name") == USER and values.get("Active") == "yes" and
                values.get("Class") == "user" and values.get("Type") in ("wayland", "x11")):
            return {"session": session, **values, "uid": pwd.getpwnam(USER).pw_uid}
    raise RuntimeError("No active ordinary-user graphical desktop")


def prepare():
    if not Path("/etc/gdm").is_dir():
        raise RuntimeError("GNOME GDM fixture required for this Your Games gate")
    try:
        desktop()
    except RuntimeError:
        conf = configparser.ConfigParser()
        conf.optionxform = str
        path = Path("/etc/gdm/custom.conf")
        conf.read(path)
        if not conf.has_section("daemon"):
            conf.add_section("daemon")
        conf.set("daemon", "AutomaticLoginEnable", "True")
        conf.set("daemon", "AutomaticLogin", USER)
        with path.open("w") as output:
            conf.write(output)
        run(["systemctl", "restart", "display-manager"])
    return {"prepared": True}


def process(pid):
    path = Path(f"/proc/{pid}")

    def lifetime():
        fields = (path / "stat").read_text().rsplit(")", 1)[1].split()
        if fields[0] == "Z":
            raise RuntimeError("Process has exited")
        return fields[19]

    started = lifetime()
    argv = [a.decode(errors="replace") for a in (path / "cmdline").read_bytes().split(b"\0") if a]
    value = {"pid": pid, "uid": path.stat().st_uid, "startTicks": started,
             "exe": os.readlink(path / "exe"),
             "command": " ".join(argv)}
    if lifetime() != started:
        raise RuntimeError("Process identity changed during observation")
    return value


def verify_process(snapshot):
    current = process(snapshot["pid"])
    if any(current[key] != snapshot[key] for key in ("pid", "uid", "startTicks", "exe", "command")):
        raise RuntimeError("Process exited or changed during observation")


def is_games_gui_command(snapshot):
    if Path(snapshot["exe"]).name == "wootc-games-gui":
        return True
    parts = snapshot.get("command", "").split()
    return len(parts) >= 2 and Path(parts[1]).name == "wootc-games-gui"


def games_gui_processes():
    uid = pwd.getpwnam(USER).pw_uid
    result = []
    for path in Path("/proc").iterdir():
        if not path.name.isdigit():
            continue
        try:
            p = process(int(path.name))
            if p["uid"] == uid and is_games_gui_command(p):
                result.append(p)
        except (OSError, ProcessLookupError, RuntimeError):
            pass
    return result


def games_gui_identity(peer_pid, uid, why=None):
    note = why.append if why is not None else (lambda _reason: None)
    peer = process(peer_pid)
    if peer["uid"] != uid:
        note(f"peer uid {peer['uid']} is not {uid}")
        return None
    if not is_games_gui_command(peer):
        note(f"peer command {peer['command']!r} is not wootc-games-gui")
        return None
    verify_process(peer)
    return peer


def gnome_shell_identity(peer_pid, uid, why=None):
    note = why.append if why is not None else (lambda _reason: None)
    peer = process(peer_pid)
    if peer["uid"] != uid:
        note(f"peer uid {peer['uid']} is not {uid}")
        return None
    if Path(peer["exe"]).name != "gnome-shell":
        note(f"peer exe {peer['exe']} is not gnome-shell")
        return None
    verify_process(peer)
    return peer


def flatpak_app(pid):
    info = configparser.ConfigParser()
    info.read(f"/proc/{pid}/root/.flatpak-info")
    return info.get("Application", "name", fallback="")


def heroic_processes():
    uid = pwd.getpwnam(USER).pw_uid
    found = []
    for path in Path("/proc").iterdir():
        if not path.name.isdigit():
            continue
        try:
            pid = int(path.name)
            p = process(pid)
            if p["uid"] == uid and flatpak_app(pid) == HEROIC_APP:
                found.append(p)
        except (OSError, ProcessLookupError, RuntimeError, configparser.Error):
            pass
    return found


def pkexec_running():
    for path in Path("/proc").iterdir():
        if not path.name.isdigit():
            continue
        try:
            exe = os.readlink(path / "exe")
            if Path(exe).name == "pkexec":
                return True
        except OSError:
            pass
    return False


def system_flatpaks():
    if not shutil.which("flatpak"):
        return []
    return run(["flatpak", "list", "--system", "--app", "--columns=application"]).splitlines()


def heroic_installed():
    if not shutil.which("flatpak"):
        return False
    done = subprocess.run(user_command(["flatpak", "info", HEROIC_APP]),
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20)
    return done.returncode == 0


def tooling():
    try:
        C.CDLL("libatspi.so.0")
        accessibility = True
    except OSError:
        accessibility = False
    home = Path(pwd.getpwnam(USER).pw_dir)
    return {
        "gamesGui": Path(GAMES_GUI_BIN).is_file(),
        "heroicInstalled": heroic_installed(),
        "systemFlatpaks": system_flatpaks(),
        "libatspi": accessibility,
        "gdm": Path("/etc/gdm").is_dir(),
        "bridgeGames": (home / BRIDGE_GAMES_REL).is_file(),
    }


def provision():
    if not shutil.which("flatpak"):
        raise RuntimeError("Guest has no flatpak; Heroic cannot be installed")
    if heroic_installed():
        return {"started": False, "source": "flatpak"}
    remotes = run(["flatpak", "remotes", "--system", "--columns=name"]).splitlines()
    if HEROIC_REMOTE not in remotes:
        raise RuntimeError(f"Guest has no system {HEROIC_REMOTE} remote; Heroic cannot be installed")
    run(["systemd-run", "--no-block", f"--unit={INSTALL_UNIT}", "--property=Type=oneshot",
         "--property=RemainAfterExit=yes",
         "flatpak", "install", "--system", "--noninteractive", "--assumeyes", HEROIC_REMOTE, HEROIC_APP])
    return {"started": True, "unit": INSTALL_UNIT, "remote": HEROIC_REMOTE, "app": HEROIC_APP}


def provisioned():
    state = dict(line.split("=", 1) for line in run([
        "systemctl", "show", INSTALL_UNIT, "-p", "ActiveState", "-p", "SubState", "-p", "Result",
        "-p", "ExecMainStatus"
    ]).splitlines() if "=" in line)
    return {"unit": state, "installed": heroic_installed(),
            "finished": state.get("ActiveState") in ("active", "failed")}


def overview_active():
    out = run(user_command(["gdbus", "call", "--session", "--dest", "org.gnome.Shell", "--object-path",
                            "/org/gnome/Shell", "--method", "org.freedesktop.DBus.Properties.Get",
                            "org.gnome.Shell", "OverviewActive"]))
    return "true" in out


def leave_overview():
    before = overview_active()
    result = {"before": before}
    if before:
        try:
            run(user_command(["gdbus", "call", "--session", "--dest", "org.gnome.Shell", "--object-path",
                              "/org/gnome/Shell", "--method", "org.freedesktop.DBus.Properties.Set",
                              "org.gnome.Shell", "OverviewActive", "<false>"]))
        except subprocess.CalledProcessError as error:
            result["error"] = str(error)
        time.sleep(1)
    result["after"] = overview_active()
    return result


def launch():
    desktop()
    if games_gui_processes():
        raise RuntimeError("An existing wootc-games-gui process would make the proof ambiguous")
    if not Path(GAMES_GUI_BIN).is_file():
        raise RuntimeError(f"Missing {GAMES_GUI_BIN}")
    run(user_command(["gsettings", "set", "org.gnome.desktop.interface", "toolkit-accessibility", "true"]))
    run(user_command(["gsettings", "set", "org.gnome.desktop.input-sources", "sources", "[('xkb', 'us')]"]))
    unit = f"wootc-gui-games-{time.monotonic_ns()}"
    run(user_command(["systemd-run", "--user", "--collect", f"--unit={unit}",
                      "--setenv=GTK_A11Y=atspi", GAMES_GUI_BIN]))
    return {"launched": [GAMES_GUI_BIN], "unit": unit, "desktop": desktop()}


class GError(C.Structure):
    _fields_ = [("domain", C.c_uint), ("code", C.c_int), ("message", C.c_char_p)]


class Accessibility:
    EDITABLE, ENABLED, FOCUSED, SENSITIVE, SHOWING, VISIBLE = 7, 8, 12, 24, 25, 30

    def __init__(self):
        self.lib = C.CDLL("libatspi.so.0")
        self.glib = C.CDLL("libglib-2.0.so.0")
        self.glib.g_free.argtypes = [C.c_void_p]
        self.glib.g_error_free.argtypes = [C.POINTER(GError)]
        self.fn("atspi_init", C.c_int, [])
        self.fn("atspi_set_timeout", None, [C.c_int, C.c_int])
        if self.lib.atspi_init() != 0:
            raise RuntimeError("Accessibility bus could not initialize")
        self.lib.atspi_set_timeout(1000, 1000)
        ptr, err = C.c_void_p, C.POINTER(C.POINTER(GError))
        for name, result, args in [
            ("atspi_get_desktop", ptr, [C.c_int]),
            ("atspi_accessible_get_child_count", C.c_int, [ptr, err]),
            ("atspi_accessible_get_child_at_index", ptr, [ptr, C.c_int, err]),
            ("atspi_accessible_get_name", ptr, [ptr, err]),
            ("atspi_accessible_get_description", ptr, [ptr, err]),
            ("atspi_accessible_get_role_name", ptr, [ptr, err]),
            ("atspi_accessible_get_process_id", C.c_uint, [ptr, err]),
            ("atspi_accessible_get_state_set", ptr, [ptr]),
            ("atspi_state_set_contains", C.c_int, [ptr, C.c_int]),
            ("atspi_accessible_get_text_iface", ptr, [ptr]),
            ("atspi_text_get_text", ptr, [ptr, C.c_int, C.c_int, err]),
            ("atspi_accessible_get_action_iface", ptr, [ptr]),
            ("atspi_action_get_n_actions", C.c_int, [ptr, err]),
            ("atspi_action_get_action_name", ptr, [ptr, C.c_int, err]),
            ("atspi_action_do_action", C.c_int, [ptr, C.c_int, err]),
            ("atspi_accessible_get_component_iface", ptr, [ptr]),
            ("atspi_component_scroll_to", C.c_int, [ptr, C.c_int, err]),
        ]:
            self.fn(name, result, args)

    def fn(self, name, result, args):
        f = getattr(self.lib, name)
        f.restype, f.argtypes = result, args

    def call(self, name, *args):
        error = C.POINTER(GError)()
        value = getattr(self.lib, name)(*args, C.byref(error))
        if error:
            message = error.contents.message.decode(errors="replace")
            self.glib.g_error_free(error)
            raise RuntimeError(message)
        return value

    def string(self, name, *args):
        value = self.call(name, *args)
        if not value:
            return ""
        try:
            return C.string_at(value).decode(errors="replace")
        finally:
            self.glib.g_free(value)

    def _flags(self, node):
        states = self.lib.atspi_accessible_get_state_set(node)
        return {
            key: bool(self.lib.atspi_state_set_contains(states, val))
            for key, val in [
                ("editable", self.EDITABLE),
                ("enabled", self.ENABLED),
                ("focused", self.FOCUSED),
                ("sensitive", self.SENSITIVE),
                ("showing", self.SHOWING),
                ("visible", self.VISIBLE),
            ]
        }

    def _walk(self, root_node, limit, deadline):
        queue = [root_node]
        visited = 0
        while queue and visited < limit and time.monotonic() < deadline:
            node = queue.pop(0)
            visited += 1
            yield node
            try:
                children = min(self.call("atspi_accessible_get_child_count", node), 128)
                for idx in range(children):
                    queue.append(self.call("atspi_accessible_get_child_at_index", node, idx))
            except RuntimeError:
                continue

    def _desktop_apps(self):
        root = self.lib.atspi_get_desktop(0)
        if not root:
            raise RuntimeError("Accessibility desktop absent")
        uid = os.getuid()
        if not uid or uid != pwd.getpwnam(USER).pw_uid:
            raise RuntimeError("Accessibility probe is not the ordinary desktop user")
        apps = min(self.call("atspi_accessible_get_child_count", root), 64)
        return uid, [self.call("atspi_accessible_get_child_at_index", root, i) for i in range(apps)]

    def probe(self):
        uid, apps = self._desktop_apps()
        deadline = time.monotonic() + 15
        gui = None
        polkit = {"showing": False, "focused": False, "editable": False, "pkexecRunning": pkexec_running()}
        rejected = []

        for app in apps:
            try:
                pid = self.call("atspi_accessible_get_process_id", app)
                app_name = self.string("atspi_accessible_get_name", app)
            except RuntimeError:
                continue
            why = []
            try:
                p_gui = games_gui_identity(pid, uid, why)
            except (OSError, ProcessLookupError, RuntimeError) as error:
                p_gui, why = None, why + [f"{type(error).__name__}: {error}"]
            if p_gui:
                windows, buttons, texts = [], [], []
                for node in self._walk(app, 1024, deadline):
                    try:
                        role = self.string("atspi_accessible_get_role_name", node)
                        name = self.string("atspi_accessible_get_name", node)
                        desc = self.string("atspi_accessible_get_description", node)
                        flags = self._flags(node)
                    except RuntimeError:
                        continue
                    if role in ("frame", "window", "dialog", "alert") and flags["showing"] and name:
                        windows.append(name)
                    elif role in BUTTON_ROLES and flags["visible"]:
                        buttons.append({"name": name, "description": desc, **flags})
                    elif flags["showing"]:
                        text_content = ""
                        if role in ("label", "heading", "alert", "dialog"):
                            iface = self.lib.atspi_accessible_get_text_iface(node)
                            if iface:
                                try:
                                    text_content = self.string("atspi_text_get_text", iface, 0, -1)[:2048]
                                except RuntimeError:
                                    text_content = ""
                        if name or desc or text_content:
                            texts.append({"role": role, "name": name, "description": desc,
                                          "text": text_content, "showing": flags["showing"]})
                verify_process(p_gui)
                gui = {"process": p_gui, "windows": windows, "buttons": buttons, "texts": texts}
                continue

            try:
                p_shell = gnome_shell_identity(pid, uid)
            except (OSError, ProcessLookupError, RuntimeError):
                p_shell = None
            if p_shell:
                for node in self._walk(app, 2048, deadline):
                    try:
                        role = self.string("atspi_accessible_get_role_name", node)
                        flags = self._flags(node)
                    except RuntimeError:
                        continue
                    if role == "password text" and flags["showing"] and flags["editable"]:
                        polkit["showing"] = True
                        polkit["editable"] = True
                        polkit["focused"] = polkit["focused"] or flags["focused"]
                verify_process(p_shell)
            else:
                rejected.append({"app": app_name, "pid": pid, "why": why})

        return {"gui": gui, "polkit": polkit, "rejected": rejected[:16]}

    def click(self, target, role="push button"):
        roles = BUTTON_ROLES if role in BUTTON_ROLES else (role,)
        uid, apps = self._desktop_apps()
        deadline = time.monotonic() + 15
        matches = []
        seen_buttons = []
        proc = None

        for app in apps:
            try:
                pid = self.call("atspi_accessible_get_process_id", app)
                p_gui = games_gui_identity(pid, uid)
            except (OSError, ProcessLookupError, RuntimeError):
                continue
            if not p_gui:
                continue
            proc = p_gui
            for node in self._walk(app, 1024, deadline):
                try:
                    n_role = self.string("atspi_accessible_get_role_name", node)
                    name = self.string("atspi_accessible_get_name", node)
                    flags = self._flags(node)
                except RuntimeError:
                    continue
                if n_role in roles and flags["visible"]:
                    seen_buttons.append({"name": name, **flags})
                    # GTK 4 never sets ENABLED; an insensitive button lacks SENSITIVE.
                    if name == target and flags["sensitive"]:
                        matches.append((node, flags))

        if not proc:
            raise RuntimeError("No verified wootc-games-gui application found on AT-SPI desktop")
        showing = [m for m in matches if m[1]["showing"]]
        chosen = showing or matches
        if len(chosen) != 1:
            raise RuntimeError(f"Expected 1 clickable {role!r} named {target!r}, found {len(chosen)}; "
                               f"buttons={seen_buttons}")
        node, _ = chosen[0]
        component = self.lib.atspi_accessible_get_component_iface(node)
        if component:
            try:
                self.call("atspi_component_scroll_to", component, 0)
            except RuntimeError:
                pass
        action = self.lib.atspi_accessible_get_action_iface(node)
        if not action:
            raise RuntimeError(f"Button {target!r} has no AtspiAction interface")
        n_actions = self.call("atspi_action_get_n_actions", action)
        if n_actions < 1:
            raise RuntimeError(f"Button {target!r} exposes 0 actions")
        action_name = self.string("atspi_action_get_action_name", action, 0)
        ok = self.call("atspi_action_do_action", action, 0)
        if not ok:
            raise RuntimeError(f"AtspiAction.do_action(0) returned False for {target!r}")
        verify_process(proc)
        return {"clicked": target, "action": action_name, "process": proc}


def find_game_id(games_dir, title):
    if not games_dir.is_dir():
        return None
    entries = sorted(p.name for p in games_dir.iterdir() if p.is_dir() and not p.is_symlink())
    for name in entries:
        state_file = games_dir / name / "state.json"
        try:
            data = json.loads(state_file.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("title") == title:
                return name
        except (OSError, ValueError):
            pass
    return entries[0] if len(entries) == 1 else None


def state(title="Wootc Quest"):
    home = Path(os.path.realpath(pwd.getpwnam(USER).pw_dir))
    games_dir = home / GAMES_STORE_REL
    games_exists = os.path.lexists(games_dir)
    entries = sorted(p.name for p in games_dir.iterdir()) if games_dir.is_dir() else []
    game_id = find_game_id(games_dir, title)
    state_json = None
    native_exists = False
    native_files = []
    prefix_saves = {}
    if game_id:
        game_root = games_dir / game_id
        try:
            state_json = json.loads((game_root / "state.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            state_json = None
        native_dir = game_root / "native"
        native_exists = native_dir.is_dir() and not native_dir.is_symlink()
        if native_exists:
            native_files = sorted(
                str(p.relative_to(native_dir)) for p in native_dir.rglob("*") if p.is_file() and not p.is_symlink()
            )
        prefix_user = game_root / "prefix" / "drive_c" / "users" / USER
        if prefix_user.is_dir():
            for p in sorted(prefix_user.rglob("*")):
                if p.is_file() and not p.is_symlink():
                    rel = str(p.relative_to(prefix_user))
                    data = p.read_bytes()
                    prefix_saves[rel] = {
                        "size": len(data),
                        "text": data[:1024].decode("utf-8", errors="replace"),
                    }

    sideload = None
    sideload_path = home / SIDELOAD_REL
    if sideload_path.is_file():
        try:
            sideload = json.loads(sideload_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            sideload = None

    # What the inventory recorded: tells a missing save folder from a failed copy.
    save_folders, unreadable = None, None
    try:
        record = json.loads((home / BRIDGE_GAMES_REL).read_text(encoding="utf-8"))
        save_folders = [f.get("windowsPath") for f in record.get("saveFolders") or []][:50]
        unreadable = (record.get("unreadable") or [])[:5]
    except (OSError, ValueError, AttributeError):
        pass

    overlay_service = dict(line.split("=", 1) for line in run([
        "systemctl", "show", GAMES_OVERLAY_SERVICE, "-p", "ActiveState", "-p", "SubState",
        "-p", "Result", "-p", "ExecMainStatus"
    ]).splitlines() if "=" in line)

    overlay_mounts = {}
    mount_res = run_result(["findmnt", "-rn", "-o", "TARGET,FSTYPE"], timeout=30)
    if mount_res["returncode"] != 0:
        raise RuntimeError(f"findmnt exited {mount_res['returncode']}: {mount_res['stderr'].strip()}")
    prefix_str = str(games_dir) + "/"
    for line in mount_res["stdout"].splitlines():
        if " " not in line:
            continue
        target, fstype = line.rsplit(" ", 1)
        if target.startswith(prefix_str):
            overlay_mounts[target] = fstype

    heroic_override = ""
    if shutil.which("flatpak"):
        res = run_result(user_command(["flatpak", "override", "--user", "--show", HEROIC_APP]), timeout=20)
        if res["returncode"] == 0:
            heroic_override = res["stdout"]

    return {
        "gamesDirExists": games_exists,
        "gamesEntries": entries,
        "gameId": game_id,
        "stateJson": state_json,
        "nativeDirExists": native_exists,
        "nativeFiles": native_files,
        "sideload": sideload,
        "overlayService": overlay_service,
        "overlayMounts": overlay_mounts,
        "heroicOverride": heroic_override,
        "prefixSaves": prefix_saves,
        "saveFolders": save_folders,
        "inventoryUnreadable": unreadable,
    }


def heroic_sandbox(game_dir, prefix_dir, save_rel, marker_rel, marker_text):
    home = Path(os.path.realpath(pwd.getpwnam(USER).pw_dir))
    games_dir = Path(os.path.realpath(home / GAMES_STORE_REL))
    g_real = Path(os.path.realpath(game_dir))
    p_real = Path(os.path.realpath(prefix_dir))
    if not g_real.is_relative_to(games_dir) or not p_real.is_relative_to(games_dir):
        raise RuntimeError("Sandbox check paths must reside inside the user's games store")
    script = (
        'set -e; '
        'test -r "$1/quest.conf" || { echo "unreadable: $1/quest.conf" >&2; exit 1; }; '
        'test -r "$1/DOSBOX/dosbox.exe" || { echo "unreadable: $1/DOSBOX/dosbox.exe" >&2; exit 1; }; '
        'echo "GAME_READ=ok"; '
        'test -r "$2/$3" || { echo "unreadable: $2/$3" >&2; exit 1; }; '
        'printf "SAVE_READ=%s\\n" "$(cat "$2/$3")"; '
        'mkdir -p "$(dirname "$2/$4")"; '
        'printf "%s\\n" "$5" > "$2/$4"; '
        'printf "MARKER_WRITE=%s\\n" "$(cat "$2/$4")"'
    )
    return run_result(user_command([
        "flatpak", "run", "--command=/bin/sh", HEROIC_APP, "-c", script, "sh",
        str(g_real), str(p_real), save_rel, marker_rel, marker_text
    ]), timeout=120)


def windows_save(save_rel, marker_rel, windows_user=USER):
    win_user = windows_user or USER
    for view in ("/run/wootc/bitlk-tmp", "/run/wootc/host"):
        profile = Path(view) / "Users" / win_user
        if not profile.is_dir():
            continue
        save_path = profile / save_rel
        marker_path = profile / marker_rel
        if save_path.is_file() or (profile / "Documents").is_dir():
            return {
                "view": view,
                "savePresent": save_path.is_file(),
                "saveText": save_path.read_text(encoding="utf-8", errors="replace") if save_path.is_file() else "",
                "markerPresent": marker_path.exists(),
            }
    return {"view": None, "savePresent": False, "saveText": "", "markerPresent": False}


def go_native_check():
    return run_result([GO_NATIVE_BIN, "check"], timeout=300)


def heroic_probe():
    procs = heroic_processes()
    ps_res = run_result(user_command(["flatpak", "ps", "--columns=application,pid"]), timeout=20)
    return {
        "started": bool(procs),
        "processes": procs,
        "flatpakPs": ps_res["stdout"].splitlines() if ps_res["returncode"] == 0 else [],
    }


def heroic_stop():
    if shutil.which("flatpak"):
        subprocess.run(user_command(["flatpak", "kill", HEROIC_APP]),
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20)
    return {"stopped": True, "remaining": heroic_processes()}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=[
        "tooling", "provision", "provisioned", "prepare", "desktop",
        "launch", "leave-overview", "probe", "click", "state",
        "heroic-sandbox", "windows-save", "go-native-check",
        "heroic-probe", "heroic-stop", "closed",
    ])
    parser.add_argument("--title", default="Wootc Quest")
    parser.add_argument("--target", default="")
    parser.add_argument("--role", default="push button")
    parser.add_argument("--game-dir", default="")
    parser.add_argument("--prefix-dir", default="")
    parser.add_argument("--save-rel", default="Documents/My Games/Wootc Quest/save01.sav")
    parser.add_argument("--marker-rel", default="")
    parser.add_argument("--marker-text", default="")
    parser.add_argument("--windows-user", default=USER)
    args = parser.parse_args()
    actions = {
        "tooling": tooling,
        "provision": provision,
        "provisioned": provisioned,
        "prepare": prepare,
        "desktop": desktop,
        "launch": launch,
        "leave-overview": leave_overview,
        "probe": lambda: Accessibility().probe(),
        "click": lambda: Accessibility().click(args.target, args.role),
        "state": lambda: state(args.title),
        "heroic-sandbox": lambda: heroic_sandbox(
            args.game_dir, args.prefix_dir, args.save_rel, args.marker_rel, args.marker_text),
        "windows-save": lambda: windows_save(args.save_rel, args.marker_rel, args.windows_user),
        "go-native-check": go_native_check,
        "heroic-probe": heroic_probe,
        "heroic-stop": heroic_stop,
        "closed": lambda: {"processes": games_gui_processes()},
    }
    print(json.dumps(actions[args.action]()))


if __name__ == "__main__":
    main()
