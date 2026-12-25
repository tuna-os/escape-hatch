#!/usr/bin/env python3
"""Controls for the E2E migration checker (tests/e2e/migration-check.py).

The checker decides the gate's migration verdicts, so each comparison must go
red on the regression it exists for: changed bytes, a reset timestamp, a file
owned by the wrong account, a Wi-Fi passphrase that did not survive, an
enterprise network that was imported anyway.
"""
import base64
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import pwd
import re
import shutil
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("migration_check", ROOT / "tests/e2e/migration-check.py")
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)
games_spec = importlib.util.spec_from_file_location("wootc_games", ROOT / "payload/migration/lib/wootc_games.py")
games = importlib.util.module_from_spec(games_spec)
games_spec.loader.exec_module(games)
overlay_spec = importlib.util.spec_from_file_location(
    "wootc_games_overlay", ROOT / "payload/migration/lib/wootc_games_overlay.py")
overlay = importlib.util.module_from_spec(overlay_spec)
overlay_spec.loader.exec_module(overlay)


def results(function, *args):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        function(*args)
    return [line.split("\t")[1:] for line in out.getvalue().splitlines() if line.startswith("RESULT\t")]


class Manifest(unittest.TestCase):
    def test_header_rows_and_repeated_keys(self):
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".tsv", delete=False) as stream:
            stream.write("#schema=1\n#runId=r1\n#wifi=a\n#wifi=b\n"
                         "file\tDocuments/wootc-e2e-corpus/R\u00e9sum\u00e9 \U0001F41F.txt\t3\tabc\t1552576166\n")
        try:
            header, raw, rows = check.read_manifest(stream.name)
        finally:
            os.unlink(stream.name)
        self.assertEqual(header["runId"], "r1")
        self.assertEqual(raw["wifi"], ["a", "b"])
        self.assertEqual(rows[0]["path"], "Documents/wootc-e2e-corpus/R\u00e9sum\u00e9 \U0001F41F.txt")
        self.assertEqual((rows[0]["size"], rows[0]["mtime"]), (3, 1552576166))


