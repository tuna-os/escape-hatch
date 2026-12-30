#!/usr/bin/env python3
"""Gate Your Games Case A on an ordinary user's real GUI, polkit, Heroic sandbox, reboot remount and Copy to Linux."""
import argparse
import configparser
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time

GAME_TITLE = "Wootc Quest"
SAVE_REL = "Documents/My Games/Wootc Quest/save01.sav"
GAMES_FOLDER = "~/.local/share/wootc/games"


def password_keys(password):
    """Map a fixture password to QEMU monitor sendkey names (US XKB layout)."""
    if not password:
        raise RuntimeError("Polkit password cannot be empty")
    keys = []
    for ch in password:
        if "a" <= ch <= "z" or "0" <= ch <= "9":
            keys.append(ch)
        elif "A" <= ch <= "Z":
            keys.append(f"shift-{ch.lower()}")
        elif ch == "-":
            keys.append("minus")
        elif ch == "_":
            keys.append("shift-minus")
        elif ch == ".":
            keys.append("dot")
        elif ch == "!":
            keys.append("shift-1")
        else:
            raise RuntimeError(f"Unsupported character in polkit password: {ch!r}")
    return keys


def has_games_override(override_text):
    """True if flatpak override --user --show gives writable access to ~/.local/share/wootc/games."""
    if not override_text:
        return False
    parser = configparser.RawConfigParser(strict=False, delimiters=("=",), comment_prefixes=("#",))
    try:
        parser.read_string(override_text)
    except configparser.Error:
        return False
    entries = parser.get("Context", "filesystems", fallback="").split(";")
    accepted = ("~/.local/share/wootc/games", "/home/wootc/.local/share/wootc/games",
                "/var/home/wootc/.local/share/wootc/games")
    writable = []
    for entry in entries:
        item = entry.strip()
        if not item:
            continue
        path, _colon, mode = item.removeprefix("!").partition(":")
        if path.rstrip("/") in accepted:
            writable.append(not item.startswith("!") and mode in ("", "rw", "create"))
    return bool(writable) and all(writable)


def has_button(probe_data, name):
    """True if a visible, sensitive button has this name. GTK 4 never sets the AT-SPI ENABLED state."""
    gui = probe_data.get("gui") or {}
    return any(btn.get("name") == name and btn.get("visible") and btn.get("sensitive")
               for btn in gui.get("buttons") or [])


def one_line(value):
    return " ".join(str(value).split())


def timeout_detail(last, limit=1200):
    """Bounded text for a wait that timed out; observations.jsonl keeps the whole value."""
    if isinstance(last, str):
        # A transport error is often a traceback: the cause is at its end.
        return one_line(last)[-limit:]
    if isinstance(last, dict) and "polkit" in last:
        gui = last.get("gui") or {}
        last = {"buttons": [{key: b.get(key) for key in ("name", "enabled", "sensitive")}
                            for b in gui.get("buttons") or [] if b.get("visible")],
                "windows": gui.get("windows"), "polkit": last.get("polkit"),
                "rejected": last.get("rejected")}
    return one_line(last)[:limit]


