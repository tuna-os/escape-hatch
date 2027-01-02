#!/usr/bin/env python3
"""The opt-in count of the first-boot outcome of wootc-first-boot-check (#1133).

Nothing here uses the network: a sender is a stub, and one case runs a local
HTTP server to see the request itself.
"""
import http.server
import importlib.machinery
import importlib.util
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

TOOL = Path(__file__).resolve().parents[2] / "payload/migration/wootc-first-boot-check"
ENDPOINT = "https://stub.invalid/count"


def load():
    loader = importlib.machinery.SourceFileLoader("wootc_first_boot_check", str(TOOL))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def result(*statuses):
    return {"version": 1, "arrival": [], "always": [], "recovery": {},
            "checks": [{"id": f"c{n}", "title": "t", "status": status, "detail": "d",
                        "recovery": None} for n, status in enumerate(statuses)]}


class CountTest(unittest.TestCase):
    def setUp(self):
        self.tool = load()
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        root = Path(self.dir.name)
        self.boot = root / "boot_id"
        self.boot.write_text("boot-1\n")
        env = {"XDG_CONFIG_HOME": str(root / "config"), "XDG_STATE_HOME": str(root / "state"),
               "WOOTC_BOOT_ID": str(self.boot), "WOOTC_FUNNEL_ENDPOINT": ENDPOINT}
        patch = mock.patch.dict(os.environ, env)
        patch.start()
        self.addCleanup(patch.stop)
        self.sent = []

    def count(self, *statuses):
        return self.tool.count_outcome(result(*statuses), self.sent.append)

    def test_off_by_default_sends_nothing(self):
        self.assertFalse(self.tool.count_enabled())
        self.assertFalse(self.count("ok"))
        self.assertEqual(self.sent, [])

    def test_no_answer_and_no_are_off(self):
        self.tool.set_count_enabled(False)
        self.assertFalse(self.count("problem"))
        Path(self.tool.config_path()).write_text("maybe\n")
        self.assertFalse(self.count("problem"))
        self.assertEqual(self.sent, [])

    def test_on_sends_ok_when_every_check_is_ok_or_pending(self):
        self.tool.set_count_enabled(True)
        self.assertTrue(self.count("ok", "pending", "ok"))
        self.assertEqual(self.sent, [f"{ENDPOINT}?p=funnel/app_first_boot_ok&e=true"])

    def test_on_sends_problem_for_a_problem(self):
        self.tool.set_count_enabled(True)
        self.assertTrue(self.count("ok", "problem"))
        self.assertEqual(self.sent, [f"{ENDPOINT}?p=funnel/app_first_boot_problem&e=true"])

    def test_unknown_counts_as_a_problem(self):
        self.tool.set_count_enabled(True)
        self.assertTrue(self.count("ok", "unknown"))
        self.assertEqual(self.sent, [f"{ENDPOINT}?p=funnel/app_first_boot_problem&e=true"])

    def test_only_the_first_boot_is_counted_once(self):
        self.tool.set_count_enabled(True)
        self.assertTrue(self.count("problem"))
        self.assertFalse(self.count("ok"))  # "Check again" in the same boot
        self.boot.write_text("boot-2\n")
        self.assertFalse(self.count("ok"))  # a later boot is not a first boot
        self.assertEqual(len(self.sent), 1)

    def test_a_later_boot_is_not_counted_when_the_switch_is_turned_on_then(self):
        self.assertFalse(self.count("ok"))  # first boot, switch off
        self.tool.set_count_enabled(True)
        self.boot.write_text("boot-2\n")
        self.assertFalse(self.count("ok"))
        self.assertEqual(self.sent, [])

    def test_turning_the_switch_on_in_the_first_boot_counts_it(self):
        self.assertFalse(self.count("ok"))
        self.tool.set_count_enabled(True)
        self.assertTrue(self.count("ok"))
        self.assertEqual(len(self.sent), 1)

    def test_the_switch_text_stays_when_a_save_fails(self):
        note = "the disclosure"
        for turning_on in (True, False):
            self.assertIn(note, self.tool.unsaved_subtitle(note, turning_on))

    def test_a_failed_request_is_ignored_and_not_repeated(self):
        self.tool.set_count_enabled(True)

        def broken(url):
            self.sent.append(url)
            raise OSError("no network")
        self.assertTrue(self.tool.count_outcome(result("ok"), broken))
        self.assertFalse(self.tool.count_outcome(result("ok"), broken))
        self.assertEqual(len(self.sent), 1)

    def test_an_empty_endpoint_or_unreadable_boot_never_sends(self):
        self.tool.set_count_enabled(True)
        with mock.patch.dict(os.environ, {"WOOTC_FUNNEL_ENDPOINT": ""}):
            self.assertFalse(self.count("ok"))
        self.boot.unlink()
        self.assertFalse(self.count("ok"))
        self.assertEqual(self.sent, [])

    def test_json_mode_never_sends(self):
        self.tool.set_count_enabled(True)
        with mock.patch.object(self.tool, "send_count", side_effect=AssertionError("sent")), \
                mock.patch.object(self.tool, "report", return_value=result("problem")), \
                mock.patch("urllib.request.urlopen", side_effect=AssertionError("sent")), \
                mock.patch("sys.stdout"):
            self.assertEqual(self.tool.main(["tool", "--json"]), 0)

    def test_two_threads_in_one_boot_send_once(self):
        self.tool.set_count_enabled(True)
        overlap = threading.Barrier(2, timeout=0.5)

        def slow(url):
            self.sent.append(url)
            try:
                overlap.wait()
            except threading.BrokenBarrierError:
                pass

        threads = [threading.Thread(target=self.tool.count_outcome, args=(result("ok"), slow))
                   for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(len(self.sent), 1)

    def test_a_no_that_cannot_be_stored_stops_the_count(self):
        self.tool.set_count_enabled(True)
        with mock.patch.object(self.tool.os, "replace", side_effect=OSError("read-only")), \
                mock.patch.object(self.tool.os, "remove", side_effect=OSError("read-only")):
            self.assertFalse(self.tool.set_count_enabled(False))
        self.assertEqual(Path(self.tool.config_path()).read_text(), "yes\n")
        self.assertFalse(self.tool.count_enabled())
        self.assertFalse(self.count("problem"))
        self.assertEqual(self.sent, [])

    def test_the_answer_is_stored_and_a_failed_yes_is_reported(self):
        self.assertTrue(self.tool.set_count_enabled(True))
        self.assertTrue(self.tool.count_enabled())
        with mock.patch.object(self.tool.os, "replace", side_effect=OSError("read-only")):
            self.assertFalse(self.tool.set_count_enabled(True))

    def test_a_no_that_cannot_be_written_removes_the_old_yes(self):
        self.tool.set_count_enabled(True)
        with mock.patch.object(self.tool.os, "replace", side_effect=OSError("read-only")):
            self.assertTrue(self.tool.set_count_enabled(False))
        self.assertFalse(Path(self.tool.config_path()).exists())
        self.assertFalse(self.tool.count_enabled())

    def test_the_request_has_only_the_name_and_the_user_agent(self):
        seen = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                seen.append((self.path, self.headers.get("User-Agent")))
                self.send_response(200)
                self.end_headers()

            def log_message(self, *args):
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.tool.set_count_enabled(True)
        endpoint = f"http://127.0.0.1:{server.server_port}/count"
        with mock.patch.dict(os.environ, {"WOOTC_FUNNEL_ENDPOINT": endpoint}):
            self.assertTrue(self.tool.count_outcome(result("ok", "unknown")))
        self.assertEqual(seen, [("/count?p=funnel/app_first_boot_problem&e=true",
                                 "Escape Hatch/app")])


if __name__ == "__main__":
    unittest.main()