class Files(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp()
        me = pwd.getpwuid(os.getuid())
        self.account = pwd.struct_passwd((me.pw_name, "x", me.pw_uid, me.pw_gid, "", self.home, "/bin/sh"))
        self.path = os.path.join(self.home, "Documents", "deep", "f.bin")
        os.makedirs(os.path.dirname(self.path))
        Path(self.path).write_bytes(b"seeded bytes")
        os.utime(self.path, (1552576166, 1552576166))
        self.row = {"category": "file", "path": "Documents/deep/f.bin", "size": 12,
                    "sha256": check.sha256(self.path), "mtime": 1552576166}

    def verdict(self, **kwargs):
        found = results(check.check_rows, "folders", [self.row], self.account,
                        lambda r: os.path.join(self.home, r["path"]), *kwargs.values())
        return found[0][0]

    def test_identical_file_passes(self):
        self.assertEqual(self.verdict(mtime=True), "PASS")

    def test_reset_timestamp_fails(self):
        os.utime(self.path, None)
        self.assertEqual(self.verdict(mtime=True), "FAIL")
        self.assertEqual(self.verdict(mtime=False), "PASS")

    def test_changed_content_fails(self):
        Path(self.path).write_bytes(b"seeded bytez")
        os.utime(self.path, (1552576166, 1552576166))
        self.assertEqual(self.verdict(mtime=True), "FAIL")

    def test_missing_file_fails(self):
        os.unlink(self.path)
        self.assertEqual(self.verdict(mtime=True), "FAIL")

    def test_wrong_owner_fails(self):
        self.assertEqual(self.verdict(mtime=True, owner=os.getuid() + 1), "FAIL")

    def test_candidate_destinations(self):
        found = results(check.check_rows, "browsers-chrome", [self.row], self.account,
                        lambda r: [os.path.join(self.home, "absent"), os.path.join(self.home, r["path"])])
        self.assertEqual(found[0][0], "PASS")


class Games(unittest.TestCase):
    """The mock GOG game: listed at boot, then adopted through a real overlay."""
    header = {"gogGame": "Wootc Quest"}
    view = "/var/home/wootc/.local/share/wootc/games/wootc-quest-0123456789/merged"
    seen = {"fstype": "overlay", "errors": [], "inMerged": True, "inWindows": False}

    def inventory(self, **changes):
        return {"status": "success", "games": [{
            "launcher": "gog", "title": "Wootc Quest", "linuxTarget": "heroic-gog", "state": "found",
            "path": check.HOST_VIEW + "/GOG Games/Wootc Quest", "executable": "DOSBOX\\dosbox.exe",
            "arguments": '-conf "..\\quest.conf" -c exit', "workingDir": "DOSBOX", **changes}]}

    def manifest(self, **changes):
        return {"version": 1, "skipped": [], "entries": [{
            "title": "Wootc Quest", "launcher": "gog", "arguments": '-conf "..\\quest.conf" -c exit',
            "needsExecutable": False, "gameFolder": self.view, "executable": self.view + "/DOSBOX/dosbox.exe",
            "workingFolder": self.view + "/DOSBOX", **changes}]}

    def adopt_problems(self, manifest=None, **seen):
        entry, problems = check.judge_games_entry(manifest or self.manifest(), "Wootc Quest")
        return problems + (check.judge_games_layer({**self.seen, **seen}) if entry else [])

    def test_correct_inventory_and_manifest_pass(self):
        game, problems = check.judge_games_inventory(self.inventory(), "Wootc Quest")
        self.assertEqual(problems, [])
        self.assertEqual(game["title"], "Wootc Quest")
        self.assertEqual(self.adopt_problems(), [])

    def test_a_game_on_the_unlocked_bitlocker_drive_passes(self):
        path = check.BITLOCKER_VIEW + "/GOG Games/Wootc Quest"
        self.assertEqual(check.judge_games_inventory(self.inventory(path=path), "Wootc Quest")[1], [])

    def test_wrong_inventory_fails(self):
        for changes in ({"arguments": "-c exit"}, {"arguments": None}, {"workingDir": None}, {"launcher": "standalone"},
                        {"linuxTarget": "heroic-sideload"}, {"executable": "setup.exe"}, {"title": "Other"},
                        {"state": "blocked"}, {"path": "/home/wootc/GOG Games/Wootc Quest"},
                        {"path": "/run/initramfs/wootc-host/GOG Games/Wootc Quest"}):
            self.assertTrue(check.judge_games_inventory(self.inventory(**changes), "Wootc Quest")[1], changes)
        self.assertTrue(check.judge_games_inventory({"status": "failed"}, "Wootc Quest")[1])

    def test_wrong_manifest_entry_fails(self):
        for changes in ({"arguments": "-c exit"}, {"workingFolder": None}, {"launcher": "standalone"},
                        {"needsExecutable": True, "executable": None}, {"gameFolder": None},
                        {"executable": check.HOST_VIEW + "/GOG Games/Wootc Quest/DOSBOX/dosbox.exe"},
                        {"workingFolder": self.view + "/../upper/DOSBOX"}):
            self.assertTrue(self.adopt_problems(self.manifest(**changes)), changes)

    def test_a_skipped_game_fails_with_its_reason(self):
        skipped = {"entries": [], "skipped": [{"title": "Wootc Quest", "reason": "could not be mounted"}]}
        entry, problems = check.judge_games_entry(skipped, "Wootc Quest")
        self.assertIsNone(entry)
        self.assertIn("could not be mounted", problems[0])

    def test_a_folder_that_is_not_a_private_overlay_fails(self):
        for seen in ({"fstype": ""}, {"fstype": "fuseblk"}, {"inMerged": False}, {"inWindows": True},
                     {"errors": ["PermissionError: DOSBOX"]}):
            self.assertTrue(self.adopt_problems(**seen), seen)

    def test_no_header_or_the_native_phase_skips(self):
        account = account_for("/nonexistent")
        with mock.patch.object(check, "PHASE", "phase2"):
            self.assertEqual([r[0] for r in results(check.check_games, {}, account)], ["SKIP"])
        with mock.patch.object(check, "PHASE", "native"):
            self.assertEqual([r[0] for r in results(check.check_games, self.header, account)], ["SKIP"])

    def flow(self, adopt_code=0, unmount=True, mounted=True, private=True, manifest=None, stderr="",
             unit="active", stop=None, start=None, extra=False, report=None, gate="", copy=""):
        """check_games against a stand-in guest. Without root there is no real
        overlay: the merged view is a plain copy of the Windows folder.
        `unit` is the state of wootc-games-overlay.service after the boot; `stop`
        and `start` are what goes wrong with it: "exit", "timeout" or "ignored"
        (exit 0, but the mounts stay as they are). `extra`: the command also
        adopts a game that was not asked for. The report is the real one.
        `gate` is what goes wrong with `wootc-go-native check`: "open" (never
        blocks), "stuck" (always blocks) or "silent" (dies before the gate).
        `copy` is what goes wrong with `wootc-games-overlay copy`: "exit",
        "nothing" (no native copy), "entry" (the launcher entry stays on merged/)
        or "unreadable" (no program in native/)."""
        base = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, base)
        home, host = base / "home", base / "host"
        windows = host / "GOG Games/Wootc Quest"
        (windows / "DOSBOX").mkdir(parents=True)
        (windows / "DOSBOX/dosbox.exe").write_bytes(b"MZ")
        store = home / ".local/share/wootc/games"
        (store / "older-0123456789").mkdir(parents=True)
        config = home / ".config/wootc"
        config.mkdir(parents=True)
        (config / "bridge-games.json").write_text(json.dumps(self.inventory_with_launchers(path=str(windows))))
        self.game = overlay.game_id(self.inventory(path=str(windows))["games"][0])
        view, mounts, calls = store / self.game / "merged", [], []
        state = {"unit": unit, "copied": False}

        def run(argv, timeout=120, **kwargs):
            calls.append(argv)
            out, code = "", 0
            if argv[0].endswith("wootc-games-adopt"):
                self.assertEqual(kwargs["env"]["WOOTC_HOST"], str(host))
                self.assertEqual(argv[1:], [account_for(str(home)).pw_name, self.game])
                view.parent.mkdir()
                if extra:
                    (store / "other-0123456789").mkdir()
                if private:
                    shutil.copytree(windows, view)
                else:
                    view.symlink_to(windows)
                if mounted:
                    mounts.append(str(view))
                self.view = str(view)
                (config / "heroic-sideload.json").write_text(json.dumps(manifest or self.manifest()))
                code = adopt_code
            elif argv[0].endswith("wootc-games-overlay") and argv[1] == "copy":
                self.assertEqual(argv[2:], [account_for(str(home)).pw_name])
                self.assertEqual(kwargs["env"]["WOOTC_HOST"], str(host))
                if unmount:
                    mounts.clear()
                native = view.parent / "native"
                if copy == "exit" or not unmount:  # a game in use stays mounted
                    code = 1
                elif copy != "nothing":
                    shutil.copytree(view, native)
                    state["copied"] = True
                    if copy == "unreadable":
                        (native / "DOSBOX/dosbox.exe").unlink()
                    if copy != "entry":
                        entry = config / "heroic-sideload.json"
                        entry.write_text(entry.read_text().replace(str(view), str(native)))
                out = json.dumps({"copied": [{"id": self.game}] if state["copied"] else [], "failed": []})
            elif argv[0].endswith("wootc-games-overlay"):
                self.assertEqual(argv[1:], ["umount", account_for(str(home)).pw_name])
                if unmount:
                    mounts.clear()
            elif argv[0].endswith("wootc-go-native"):
                self.assertEqual(argv[1:], ["check"])
                blocked = gate != "open" and (gate == "stuck" or not state["copied"])
                out = "[ok]   host layout recorded\n[info] 0 user folder(s) already native\n"
                if gate == "silent":
                    out, code = "", 1
                elif blocked:
                    out += f"{check.GAMES_BLOCK} \u2014 wootc: Wootc Quest ({self.game})\n"
                    code = 1
            elif argv[0] == "systemctl":
                self.assertIn("wootc-games-overlay.service", argv)
                verb = argv[1]
                if verb == "show":
                    out = state["unit"] + "\n"
                else:
                    fault = {"stop": stop, "start": start}[verb]
                    if fault == "timeout":
                        raise check.subprocess.TimeoutExpired(argv, timeout)
                    if fault == "exit":
                        code = 1
                    else:
                        state["unit"] = {"stop": "inactive", "start": "active"}[verb]
                    if fault is None and verb == "stop":
                        mounts.clear()
                    elif fault is None and view.exists():
                        mounts.append(str(view))
            elif argv[0] == "findmnt":
                out = "".join(f"{m} overlay\n" for m in mounts)
            return SimpleNamespace(returncode=code, stdout=out, stderr="boom" if code else stderr)
        with mock.patch.object(check, "PHASE", "phase2"), mock.patch.object(check, "HOST_VIEW", str(host)), \
                mock.patch.object(check, "run", run), \
                mock.patch.object(check, "GAMES_REPORT", report or str(ROOT / "payload/migration/wootc-games-report")), \
                mock.patch.object(check.time, "sleep"):
            found = {r[1]: r for r in results(check.check_games, self.header, account_for(str(home)))}
        self.categories = set(found)
        self.remount, self.unit, self.calls = found["games-remount"], state["unit"], calls
        self.copied = found["games-copy"]
        self.assertEqual(found["games-inventory"][0], "PASS")
        self.assertTrue(any(c[0].endswith("wootc-games-overlay") for c in calls))
        self.assertEqual([p.name for p in (windows / "DOSBOX").iterdir()], ["dosbox.exe"])
        return found["games-adopt"], store

    def test_the_whole_check_passes_and_leaves_no_adopted_game(self):
        # A game without a native copy makes a later `remove-windows` refuse.
        verdict, store = self.flow()
        self.assertEqual(verdict[0], "PASS", verdict)
        self.assertEqual(os.listdir(store), ["older-0123456789"])
        self.assertFalse((store.parents[3] / ".config/wootc/heroic-sideload.json").exists())

    def test_failures_of_the_whole_check(self):
        self.assertIn("boom", self.flow(adopt_code=1)[0][2])
        self.assertEqual(self.flow(mounted=False)[0][0], "FAIL")
        self.assertEqual(self.flow(private=False)[0][0], "FAIL")
        verdict, store = self.flow(unmount=False)
        self.assertEqual(verdict[0], "FAIL")
        self.assertIn("still mounted", verdict[2])
        self.assertTrue((store / self.game).exists())  # never delete through a mount

    def test_adoption_of_a_game_that_was_not_asked_for_fails(self):
        verdict, store = self.flow(extra=True)
        self.assertEqual(verdict[0], "FAIL")
        self.assertIn("other-0123456789", verdict[2])
        self.assertEqual(os.listdir(store), ["older-0123456789"])

    def test_without_the_id_from_the_report_nothing_is_adopted(self):
        verdict, store = self.flow(report="/nonexistent/wootc-games-report")
        self.assertEqual(verdict[0], "FAIL")
        self.assertFalse(any(c[0].endswith("wootc-games-adopt") for c in self.calls))
        for report in ({"groups": {}}, {"groups": {"ready": [{"title": "Wootc Quest", "id": "x", "canAdd": False}]}}):
            self.assertIsNone(check.addable_id(report, "Wootc Quest"))

    def test_the_unit_unmounts_and_mounts_the_game_again(self):
        self.assertEqual(self.flow()[0][0], "PASS")
        self.assertEqual(self.remount[0], "PASS", self.remount)
        self.assertEqual(self.unit, "active")
        order = [c[1] for c in self.calls if c[0] == "systemctl" and c[1] != "show"
                 or c[0].endswith("wootc-games-overlay")]
        self.assertEqual(order, ["stop", "start", "copy", "umount"])

    def test_failures_of_the_remount_always_clean_up(self):
        for fault, text in (({"unit": "inactive"}, "inactive"), ({"unit": "failed"}, "failed"),
                            ({"stop": "exit"}, "stop"), ({"stop": "timeout"}, "timed out"),
                            ({"stop": "ignored"}, "wootc-quest"),
                            ({"start": "exit"}, "start"), ({"start": "timeout"}, "timed out"),
                            ({"start": "ignored"}, "wootc-quest")):
            with self.subTest(fault):
                verdict, store = self.flow(**fault)
                self.assertEqual(self.remount[0], "FAIL")
                self.assertIn(text, self.remount[2])
                # The other result stays its own, and nothing is left behind.
                self.assertEqual(verdict[0], "PASS", verdict)
                self.assertEqual(os.listdir(store), ["older-0123456789"])
                # Also after a stop that failed: the unit is started again.
                self.assertIn("start", [c[1] for c in self.calls if c[0] == "systemctl"])

    def test_the_copy_moves_the_entry_and_opens_the_gate(self):
        verdict, store = self.flow()
        self.assertEqual(self.copied[0], "PASS", self.copied)
        order = [c[0].rsplit("-", 1)[-1] + " " + c[1] for c in self.calls
                 if c[0].endswith(("wootc-go-native", "wootc-games-overlay"))]
        self.assertEqual(order, ["native check", "overlay copy", "native check", "overlay umount"])
        self.assertEqual(os.listdir(store), ["older-0123456789"])

    def test_failures_of_the_copy_always_clean_up(self):
        for fault, text in (({"gate": "open"}, "does not block"), ({"gate": "silent"}, "does not block"),
                            ({"gate": "stuck"}, "still blocks"), ({"copy": "exit"}, "exits 1"),
                            ({"copy": "nothing"}, "native"), ({"copy": "entry"}, "merged"),
                            ({"copy": "unreadable"}, "dosbox.exe")):
            with self.subTest(fault):
                verdict, store = self.flow(**fault)
                self.assertEqual(self.copied[0], "FAIL")
                self.assertIn(text, self.copied[2])
                self.assertEqual(verdict[0], "PASS", verdict)
                self.assertEqual(os.listdir(store), ["older-0123456789"])

    def test_the_copy_is_not_run_when_the_adoption_failed(self):
        self.flow(mounted=False)
        self.assertEqual(self.copied[0], "FAIL")
        self.assertFalse(any(c[1:2] == ["copy"] for c in self.calls))

    def test_the_gate_is_read_from_the_real_go_native_check(self):
        base = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, base)
        folder = base / ".local/share/wootc/games/wootc-quest-0123456789"
        folder.mkdir(parents=True)
        conf = base / "host-esp.conf"
        conf.write_text("BOOTLOADER=grub\n")
        env = {"WOOTC_GN_HOME": str(base), "WOOTC_GN_HOSTCONF": str(conf), "WOOTC_GN_FORCE_LOOP": "1"}

        def gate(**state):
            (folder / "state.json").write_text(json.dumps(
                {"id": folder.name, "title": "Wootc Quest", "status": "ready", **state}))
            with mock.patch.dict(os.environ, env), \
                    mock.patch.object(check, "GO_NATIVE", str(ROOT / "payload/migration/wootc-go-native")):
                return check.go_native_gate()
        code, blocks, output = gate()
        self.assertEqual(code, 1, output)
        self.assertTrue(any(f"({folder.name})" in line for line in blocks), output)
        (folder / "native").mkdir()
        code, blocks, output = gate(nativeAt=1)
        self.assertEqual((code, blocks), (0, []), output)

    def test_the_remount_is_not_claimed_without_an_adopted_game(self):
        self.flow(mounted=False)
        self.assertEqual(self.remount[0], "FAIL")
        self.assertNotIn("stop", [c[1] for c in self.calls if c[0] == "systemctl"])

    def test_a_missing_entry_reports_the_end_of_stderr(self):
        # The reason of a mount error is only on stderr.
        for skipped in ([{"title": "Wootc Quest", "reason": "could not be mounted"}], []):
            verdict = self.flow(manifest={"entries": [], "skipped": skipped},
                                stderr="x" * 5000 + " wrong fs type\n")[0]
            self.assertEqual(verdict[0], "FAIL")
            self.assertIn("wrong fs type", verdict[2])
            self.assertLess(len(verdict[2]), 1000)

    def page_verdict(self, record=None, shown=None, gtk="", gui=None, exec_line=None):
        """games-page for the real window's engine and the real report. `record` is the
        inventory that the check read, `shown` the one that the page reads."""
        record = self.inventory() if record is None else record
        base = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, base)
        path = base / ".config/wootc/bridge-games.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps(record if shown is None else shown))
        gui = gui or str(ROOT / "payload/migration/wootc-games-gui")
        desktop = base / "wootc-games.desktop"
        desktop.write_text(f"[Desktop Entry]\nType=Application\nExec={exec_line or gui}\n")
        with mock.patch.object(check, "GAMES_GUI", gui), mock.patch.object(check, "GAMES_DESKTOP", str(desktop)), \
                mock.patch.object(check, "gtk_problem", lambda: gtk), \
                mock.patch.dict(os.environ, {"WOOTC_HELPER_DIR": str(ROOT / "payload/migration")}):
            found = results(check.check_games_page, record, "Wootc Quest", account_for(str(base)))
        self.assertEqual([r[1] for r in found], ["games-page"])
        return found[0]

    def inventory_with_launchers(self, *more, **changes):
        record = self.inventory(**changes)
        return {**record, "stage": "inventory", "launchers": {}, "games": record["games"] + list(more)}

    def test_the_page_that_lists_the_inventory_passes(self):
        other = {"launcher": "riot", "title": "Blocked", "state": "blocked"}
        for record in (self.inventory_with_launchers(), self.inventory_with_launchers(other)):
            verdict = self.page_verdict(record)
            self.assertEqual(verdict[0], "PASS", verdict)

    def test_a_page_that_does_not_show_the_inventory_fails(self):
        full = self.inventory_with_launchers()
        other = {"launcher": "riot", "title": "Blocked", "state": "blocked"}
        for shown in ({**full, "games": []}, {**full, "games": [other]}, {"status": "partial"},
                      self.inventory_with_launchers(other)):
            self.assertEqual(self.page_verdict(full, shown)[0], "FAIL", shown)

    def test_a_page_that_cannot_open_fails(self):
        full = self.inventory_with_launchers()
        self.assertIn("no libadwaita", self.page_verdict(full, gtk="no libadwaita")[2])
        self.assertEqual(self.page_verdict(full, gui="/nonexistent/wootc-games-gui")[0], "FAIL")
        self.assertEqual(self.page_verdict(full, exec_line="/usr/bin/other")[0], "FAIL")

    def test_check_games_runs_the_page_check(self):
        self.flow()
        self.assertIn("games-page", self.categories)

    def test_seed_and_checker_agree(self):
        seed = (ROOT / "tests/e2e/oem/seed-profile.ps1").read_text(encoding="utf-8")
        info = re.search(r"\$gogInfo = @'\n(.*?)\n'@", seed, re.S).group(1)
        self.assertIn('"#gogGame=Wootc Quest"', seed)
        self.assertIn('$gogFolder = "$Drive\\GOG Games\\Wootc Quest"', seed)
        with tempfile.TemporaryDirectory() as directory:
            host = Path(directory)
            folder = host / "GOG Games/Wootc Quest"
            (folder / "DOSBOX").mkdir(parents=True)
            # As on Windows: the harness stages the seed with CRLF line ends.
            (folder / "goggame-1000000079.info").write_bytes(info.replace("\n", "\r\n").encode())
            listed = games.gog(host, None, lambda path, error: self.fail(f"{path}: {error}"))
            with mock.patch.object(check, "HOST_VIEW", str(host)):
                self.assertEqual(check.judge_games_inventory({"games": listed}, "Wootc Quest")[1], [])
        self.assertEqual(json.loads(info)["rootGameId"], "1000000079")