class Proof:
    def __init__(self, transport, run_id, password, evidence, pause=time.sleep, clock=time.monotonic,
                 windows_user="wootc"):
        self.transport = transport
        self.run_id = run_id
        self.password = password
        self.evidence = evidence
        self.pause = pause
        self.clock = clock
        self.windows_user = windows_user or "wootc"
        self.heroic_installed = False
        self.heroic_source = None
        self.save_text = f"wootc-quest-save {run_id}\n"
        self.marker_rel = f"Documents/My Games/Wootc Quest/linux-save-{run_id.lower()}.sav"
        self.marker_text = f"wootc-linux-save-{run_id.lower()}"

    def record(self, stage, value):
        with self.evidence.open("a", encoding="utf-8") as output:
            output.write(json.dumps({"stage": stage, "observed": value}) + "\n")

    def wait(self, stage, action, predicate, seconds=60, **kwargs):
        deadline = self.clock() + seconds
        last = None
        while self.clock() < deadline:
            try:
                last = self.transport.observe(action, **kwargs)
                if predicate(last):
                    self.record(stage, last)
                    return last
            except (RuntimeError, ValueError, subprocess.TimeoutExpired) as error:
                last = str(error)
            self.pause(1)
        self.record(stage + "-failed", last)
        if action == "probe":
            try:
                self.transport.screenshot(stage + "-failed")
            except Exception as error:  # Evidence only: the wait's own failure is raised below.
                self.record("failure-screenshot-error", str(error))
        raise RuntimeError(f"{stage}: required observation absent: {timeout_detail(last)}")

    def install_heroic(self):
        self.record("fixture-heroic-install", self.transport.observe("provision"))
        done = self.wait("fixture-heroic-finished", "provisioned", lambda v: v.get("finished"), 1200)
        tools = self.transport.observe("tooling")
        self.record("actual-guest-tooling-after-install", tools)
        if (not done.get("installed") or done.get("unit", {}).get("Result") != "success"
                or not tools.get("heroicInstalled")):
            raise RuntimeError(f"Fixture could not install Heroic Flatpak: {done.get('unit')}")
        self.heroic_installed = True
        return tools

    def launch_gui(self, stage, button_name):
        self.record(stage + "-launch", self.transport.observe("launch"))
        self.record(stage + "-overview", self.transport.observe("leave-overview"))
        observed = self.wait(
            stage, "probe",
            lambda v: bool(v.get("gui")) and has_button(v, button_name),
            seconds=60,
        )
        proc = observed["gui"]["process"]
        if not proc.get("uid"):
            raise RuntimeError("Your Games was not opened by the ordinary desktop user")
        self.transport.screenshot(stage)
        return observed

    def close_gui(self, stage):
        self.record(stage + "-overview", self.transport.observe("leave-overview"))
        self.transport.keys(["alt-f4"])
        self.wait(stage, "closed", lambda v: not v.get("processes"), seconds=30)
        self.transport.screenshot(stage)

    def _find_entry(self, st):
        sideload = st.get("sideload") or {}
        for entry in sideload.get("entries") or []:
            if entry.get("title") == GAME_TITLE:
                return entry
        return None

    def _check_saves(self, st, *, expect_marker):
        saves = st.get("prefixSaves") or {}
        orig = saves.get(SAVE_REL)
        if not orig or orig.get("text", "").replace("\r\n", "\n") != self.save_text:
            # The reasons come first: run-e2e.sh cuts a long failure line.
            state = st.get("stateJson") or {}
            folders = st.get("saveFolders")
            named = [f for f in folders or [] if GAME_TITLE.casefold() in str(f).casefold()]
            count = "unknown" if folders is None else len(folders)
            raise RuntimeError(
                f"Copied Windows save {SAVE_REL} missing or differs in prefix; "
                f"prepare copied {state.get('saves')}, skipped {state.get('savesSkipped')}; "
                f"inventory save folders: {count}, for this game: {named[:3]}, "
                f"unreadable: {(st.get('inventoryUnreadable') or [])[:2]}; prefix files: {saves}")
        if expect_marker:
            marker = saves.get(self.marker_rel)
            if not marker or self.marker_text not in marker.get("text", ""):
                raise RuntimeError(f"Linux save marker {self.marker_rel} missing or changed in prefix: {saves}")

    def _check_windows_unchanged(self, stage):
        ws = self.transport.observe("windows-save", save_rel=SAVE_REL, marker_rel=self.marker_rel,
                                    windows_user=self.windows_user)
        self.record(stage, ws)
        if not ws.get("savePresent") or ws.get("saveText", "").replace("\r\n", "\n") != self.save_text:
            raise RuntimeError(f"Windows save {SAVE_REL} missing or altered: {ws}")
        if ws.get("markerPresent"):
            raise RuntimeError(f"Linux save marker {self.marker_rel} leaked onto Windows drive: {ws}")

    def _run_first_boot(self):
        before = self.transport.observe("state", title=GAME_TITLE)
        self.record("state-before-first-boot", before)
        if before.get("gamesDirExists") or before.get("gamesEntries") or before.get("sideload") is not None:
            raise RuntimeError(f"Guest already has prepared games before GUI proof: {before}")

        self.launch_gui("initial", f"Prepare {GAME_TITLE}")

        # 2a (cancel): click Prepare -> confirm -> cancel real pkexec polkit prompt.
        self.record("prepare-cancel-row-click", self.transport.observe("click", target=f"Prepare {GAME_TITLE}"))
        self.wait("prepare-confirm-dialog", "probe",
                  lambda v: has_button(v, "Prepare") and has_button(v, "Cancel"), 30)
        self.transport.screenshot("prepare-confirm")
        self.record("prepare-cancel-confirm-click", self.transport.observe("click", target="Prepare"))
        self.wait("prepare-polkit-cancel-prompt", "probe",
                  lambda v: (v.get("polkit") or {}).get("showing"), 30)
        self.transport.screenshot("prepare-polkit-cancel")
        self.transport.keys(["esc"])
        self.wait("prepare-polkit-cancelled", "probe",
                  lambda v: not (v.get("polkit") or {}).get("showing")
                  and has_button(v, f"Prepare {GAME_TITLE}"), 30)
        self.transport.screenshot("prepare-cancelled")

        after_cancel = self.transport.observe("state", title=GAME_TITLE)
        self.record("state-after-prepare-cancel", after_cancel)
        if (after_cancel.get("gamesDirExists") or after_cancel.get("gamesEntries")
                or after_cancel.get("sideload") is not None or after_cancel.get("overlayMounts")):
            raise RuntimeError(f"Cancelled pkexec prompt modified games state: {after_cancel}")

        # 2a (accept): click Prepare -> confirm -> type wootc password in real polkit prompt.
        self.record("prepare-accept-row-click", self.transport.observe("click", target=f"Prepare {GAME_TITLE}"))
        self.wait("prepare-accept-confirm", "probe",
                  lambda v: has_button(v, "Prepare") and has_button(v, "Cancel"), 30)
        self.record("prepare-accept-confirm-click", self.transport.observe("click", target="Prepare"))
        self.wait("prepare-polkit-accept-prompt", "probe",
                  lambda v: (v.get("polkit") or {}).get("showing") and (v.get("polkit") or {}).get("focused"), 30)
        self.transport.screenshot("prepare-polkit-accept")
        self.transport.keys(password_keys(self.password) + ["ret"])
        self.wait("prepared-ui", "probe",
                  lambda v: not (v.get("polkit") or {}).get("showing")
                  and has_button(v, "Allow Access to the prepared games for Heroic")
                  and has_button(v, "Copy the prepared games to Linux")
                  and has_button(v, "Open Heroic to sign in to GOG"), 120)
        self.transport.screenshot("prepared")

        prepared = self.transport.observe("state", title=GAME_TITLE)
        self.record("state-after-prepare", prepared)
        game_id = prepared.get("gameId")
        if not prepared.get("gamesDirExists") or not game_id:
            raise RuntimeError(f"Prepare did not create games/<id> directory: {prepared}")
        if (prepared.get("stateJson") or {}).get("status") != "ready" or prepared.get("nativeDirExists"):
            raise RuntimeError(f"Prepared state.json unexpected: {prepared.get('stateJson')}")
        entry = self._find_entry(prepared)
        if (not entry or not entry.get("gameFolder", "").endswith(f"/{game_id}/merged")
                or not entry.get("winePrefix", "").endswith(f"/{game_id}/prefix")):
            raise RuntimeError(f"heroic-sideload.json missing prepared merged/ entry: {prepared.get('sideload')}")
        mounts = prepared.get("overlayMounts") or {}
        if mounts.get(entry["gameFolder"]) != "overlay":
            raise RuntimeError(f"Prepared gameFolder {entry['gameFolder']!r} is not mounted as overlay: {mounts}")
        self._check_saves(prepared, expect_marker=False)

        # 2b: Allow Access (cancel + confirm).
        self.record("allow-cancel-row-click",
                    self.transport.observe("click", target="Allow Access to the prepared games for Heroic"))
        self.wait("allow-confirm-dialog", "probe",
                  lambda v: has_button(v, "Allow Access") and has_button(v, "Cancel"), 30)
        self.transport.screenshot("allow-access-confirm")
        self.record("allow-cancel-click", self.transport.observe("click", target="Cancel"))
        self.wait("allow-cancelled", "probe",
                  lambda v: not has_button(v, "Cancel")
                  and has_button(v, "Allow Access to the prepared games for Heroic"), 30)
        after_allow_cancel = self.transport.observe("state", title=GAME_TITLE)
        self.record("state-after-allow-cancel", after_allow_cancel)
        if has_games_override(after_allow_cancel.get("heroicOverride", "")):
            raise RuntimeError("Cancelling Allow Access granted Heroic override")

        self.record("allow-confirm-row-click",
                    self.transport.observe("click", target="Allow Access to the prepared games for Heroic"))
        self.wait("allow-accept-dialog", "probe",
                  lambda v: has_button(v, "Allow Access") and has_button(v, "Cancel"), 30)
        self.record("allow-accept-click", self.transport.observe("click", target="Allow Access"))
        self.wait("heroic-allowed-ui", "probe",
                  lambda v: bool(v.get("gui"))
                  and not has_button(v, "Allow Access to the prepared games for Heroic")
                  and not has_button(v, "Allow Access")
                  and has_button(v, "Copy the prepared games to Linux"), 60)
        self.transport.screenshot("heroic-allowed")

        after_allow = self.transport.observe("state", title=GAME_TITLE)
        self.record("state-after-allow", after_allow)
        if not has_games_override(after_allow.get("heroicOverride", "")):
            raise RuntimeError(f"flatpak override --user --show missing {GAMES_FOLDER}: {after_allow.get('heroicOverride')!r}")

        # 2b: Verify inside real Heroic Flatpak sandbox + write Linux save marker.
        prefix_user = f"{entry['winePrefix'].rstrip('/')}/drive_c/users/wootc"
        sandbox = self.transport.observe(
            "heroic-sandbox",
            game_dir=entry["gameFolder"],
            prefix_dir=prefix_user,
            save_rel=SAVE_REL,
            marker_rel=self.marker_rel,
            marker_text=self.marker_text,
        )
        self.record("heroic-sandbox", sandbox)
        out = sandbox.get("stdout", "")
        if (sandbox.get("returncode") != 0 or "GAME_READ=ok" not in out
                or f"SAVE_READ={self.save_text.strip()}" not in out
                or f"MARKER_WRITE={self.marker_text}" not in out):
            raise RuntimeError(f"Heroic Flatpak sandbox could not read/write prepared folders: {sandbox}")

        after_marker = self.transport.observe("state", title=GAME_TITLE)
        self.record("state-after-marker", after_marker)
        self._check_saves(after_marker, expect_marker=True)
        self._check_windows_unchanged("windows-save-first-boot")

        # 2d: Heroic launch probe (do not fake a game start without Wine/Proton or GPU).
        self.record("open-heroic-click", self.transport.observe("click", target="Open Heroic to sign in to GOG"))
        heroic_probe = {"started": False, "processes": []}
        deadline = self.clock() + 20
        while self.clock() < deadline:
            heroic_probe = self.transport.observe("heroic-probe")
            if heroic_probe.get("started"):
                self.pause(3)
                heroic_probe = self.transport.observe("heroic-probe")
                break
            self.pause(2)
        self.record("heroic-probe", heroic_probe)
        self.transport.screenshot("heroic-probe")
        self.record("heroic-stop", self.transport.observe("heroic-stop"))

        post_heroic = self.wait("heroic-post-probe", "probe", lambda v: bool(v.get("gui")), 30)
        if has_button(post_heroic, "OK"):
            self.record("heroic-error-ok-click", self.transport.observe("click", target="OK"))
            self.wait("heroic-error-dismissed", "probe",
                      lambda v: bool(v.get("gui")) and not has_button(v, "OK"), 30)

        self.close_gui("first-boot-closed")
        return {
            "phase": "first-boot",
            "gameId": game_id,
            "markerRel": self.marker_rel,
            "markerText": self.marker_text,
            "heroicSource": self.heroic_source,
            "heroicProbe": heroic_probe,
            "guiGamesProof": True,
        }

    def _run_copy(self):
        # 2c: Verify wootc-games-overlay.service remounted the game and save marker survived reboot.
        remounted = self.wait(
            "second-boot-remount", "state",
            lambda st: (st.get("overlayService") or {}).get("ActiveState") == "active"
            and bool(st.get("overlayMounts")),
            seconds=90, title=GAME_TITLE,
        )
        game_id = remounted.get("gameId")
        entry = self._find_entry(remounted)
        if not game_id or not entry:
            raise RuntimeError(f"Adopted game missing after reboot: {remounted}")
        if (remounted.get("overlayMounts") or {}).get(entry["gameFolder"]) != "overlay":
            raise RuntimeError(f"Overlay mount missing after reboot: {remounted.get('overlayMounts')}")
        self._check_saves(remounted, expect_marker=True)

        gate_before = self.transport.observe("go-native-check")
        self.record("go-native-before-copy", gate_before)
        if gate_before.get("returncode") == 0 or f"({game_id})" not in gate_before.get("stdout", ""):
            raise RuntimeError(f"wootc-go-native check did not block on {game_id} before Copy to Linux: {gate_before}")

        self.launch_gui("second-boot-initial", "Copy the prepared games to Linux")

        self.record("copy-row-click", self.transport.observe("click", target="Copy the prepared games to Linux"))
        self.wait("copy-confirm-dialog", "probe",
                  lambda v: has_button(v, "Copy to Linux") and has_button(v, "Cancel"), 30)
        self.transport.screenshot("copy-confirm")
        self.record("copy-confirm-click", self.transport.observe("click", target="Copy to Linux"))
        self.wait("copy-polkit-prompt", "probe",
                  lambda v: (v.get("polkit") or {}).get("showing") and (v.get("polkit") or {}).get("focused"), 30)
        self.transport.screenshot("copy-polkit-accept")
        self.transport.keys(password_keys(self.password) + ["ret"])

        self.wait("copied-dialog", "probe",
                  lambda v: not (v.get("polkit") or {}).get("showing")
                  and has_button(v, "OK"), 180)
        self.transport.screenshot("copied-dialog")
        self.record("copied-ok-click", self.transport.observe("click", target="OK"))
        self.wait("copied-dialog-closed", "probe",
                  lambda v: bool(v.get("gui")) and not has_button(v, "OK"), 30)
        self.transport.screenshot("copied-done")

        after_copy = self.transport.observe("state", title=GAME_TITLE)
        self.record("state-after-copy", after_copy)
        state_json = after_copy.get("stateJson") or {}
        if (not after_copy.get("nativeDirExists")
                or not isinstance(state_json.get("nativeAt"), int)
                or state_json.get("nativeAt", 0) <= 0
                or not str(state_json.get("nativePath", "")).endswith(f"/{game_id}/native")):
            raise RuntimeError(f"native/ directory or state.json invalid after Copy to Linux: {after_copy}")
        native_files = set(after_copy.get("nativeFiles") or [])
        if "DOSBOX/dosbox.exe" not in native_files or "quest.conf" not in native_files:
            raise RuntimeError(f"Copied game files missing in native/: {sorted(native_files)}")
        copied_entry = self._find_entry(after_copy)
        if not copied_entry or not copied_entry.get("gameFolder", "").endswith(f"/{game_id}/native"):
            raise RuntimeError(f"heroic-sideload.json does not point to native/: {after_copy.get('sideload')}")
        self._check_saves(after_copy, expect_marker=True)

        gate_after = self.transport.observe("go-native-check")
        self.record("go-native-after-copy", gate_after)
        if gate_after.get("returncode") != 0 or f"({game_id})" in gate_after.get("stdout", ""):
            raise RuntimeError(f"wootc-go-native check still blocked or failed after Copy to Linux: {gate_after}")

        self._check_windows_unchanged("windows-save-second-boot")
        self.close_gui("second-boot-closed")
        return {
            "phase": "copy",
            "gameId": game_id,
            "nativePath": state_json["nativePath"],
            "markerIntact": True,
            "goNativePassed": True,
            "guiGamesProof": True,
        }

    def run(self, phase):
        tools = self.transport.observe("tooling")
        self.record("actual-guest-tooling", tools)
        for key, label in (("gamesGui", "wootc-games-gui"), ("libatspi", "libatspi"),
                           ("gdm", "GDM"), ("bridgeGames", "bridge-games.json")):
            if not tools.get(key):
                raise RuntimeError(f"Guest lacks {label}; Your Games GUI gate dependency missing")
        if not tools.get("heroicInstalled"):
            if phase != "first-boot":
                raise RuntimeError("Guest lacks installed Heroic Flatpak after reboot")
            tools = self.install_heroic()
        self.heroic_source = "fixture-flatpak" if self.heroic_installed else "flatpak"

        self.record("prepare", self.transport.observe("prepare"))
        self.wait("ordinary-user-desktop", "desktop",
                  lambda v: v.get("Active") == "yes" and v.get("Type") in ("x11", "wayland")
                  and v.get("Name") == "wootc" and v.get("uid", 0) > 0, 120)

        if phase == "first-boot":
            return self._run_first_boot()
        if phase == "copy":
            return self._run_copy()
        raise RuntimeError(f"Unsupported phase {phase!r}")