class WiFi(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.mkdtemp()
        check.NM_CONNECTIONS = self.directory
        self.profiles = [
            {"ssid": "Caf\u00e9 \u2615 5G", "auth": "WPA3SAE", "key": "sae-secret", "expect": "sae"},
            {"ssid": "Corp-Secure", "auth": "WPA2", "key": "", "expect": "skip"},
        ]
        self.header = {"wifi": [base64.b64encode(json.dumps(p).encode()).decode() for p in self.profiles]}

    def keyfile(self, ssid, keymgmt, psk, mode=0o600):
        path = os.path.join(self.directory, ssid + ".nmconnection")
        with open(path, "w", encoding="utf-8") as stream:
            stream.write(f"[connection]\nid={ssid}\ntype=wifi\n\n[wifi]\nssid={ssid}\n\n"
                         f"[wifi-security]\nkey-mgmt={keymgmt}\npsk={psk}\n")
        os.chmod(path, mode)

    def verdict(self):
        return [r for r in results(check.check_wifi, {}, self.header) if r[1] == "wifi"][0]

    def test_imported_with_passphrase_passes(self):
        self.keyfile("Caf\u00e9 \u2615 5G", "sae", "sae-secret")
        self.assertEqual(self.verdict()[0], "PASS")

    def test_lost_passphrase_fails(self):
        self.keyfile("Caf\u00e9 \u2615 5G", "sae", "other")
        self.assertEqual(self.verdict()[0], "FAIL")

    def test_world_readable_keyfile_fails(self):
        self.keyfile("Caf\u00e9 \u2615 5G", "sae", "sae-secret", 0o644)
        self.assertEqual(self.verdict()[0], "FAIL")

    def test_enterprise_import_fails(self):
        self.keyfile("Caf\u00e9 \u2615 5G", "sae", "sae-secret")
        self.keyfile("Corp-Secure", "wpa-eap", "")
        self.assertEqual(self.verdict()[0], "FAIL")

    def test_missing_network_fails(self):
        self.assertEqual(self.verdict()[0], "FAIL")

def account_for(home, gecos=""):
    me = pwd.getpwuid(os.getuid())
    return pwd.struct_passwd((me.pw_name, "x", me.pw_uid, me.pw_gid, gecos, home, "/bin/sh"))


class FullName(unittest.TestCase):
    header = {"fullName": "Zo\u00eb O'Brien-\u00c5berg 1a2b3c", "seededBeforeInstall": "1"}

    def verdict(self, gecos, header=None):
        return results(check.check_fullname, header or self.header, account_for("/nonexistent", gecos))[0]

    def test_windows_full_name_is_the_gecos_name(self):
        self.assertEqual(self.verdict("Zo\u00eb O'Brien-\u00c5berg 1a2b3c,,,")[0], "PASS")

    def test_missing_or_mangled_name_fails(self):
        for gecos in ("", "Zo O'Brien-berg 1a2b3c", "Zo\u00eb O\\'Brien-\u00c5berg 1a2b3c"):
            self.assertEqual(self.verdict(gecos)[0], "FAIL", gecos)

    def test_oem_cell_skips(self):
        self.assertEqual(self.verdict("", {"fullName": "x"})[0], "SKIP")


class Developer(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp()
        self.account = account_for(self.home)
        ssh = Path(self.home, ".ssh")
        ssh.mkdir(mode=0o700)
        files = {"ssh-pub": (".ssh/id_ed25519.pub", b"ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIA wootc-e2e\n", 0o644),
                 "ssh-config": (".ssh/config", b"Host wootc-e2e-git\n  HostName git.example.org\n  User git\n", 0o600),
                 "ssh-known-hosts": (".ssh/known_hosts", b"git.example.org ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIA\n", 0o644)}
        self.rows = []
        for category, (relative, data, mode) in files.items():
            path = Path(self.home, relative)
            path.write_bytes(data)
            path.chmod(mode)
            self.rows.append({"category": category, "path": relative, "size": len(data),
                              "sha256": check.sha256(path), "mtime": 0})
        Path(self.home, ".gitconfig").write_text("[user]\n\tname = Zo\u00eb\n\temail = z@example.org\n", encoding="utf-8")
        Path(self.home, ".config/wootc").mkdir(parents=True)
        Path(self.home, ".config/wootc/bridge-developer.json").write_text(
            json.dumps({"status": "success", "leftOnWindows": [{"path": ".ssh/id_ed25519", "reason": "private key"}]}))
        self.header = {"sshPrivate": ".ssh/id_ed25519", "sshHostAlias": "wootc-e2e-git",
                       "sshHostName": "git.example.org", "gitName": "Zo\u00eb", "gitEmail": "z@example.org"}
        # Real ssh finds ~/.ssh/config through the passwd home, which a test
        # cannot point at a temp tree; this stand-in reads $HOME (set by
        # as_user) and refuses a group/world-writable config as ssh does.
        bin_dir = Path(self.home, "bin")
        bin_dir.mkdir()
        fake = bin_dir / "ssh"
        fake.write_text("#!/bin/sh\n[ \"$1\" = -G ] || exit 2\ncfg=\"$HOME/.ssh/config\"\n"
                        "[ -r \"$cfg\" ] || exit 255\n"
                        "case $(stat -c %a \"$cfg\") in *[2367]?|*[2367]) echo \"Bad owner or permissions on $cfg\" >&2; exit 255;; esac\n"
                        "awk -v h=\"$2\" '$1==\"Host\"{m=($2==h)} m&&$1==\"HostName\"{print \"hostname \"$2}' \"$cfg\"\n")
        fake.chmod(0o755)
        path = os.environ["PATH"]
        os.environ["PATH"] = f"{bin_dir}{os.pathsep}{path}"
        self.addCleanup(os.environ.__setitem__, "PATH", path)

    def verdicts(self):
        found = results(check.check_developer, self.header, self.rows, self.account)
        return {category: verdict for verdict, category, _ in found}

    def test_public_material_and_identity_pass(self):
        self.assertEqual(self.verdicts(), {"dev-ssh-files": "PASS", "dev-ssh": "PASS", "dev-git": "PASS"})

    def test_copied_private_key_fails(self):
        Path(self.home, ".ssh/id_ed25519").write_bytes(b"-----BEGIN OPENSSH PRIVATE KEY-----\n")
        self.assertEqual(self.verdicts()["dev-ssh"], "FAIL")

    def test_ntfs_modes_fail(self):
        # A copy that kept NTFS's permissive modes: ssh refuses the config.
        Path(self.home, ".ssh/config").chmod(0o666)
        self.assertEqual(self.verdicts()["dev-ssh"], "FAIL")
        Path(self.home, ".ssh/config").chmod(0o600)
        Path(self.home, ".ssh").chmod(0o755)
        self.assertEqual(self.verdicts()["dev-ssh"], "FAIL")

    def test_windows_only_git_settings_fail(self):
        Path(self.home, ".gitconfig").write_text(
            "[user]\n\tname = Zo\u00eb\n\temail = z@example.org\n[credential]\n\thelper = manager\n", encoding="utf-8")
        self.assertEqual(self.verdicts()["dev-git"], "FAIL")
        Path(self.home, ".gitconfig").unlink()
        self.assertEqual(self.verdicts()["dev-git"], "FAIL")


class Printers(unittest.TestCase):
    header = {"printerOffice": "Office Laser 1a2b3c", "printerLab": "Lab Printer 1a2b3c",
              "printerLabel": "Label Printer 1a2b3c", "printerVirtual": "Microsoft Print to PDF"}

    def report(self, **changes):
        entries = {
            "Office Laser 1a2b3c": {"status": "added", "queue": "Office_Laser_1a2b3c", "uri": "ipp://127.0.0.2:631/ipp/print"},
            "Lab Printer 1a2b3c": {"status": "waiting", "reason": "no driverless printer answered at 192.0.2.44"},
            "Label Printer 1a2b3c": {"status": "not-migrated", "reason": "connected by cable"},
            "Microsoft Print to PDF": {"status": "not-migrated", "reason": "Windows-only virtual printer"},
        }
        for name, entry in changes.items():
            entries[name.replace("_", " ")] = entry
        return entries

    def test_expected_statuses_pass(self):
        problems, office = check.judge_printers(self.header, self.report())
        self.assertEqual(problems, [])
        self.assertEqual(office["queue"], "Office_Laser_1a2b3c")

    def test_unmigrated_network_printer_fails(self):
        problems, _ = check.judge_printers(self.header, self.report(
            Office_Laser_1a2b3c={"status": "waiting", "reason": "unreachable"}))
        self.assertTrue(problems)

    def test_silent_or_dropped_printers_fail(self):
        entries = self.report(Label_Printer_1a2b3c={"status": "not-migrated"})
        self.assertTrue(check.judge_printers(self.header, entries)[0])
        entries = self.report()
        del entries["Microsoft Print to PDF"]
        self.assertTrue(check.judge_printers(self.header, entries)[0])

    def test_wrong_address_fails(self):
        problems, _ = check.judge_printers(self.header, self.report(
            Office_Laser_1a2b3c={"status": "added", "queue": "q", "uri": "ipp://192.0.2.1:631/ipp/print"}))
        self.assertTrue(problems)


class Look(unittest.TestCase):
    """The wallpaper half of look-collected, with probe 44889931801's hashes:
    the seed wrote 485e… as TranscodedWallpaper, Windows re-rendered it at
    the autologon that followed, and the installer collected 544b…."""
    seeded = "485e817d6e234b9e8ddbd2db0cd5f88c8c9b5f5d377cebc0686de462ec2669f8"
    rendered = "544bc5e2d86b77ddade28307a46890e55405c20b1b2b833cf1cbafd5cf2db70a"
    source = "C:\\Users\\wootc\\Pictures\\wootc-e2e-wallpaper.jpg"
    rows = [{"category": "wallpaper", "path": "AppData/Roaming/Microsoft/Windows/Themes/TranscodedWallpaper",
             "size": 7434, "sha256": seeded, "mtime": 1795258649}]

    def verdict(self, collected, **header):
        header = {"windowsLook": "1", "wallpaperSource": self.source, "slurpWallpaperSha256": collected, **header}
        with mock.patch.object(check, "PHASE", "phase2"), mock.patch.object(check, "check_apply_look"):
            out = results(check.check_look, header, self.rows, account_for("/nonexistent"))
        return next(r for r in out if r[1] == "look-collected")

    def test_wallpaper_windows_rerendered_from_the_seed_is_the_reference(self):
        self.assertEqual(self.verdict(self.rendered, renderedWallpaperSha256=self.rendered,
                                      renderedWallpaperSource=self.source.upper())[0], "PASS")

    def test_rerendered_from_another_image_fails(self):
        for source in ("C:\\Windows\\Web\\Wallpaper\\Windows\\img0.jpg", ""):
            verdict = self.verdict(self.rendered, renderedWallpaperSha256=self.rendered, renderedWallpaperSource=source)
            self.assertEqual(verdict[0], "FAIL", source)
            self.assertIn("re-rendered", verdict[2])

    def test_collected_bytes_must_be_what_windows_rendered(self):
        for collected in (self.seeded, "0" * 64, ""):
            self.assertEqual(self.verdict(collected, renderedWallpaperSha256=self.rendered,
                                          renderedWallpaperSource=self.source)[0], "FAIL", collected)

    def test_without_a_rerender_the_seeded_bytes_are_the_reference(self):
        self.assertEqual(self.verdict(self.seeded)[0], "PASS")
        self.assertEqual(self.verdict(self.seeded, renderedWallpaperSha256=self.seeded)[0], "PASS")
        self.assertEqual(self.verdict(self.rendered)[0], "FAIL")
        self.assertEqual(self.verdict("")[2], "no wallpaper was collected")

class SystemSettings(unittest.TestCase):
    """The locale.json path (#665): Windows-Style Mode off, so the engine wrote
    no slurp.json and the deployer took the language from locale.json."""

    def run_check(self, language="de-DE", record=None, lang=None, layout=None, zone="Asia/Tokyo", phase="phase2", **header):
        if record is None:
            record = {"schemaVersion": 1, "language": language, "keyboardLayout": language.split("-")[0]}
        header = {"windowsLook": "0", "settingsPath": "handoff", "language": language, "timezone": "Asia/Tokyo",
                  "localeHandoff": base64.b64encode(json.dumps(record).encode()).decode() if record else "", **header}
        files = {"/etc/locale.conf": f"LANG={lang or language.replace('-', '_') + '.UTF-8'}\n", "/etc/vconsole.conf": "KEYMAP=us\n"}
        wanted = layout or {"de-DE": "de", "ru-RU": "us,ru"}[language]
        with mock.patch.object(check, "PHASE", phase), \
                mock.patch.object(check, "read_text", lambda path: files.get(path, "")), \
                mock.patch.object(check.os.path, "realpath", lambda path: "/usr/share/zoneinfo/" + zone), \
                mock.patch.object(check.shutil, "which", lambda name: "/usr/bin/" + name), \
                mock.patch.object(check, "run", lambda *a, **k: SimpleNamespace(
                    returncode=0, stderr="", stdout=f"System Locale: x\n    VC Keymap: us\n   X11 Layout: {wanted}\n")), \
                mock.patch.object(check, "check_apply_look", side_effect=AssertionError("no look was collected")):
            return {r[1]: r[0] for r in results(check.check_look, header, [], account_for("/nonexistent"))}

    def test_the_handoff_reaches_the_installed_system(self):
        for language in ("de-DE", "ru-RU"):
            self.assertEqual(self.run_check(language), dict.fromkeys(("locale-handoff", "timezone", "locale", "keyboard"), "PASS"), language)

    def test_a_system_that_kept_the_image_settings_fails(self):
        out = self.run_check(lang="en_US.UTF-8", layout="us", zone="UTC")
        self.assertEqual((out["timezone"], out["locale"], out["keyboard"]), ("FAIL", "FAIL", "FAIL"))

    def test_a_layout_without_latin_letters_needs_us_before_it(self):
        for layout in ("ru", "us", "ru,us"):
            self.assertEqual(self.run_check("ru-RU", layout=layout)["keyboard"], "FAIL", layout)

    def test_another_source_or_a_wrong_record_does_not_prove_the_path(self):
        self.assertEqual(self.run_check(slurp="e30=")["locale-handoff"], "FAIL")
        self.assertEqual(self.run_check(record=False)["locale-handoff"], "FAIL")
        for change in ({"language": "en-US"}, {"keyboardLayout": "us"}, {"schemaVersion": 2}):
            record = {"schemaVersion": 1, "language": "de-DE", "keyboardLayout": "de", **change}
            self.assertEqual(self.run_check(record=record)["locale-handoff"], "FAIL", change)

    def test_the_native_disk_keeps_the_settings(self):
        self.assertEqual(self.run_check(phase="native"), dict.fromkeys(("timezone", "locale", "keyboard"), "PASS"))

    def test_other_cells_with_the_mode_off_still_skip(self):
        with mock.patch.object(check, "PHASE", "phase2"):
            out = results(check.check_look, {"windowsLook": "0"}, [], account_for("/nonexistent"))
        self.assertEqual([r[:2] for r in out], [["SKIP", "look"]])


class WallpaperGallery(unittest.TestCase):
    """The advisory wallpaper-gallery check: PASS or ADVISORY, never FAIL."""

    def setUp(self):
        self.home = tempfile.mkdtemp()
        self.image = os.path.join(self.home, ".local/share/backgrounds/windows/a.png")
        os.makedirs(os.path.dirname(self.image))
        Path(self.image).write_bytes(b"seeded png")
        self.rows = [{"category": "wallpaper-extra", "path": "Pictures/wootc-e2e-history.png",
                      "size": 10, "sha256": check.sha256(self.image), "mtime": 0}]

    def listing(self, *paths):
        listing = os.path.join(self.home, ".local/share/gnome-background-properties/wootc-windows.xml")
        os.makedirs(os.path.dirname(listing), exist_ok=True)
        body = "".join(f"<wallpaper><filename>{p}</filename></wallpaper>" for p in paths)
        Path(listing).write_text(f"<wallpapers>{body}</wallpapers>")

    def verdicts(self, rows):
        return [r[0] for r in results(check.check_wallpaper_gallery, rows, self.home)]

    def test_listed_seeded_wallpaper_passes(self):
        self.listing(self.image)
        self.assertEqual(self.verdicts(self.rows), ["PASS"])

    def test_missing_list_or_image_is_advisory_only(self):
        self.assertEqual(self.verdicts(self.rows), ["ADVISORY"])
        self.listing(os.path.join(self.home, "other.png"))
        self.assertEqual(self.verdicts(self.rows), ["ADVISORY"])

    def test_old_seed_without_extras_checks_nothing(self):
        self.assertEqual(self.verdicts([]), [])


class SuLogin(unittest.TestCase):
    """The PAM login runs su on a guest seeded in German (probe 44889931801)."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.su = os.path.join(self.dir, "su")
        # Prompts like pam_unix in the caller's locale, then runs the command
        # only for the right password.
        Path(self.su).write_text(
            "#!/bin/sh\n"
            'case "${LC_ALL:-${LC_MESSAGES:-$LANG}}" in de*) printf "Passwort: " ;; *) printf "Password: " ;; esac\n'
            "read -r pw\n"
            '[ "$pw" = right ] && /bin/sh -c "$4"\n'
            "exit 0\n")
        os.chmod(self.su, 0o755)
        self.saved = {k: os.environ.get(k) for k in ("LANG", "LC_ALL", "LC_MESSAGES")}
        os.environ.update(LANG="de_DE.UTF-8", LC_ALL="de_DE.UTF-8", LC_MESSAGES="de_DE.UTF-8")

    def tearDown(self):
        for key, value in self.saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def test_german_guest_locale_still_logs_in(self):
        ok, transcript = check.su_login("wootc", "right", "NONCE_1", su=self.su, drop_privileges=False)
        self.assertTrue(ok, transcript)

    def test_wrong_password_is_still_refused(self):
        ok, transcript = check.su_login("wootc", "wrong", "NONCE_2", su=self.su, drop_privileges=False)
        self.assertFalse(ok, transcript)

    @unittest.skipUnless(os.geteuid() == 0, "changing to another uid needs root")
    def test_su_runs_as_the_caller_account_for_pam_wheel(self):
        """Dakota's su requires the caller in wheel: su runs as the account."""
        os.chmod(self.dir, 0o755)
        Path(self.su).write_text("#!/bin/sh\nprintf 'Password: '\nread -r pw\necho \"uid=$(id -u)\"\n")
        caller = SimpleNamespace(pw_name="wootc-e2e-none", pw_uid=4242, pw_gid=4242)
        ok, transcript = check.su_login("wootc", "x", "uid=4242", su=self.su, caller=caller)
        self.assertTrue(ok, transcript)


class LoginKeyring(unittest.TestCase):
    """#230: the GDM password login must hand the password to the keyring."""

    def pam(self, files):
        directory = tempfile.mkdtemp()
        for name, text in files.items():
            Path(directory, name).write_text(text)
        return [directory]

    # Dakota (oo7): auth through a substack, the module in auth and session.
    DAKOTA = {"gdm-password": "auth substack password-auth\nauth optional pam_oo7.so\n"
                              "account include password-auth\n-password optional pam_oo7.so use_authtok\n"
                              "session include password-auth\nsession optional pam_oo7.so auto_start\n",
              "password-auth": "auth sufficient pam_unix.so try_first_pass\nsession required pam_unix.so\n"}

    def test_dakota_oo7_stack(self):
        self.assertEqual(check.pam_keyring_module(dirs=self.pam(self.DAKOTA)), "pam_oo7.so")

    def test_gnome_keyring_through_an_include(self):
        dirs = self.pam({"gdm-password": "auth include common\nsession include common\n",
                         "common": "-auth optional pam_gnome_keyring.so\n"
                                   "session optional pam_gnome_keyring.so auto_start\n"})
        self.assertEqual(check.pam_keyring_module(dirs=dirs), "pam_gnome_keyring.so")

    def test_a_module_in_session_only_does_not_unlock(self):
        dirs = self.pam({"gdm-password": "auth include password-auth\n"
                                         "session optional pam_oo7.so auto_start\n"
                                         "# auth optional pam_oo7.so\n",
                         "password-auth": "auth sufficient pam_unix.so\n"})
        self.assertIsNone(check.pam_keyring_module(dirs=dirs))
        self.assertIsNone(check.pam_keyring_module(dirs=self.pam({})))

    def test_a_locked_keyring_fails(self):
        account = SimpleNamespace(pw_uid=1000, pw_name="wootc", pw_dir="/var/home/wootc")
        seen = {"existing": [], "written": False,
                "right": {"locked": "true", "stored": "1", "out": "", "log": ""},
                "wrong": {"locked": "true", "stored": None, "out": "", "log": ""}}
        with mock.patch.object(check, "PAM_DIRS", self.pam(self.DAKOTA)), \
                mock.patch.object(check, "pam_keyring_module", return_value="pam_oo7.so"), \
                mock.patch.object(check.os, "access", return_value=True), \
                mock.patch.object(check.shutil, "which", return_value="/usr/bin/x"), \
                mock.patch.object(check, "user_runs", return_value=False), \
                mock.patch.object(check, "as_user", return_value=seen):
            self.assertEqual(results(check.check_login_keyring, {"password": "pw"}, account)[0][0], "FAIL")
            seen["right"] = {"locked": "false", "stored": "0", "out": "", "log": ""}
            seen["written"] = True
            self.assertEqual(results(check.check_login_keyring, {"password": "pw"}, account)[0][0], "PASS")
            # A probe that cannot tell a wrong password apart proves nothing.
            seen["wrong"] = {"locked": "false", "stored": None, "out": "", "log": ""}
            self.assertEqual(results(check.check_login_keyring, {"password": "pw"}, account)[0][0], "FAIL")

    def test_dbus_broker_images_get_the_daemon_check(self):
        # Bluefin ships dbus-broker and no dbus-run-session (run 49833243015).
        account = SimpleNamespace(pw_uid=1000, pw_name="wootc", pw_dir="/var/home/wootc")
        seen = {"existing": [], "written": True,
                "right": {"locked": "false", "stored": "0", "out": "", "log": ""},
                "wrong": {"locked": "true", "stored": None, "out": "", "log": ""}}
        tools = {"busctl": "/usr/bin/busctl", "dbus-broker-launch": "/usr/bin/dbus-broker-launch"}
        with mock.patch.object(check, "PAM_DIRS", self.pam(self.DAKOTA)), \
                mock.patch.object(check, "pam_keyring_module", return_value="pam_oo7.so"), \
                mock.patch.object(check.os, "access", return_value=True), \
                mock.patch.object(check.shutil, "which", side_effect=tools.get), \
                mock.patch.object(check, "user_runs", return_value=False), \
                mock.patch.object(check, "as_user", return_value=seen) as probe:
            self.assertEqual(results(check.check_login_keyring, {"password": "pw"}, account)[0][0], "PASS")
            probe.assert_called_once()
        with mock.patch.object(check, "PAM_DIRS", self.pam(self.DAKOTA)), \
                mock.patch.object(check, "pam_keyring_module", return_value="pam_oo7.so"), \
                mock.patch.object(check.os, "access", return_value=True), \
                mock.patch.object(check.shutil, "which", side_effect={"busctl": "/usr/bin/busctl"}.get):
            self.assertEqual(results(check.check_login_keyring, {"password": "pw"}, account)[0][0], "FAIL")


class PrivateSessionBus(unittest.TestCase):
    def test_dbus_run_session_first_then_dbus_broker(self):
        with mock.patch.object(check.shutil, "which", side_effect=lambda t: "/usr/bin/" + t):
            self.assertEqual(check.private_bus_tool(), "dbus-run-session")
        with mock.patch.object(check.shutil, "which", side_effect={"dbus-broker-launch": "/x"}.get):
            self.assertEqual(check.private_bus_tool(), "dbus-broker-launch")
        with mock.patch.object(check.shutil, "which", return_value=None):
            self.assertIsNone(check.private_bus_tool())

    def test_the_socket_moves_to_fd_3(self):
        self.assertTrue(check.broker_command(7).startswith("exec 3<&7 7<&-; "))
        self.assertEqual(check.broker_command(3), check.BROKER_LAUNCH)

    def test_nothing_is_activatable_on_the_private_bus(self):
        # With service directories, a call to org.freedesktop.systemd1 waits
        # for a systemd that is not there, and secret-tool times out.
        self.assertNotIn("servicedir", check.BROKER_CONFIG)
        self.assertIn("--config-file", check.BROKER_LAUNCH)

    @unittest.skipUnless(shutil.which("dbus-broker-launch") and shutil.which("busctl"), "needs dbus-broker")
    def test_dbus_broker_serves_a_bus_only_for_the_command(self):
        with tempfile.TemporaryDirectory() as directory, \
                mock.patch.object(check, "private_bus_tool", return_value="dbus-broker-launch"):
            env = {"PATH": "/usr/bin:/bin", "HOME": directory}
            with check.private_session_bus(directory, env) as (prefix, bus_env):
                self.assertEqual(prefix, [])
                address = bus_env["DBUS_SESSION_BUS_ADDRESS"]
                self.assertTrue(address.startswith("unix:path=" + directory))
                names = check.run(["busctl", "--user", "--json=short", "list"], env=bus_env, timeout=30)
                self.assertEqual(names.returncode, 0, names.stderr)
                # At most the launcher and busctl are on it: not the user's session bus.
                self.assertLessEqual(sum(1 for n in json.loads(names.stdout) if n["name"].startswith(":")), 2)
                # A name that only a service file could start fails at once.
                activate = check.run(["busctl", "--user", "--timeout=5", "call", "org.freedesktop.systemd1",
                                      "/org/freedesktop/systemd1", "org.freedesktop.DBus.Peer", "Ping"],
                                     env=bus_env, timeout=30)
                self.assertNotEqual(activate.returncode, 0)
                self.assertNotIn("imeout", activate.stderr)
            gone = check.run(["busctl", "--user", "list"], env=bus_env, timeout=30)
            self.assertNotEqual(gone.returncode, 0)


class FlatpakLaunch(unittest.TestCase):
    """`flatpak run` needs a runtime directory that the user can write to."""
    APP = "org.audacityteam.Audacity"
    # Like flatpak, it makes its instance directory below XDG_RUNTIME_DIR. It
    # looks at the mode itself, because root may write to any directory.
    FLATPAK = """#!/bin/sh
[ "$1" = info ] && exit 0
echo "$XDG_RUNTIME_DIR" >> "$FAKE_LOG"
eval "$FAKE_BEFORE"
if [ "$(stat -c %a "$XDG_RUNTIME_DIR")" != 700 ] || ! mkdir "$XDG_RUNTIME_DIR/.flatpak"; then
    echo "error: Unable to allocate instance id" >&2
    exit 1
fi
exit "$FAKE_EXIT"
"""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.top = Path(directory.name)
        self.log = self.top / "log"
        self.account = pwd.getpwuid(os.getuid())
        self.runtime = self.top / "run" / str(os.getuid())
        self.runtime.parent.mkdir()
        (self.top / "bin").mkdir()
        fake = self.top / "bin" / "flatpak"
        fake.write_text(self.FLATPAK)
        fake.chmod(0o755)

    def verdict(self, exit_code=0, before="", wait=0, sleep=None, apps=APP, timeout=60):
        env = {"PATH": f"{self.top}/bin:{os.environ['PATH']}", "XDG_RUNTIME_DIR": str(self.top / "of-the-caller"),
               "FAKE_LOG": str(self.log), "FAKE_EXIT": str(exit_code), "FAKE_BEFORE": before}
        with mock.patch.dict(os.environ, env), mock.patch.object(check, "PHASE", "native"), \
                mock.patch.object(check, "RUNTIME_DIRS", str(self.runtime.parent), create=True), \
                mock.patch.object(check, "RUNTIME_DIR_WAIT", wait, create=True), \
                mock.patch.object(check, "LAUNCH_TIMEOUT", timeout, create=True), \
                mock.patch.object(check.time, "sleep", side_effect=sleep):
            found = results(check.check_flatpaks, {"flatpaksSelected": apps}, self.account)
        self.assertEqual([row[1] for row in found], ["apps-flatpak-install"])
        return found[0][0], found[0][2]

    def assert_in_order(self, message, *parts):
        self.assertRegex(message, ".*".join(map(re.escape, parts)))

    def launched_with(self):
        return self.log.read_text().split()

    def test_the_runtime_directory_of_the_user_is_used(self):
        self.runtime.mkdir(mode=0o700)
        self.assertEqual(self.verdict()[0], "PASS")
        self.assertEqual(self.launched_with(), [str(self.runtime)])

    def test_a_missing_directory_is_replaced_by_a_private_one(self):
        verdict, message = self.verdict()
        self.assertEqual(verdict, "PASS")
        self.assertIn(f"{self.runtime} exists=False", message)
        self.assertNotIn(f"{self.runtime} exists=True", message)
        used, = self.launched_with()
        self.assertNotIn(used, (str(self.runtime), str(self.top / "of-the-caller")))
        self.assertFalse(os.path.exists(used), "the private directory stays behind")

    def test_a_directory_that_comes_late_is_waited_for(self):
        verdict, message = self.verdict(wait=60, sleep=lambda _: self.runtime.mkdir(mode=0o700))
        self.assertEqual(verdict, "PASS")
        self.assert_in_order(message, f"{self.runtime} exists=False", f"{self.runtime} exists=True")
        self.assertEqual(self.launched_with(), [str(self.runtime)])

    def test_a_directory_that_goes_away_during_the_launch_is_replaced(self):
        self.runtime.mkdir(mode=0o700)
        verdict, message = self.verdict(before=f'rm -rf "{self.runtime}"')
        self.assertEqual(verdict, "PASS")
        self.assertEqual(len(self.launched_with()), 2)
        self.assert_in_order(message, "exits 1", "Unable to allocate", f"{self.runtime} exists=True",
                             f"{self.runtime} exists=False", "session:", "exits 0")

    def test_both_launches_are_in_the_failure_when_the_directory_goes_away(self):
        self.runtime.mkdir(mode=0o700)
        verdict, message = self.verdict(before=(
            f'if [ -d "{self.runtime}" ]; then rm -rf "{self.runtime}"; echo first-error >&2; exit 7; fi; '
            "echo second-error >&2; exit 8"))
        self.assertEqual(verdict, "FAIL")
        self.assertEqual(len(self.launched_with()), 2)
        self.assert_in_order(message, "exits 7", "first-error", f"{self.runtime} exists=True",
                             f"{self.runtime} exists=False", "session:",
                             "exits 8", "second-error", f"{self.runtime} exists=False", "session:")

    def test_the_first_launch_is_kept_when_no_private_directory_can_be_made(self):
        self.runtime.mkdir(mode=0o700)
        with mock.patch.object(check.tempfile, "mkdtemp", side_effect=OSError(28, "No space left")):
            verdict, message = self.verdict(before=f'rm -rf "{self.runtime}"')
        self.assertEqual(verdict, "FAIL")
        self.assert_in_order(message, "exits 1", f"{self.runtime} exists=True", "No space left")

    def test_a_launch_that_hangs_fails_with_its_error_and_the_state(self):
        self.runtime.mkdir(mode=0o700)
        verdict, message = self.verdict(before="echo stuck-here >&2; exec sleep 30", timeout=1)
        self.assertEqual(verdict, "FAIL")
        self.assertEqual(len(self.launched_with()), 1)
        self.assert_in_order(message, "stuck-here", f"{self.runtime} exists=True", "session:")

    def test_a_failure_of_one_app_keeps_the_note_of_another(self):
        self.runtime.mkdir(mode=0o700)
        # The first app loses the directory and recovers; the second one fails.
        verdict, message = self.verdict(apps="org.example.First,org.example.Second", before=(
            f'rm -rf "{self.runtime}"; [ "$3" = org.example.Second ] && exit 7'))
        self.assertEqual(verdict, "FAIL")
        self.assertEqual(len(self.launched_with()), 3)
        self.assert_in_order(message, "org.example.Second", "exits 7", "org.example.First",
                             f"{self.runtime} exists=True", "exits 0")

    def test_an_unusable_directory_fails_with_its_state(self):
        self.runtime.mkdir()
        self.runtime.chmod(0o500)
        verdict, message = self.verdict()
        self.assertEqual(verdict, "FAIL")
        self.assertEqual(self.launched_with(), [str(self.runtime)])
        for part in (str(self.runtime), "exists=True", f"owner={os.getuid()}", "mode=0500", "usable=False", "session:"):
            self.assertIn(part, message)

    def test_a_real_launch_failure_fails_once_with_the_state(self):
        self.runtime.mkdir(mode=0o700)
        verdict, message = self.verdict(exit_code=7)
        self.assertEqual(verdict, "FAIL")
        self.assertEqual(len(self.launched_with()), 1)
        for part in ("exits 7", "exists=True", "mode=0700", "usable=True", "session:"):
            self.assertIn(part, message)

    def test_a_launch_failure_in_the_private_directory_fails(self):
        verdict, message = self.verdict(exit_code=7)
        self.assertEqual(verdict, "FAIL")
        self.assertIn("exits 7", message)
        self.assertIn("exists=False", message)


if __name__ == "__main__":
    unittest.main()