class Transport:
    def __init__(self, runtime, container, run_id, output):
        self.runtime = runtime
        self.container = container
        self.run_id = run_id
        self.output = output
        self.guest = "/run/wootc-e2e-gui-games.py"

    def command(self, args, seconds=45):
        result = subprocess.run(args, text=True, capture_output=True, timeout=seconds)
        if result.returncode:
            raise RuntimeError(f"command exited {result.returncode}: {result.stderr.strip()}")
        return result.stdout

    def qga(self, *args, timeout=120):
        return self.command(
            [self.runtime, "exec", self.container, "python3", "/tmp/qga.py",
             "--exec-timeout", str(timeout), *args],
            seconds=timeout + 30,
        )

    def stage(self):
        identity = self.qga("exec", "/usr/bin/uname", "-s").strip()
        if identity != "Linux":
            raise RuntimeError("GUI Games gate requires positive Linux identity")
        source = Path(__file__).with_name("gui-games-guest.py")
        local = "/tmp/wootc-e2e-gui-games.py"
        self.command([self.runtime, "cp", str(source), f"{self.container}:{local}"])
        self.qga("write", local, self.guest)
        self.qga("exec", "/bin/chmod", "0644", self.guest)

    def observe(self, action, **kwargs):
        args = ["/usr/bin/python3", self.guest, action]
        for key, value in kwargs.items():
            args.extend([f"--{key.replace('_', '-')}", str(value)])
        if action in ("probe", "click"):
            args = ["/usr/sbin/runuser", "-u", "wootc", "--", "/bin/sh", "-c",
                    'u=$(id -u); exec env "XDG_RUNTIME_DIR=/run/user/$u" "DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/$u/bus" "$@"',
                    "sh", *args]
        timeout = {"heroic-sandbox": 150, "go-native-check": 330}.get(action, 120)
        return json.loads(self.qga("exec", *args, timeout=timeout))

    def hmp(self, commands):
        code = ('import socket,time,json,sys; s=socket.socket(socket.AF_UNIX); s.settimeout(3); '
                's.connect("/run/shm/monitor.sock"); time.sleep(.2); s.recv(4096); '
                '\nfor command in json.loads(sys.argv[1]):\n'
                ' s.sendall((command+"\\n").encode()); time.sleep(.1); response=s.recv(4096).decode(errors="replace")\n'
                ' if "error" in response.lower() or "unknown command" in response.lower(): raise RuntimeError(response)\n'
                's.close()')
        self.command([self.runtime, "exec", self.container, "python3", "-c", code, json.dumps(commands)])

    def keys(self, keys):
        if any(not re.fullmatch(r"[a-z0-9-]+", key) for key in keys):
            raise RuntimeError("Unsupported proof keyboard input")
        self.hmp([f"sendkey {key} 40" for key in keys])

    def screenshot(self, stage):
        remote = f"/run/shm/wootc-games-{stage}.ppm"
        self.command([self.runtime, "exec", self.container, "python3", "-c",
                      "import os,sys; p=sys.argv[1]; os.path.exists(p) and os.unlink(p)", remote])
        self.hmp([f"screendump {remote}"])
        self.command([self.runtime, "cp", f"{self.container}:{remote}", str(self.output / f"{stage}.ppm")])
        self.convert_to_png(self.output / f"{stage}.ppm")

    def convert_to_png(self, ppm):
        """Shrink a capture when the host has ffmpeg; keep the PPM otherwise. Never fails the gate."""
        if not shutil.which("ffmpeg"):
            return
        png = ppm.with_suffix(".png")
        try:
            done = subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(ppm), str(png)],
                                  stdin=subprocess.DEVNULL, capture_output=True, timeout=60)
            if done.returncode == 0 and png.is_file():
                ppm.unlink()
            else:
                png.unlink(missing_ok=True)
        except (OSError, subprocess.SubprocessError) as error:
            print(f"GUI Games screenshot kept as PPM: {error}", file=sys.stderr)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("phase", choices=["first-boot", "copy"])
    parser.add_argument("--runtime", default=os.environ.get("WOOTC_CONTAINER_RUNTIME", "podman"))
    parser.add_argument("--container", default="wootc-e2e-windows")
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--password-env", default="WOOTC_E2E_GUI_GAMES_PASSWORD")
    parser.add_argument("--windows-user", default="wootc")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if not re.fullmatch(r"[a-zA-Z0-9-]+", args.run_id):
        raise RuntimeError("Unsupported run identifier")
    password = os.environ.get(args.password_env, "")
    if not password:
        raise RuntimeError(f"Missing polkit password in environment variable {args.password_env}")
    args.output.mkdir(parents=True, exist_ok=True)
    transport = Transport(args.runtime, args.container, args.run_id, args.output)
    proof = Proof(transport, args.run_id, password, args.output / "observations.jsonl",
                  windows_user=args.windows_user)
    try:
        transport.stage()
        summary = proof.run(args.phase)
    except Exception as error:
        proof.record("gate-failed", str(error))
        try:
            transport.screenshot("failure")
        except Exception as capture_error:
            proof.record("failure-screenshot-error", str(capture_error))
        raise
    print(json.dumps(summary))


if __name__ == "__main__":
    try:
        main()
    except Exception as failure:
        print(f"GUI Games proof failed: {one_line(failure)}", file=sys.stderr)
        sys.exit(1)
