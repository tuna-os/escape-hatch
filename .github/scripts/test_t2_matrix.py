"""T2 evidence counts only for the current image digest, and only while fresh (#1163)."""

import copy
import json
import subprocess
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

import t2_matrix as m

CATALOG = json.loads(Path(__file__).with_name("t2_catalog_fixture.json").read_text(encoding="utf-8"))
CHECK = CATALOG["entries"][0]["check"]
DIGEST = CHECK["digest"]
NOW = datetime(2027, 1, 10, tzinfo=timezone.utc)


def result(age=timedelta(days=1), **changes):
    return {"listing": "tuna-os/bonito-gnome", "startingOS": "windows", "path": "keep",
            "digest": DIGEST, "passed": True, "finishedAt": (NOW - age).isoformat(), **changes}


def jobs(*results, catalog=CATALOG):
    return m.matrix(catalog, list(results), NOW)["jobs"]


def with_entry(**changes):
    catalog = copy.deepcopy(CATALOG)
    catalog["entries"][0].update(changes)
    return catalog


class Matrix(unittest.TestCase):
    def evidence(self, *results):
        return jobs(*results)[0]["evidence"]

    def test_one_job_for_the_golden_path(self):
        self.assertEqual([{"listing": "tuna-os/bonito-gnome", "startingOS": "windows", "path": "keep",
                           "digest": DIGEST, "evidence": "missing"}], jobs())
        self.assertFalse(m.matrix(CATALOG, [], NOW)["gating"])

    def test_the_job_does_not_depend_on_gating_records(self):
        # gating[] holds real-hardware claims. It does not choose what a VM runs.
        without = copy.deepcopy(CATALOG)
        del without["entries"][0]["gating"]
        for catalog in (with_entry(gating=[]), with_entry(gating=None), without):
            self.assertEqual(jobs(), jobs(catalog=catalog))

    def test_no_golden_path_entry_gives_no_job(self):
        self.assertEqual([], jobs(catalog=with_entry(owner="other")))

    def test_current(self):
        self.assertEqual("current", self.evidence(result()))

    def test_stale(self):
        self.assertEqual("stale", self.evidence(result(age=m.MAX_AGE + timedelta(seconds=1))))
        self.assertEqual("stale", self.evidence(result(age=-timedelta(days=1))))

    def test_changed_digest(self):
        self.assertEqual("digest-changed", self.evidence(result(digest="sha256:" + "2" * 64)))

    def test_another_cell_is_not_evidence(self):
        for change in ({"listing": "other/bonito-gnome"}, {"startingOS": "linux"}, {"path": "replace"}):
            self.assertEqual("missing", self.evidence(result(**change)), change)

    def test_the_newest_run_of_the_digest_decides(self):
        old, failed = result(age=timedelta(days=2)), result(passed=False)
        self.assertEqual("failed", self.evidence(failed, old))
        self.assertEqual("failed", self.evidence(result(passed="false")))

    def test_unknown_digest_is_never_current(self):
        # Bootables publishes null for a listing that has no check result.
        for check in (None, {}, {**CHECK, "ok": False}, {**CHECK, "digest": None}):
            self.assertEqual("digest-unknown", jobs(result(), catalog=with_entry(check=check))[0]["evidence"], check)

    def test_an_old_check_does_not_confirm_the_digest(self):
        def evidence(checked_at):
            catalog = with_entry(check={**CHECK, "checkedAt": checked_at})
            return jobs(result(), catalog=catalog)[0]["evidence"]

        self.assertEqual("current", evidence("2027-01-08T00:00:00Z"))
        for checked_at in ("2027-01-07T23:59:59Z", None, "yesterday"):
            self.assertEqual("digest-unknown", evidence(checked_at), checked_at)


class Record(unittest.TestCase):
    def round_trip(self, passed):
        records = m.record(DIGEST, DIGEST, DIGEST, passed, NOW - timedelta(hours=1))
        return jobs(*json.loads(json.dumps(records)))[0]["evidence"]

    def test_round_trip(self):
        self.assertEqual("current", self.round_trip(True))
        self.assertEqual("failed", self.round_trip(False))

    def test_the_record_names_the_cell(self):
        self.assertEqual([result(age=timedelta())], m.record(DIGEST, DIGEST, DIGEST, True, NOW))

    def test_refuses_an_empty_job_digest(self):
        for digest in ("", None):
            with self.assertRaises(ValueError):
                m.record(digest, digest, digest, True, NOW)

    def test_refuses_an_image_that_is_not_the_job_digest(self):
        other = "sha256:" + "2" * 64
        for before, after in ((other, DIGEST), (DIGEST, other), ("", DIGEST), (DIGEST, "")):
            for passed in (True, False):
                with self.assertRaises(ValueError):
                    m.record(DIGEST, before, after, passed, NOW)

    def test_command_line(self):
        def run(*args):
            return subprocess.run([sys.executable, m.__file__, "record", *args], capture_output=True, text=True)

        for word, passed in (("true", True), ("false", False)):
            done = run(DIGEST, DIGEST, DIGEST, word)
            self.assertEqual(0, done.returncode, done.stderr)
            self.assertIs(passed, json.loads(done.stdout)[0]["passed"])
        for args in ((DIGEST, DIGEST, "sha256:" + "2" * 64, "true"), (DIGEST, DIGEST, DIGEST, "cancelled")):
            done = run(*args)
            self.assertNotEqual(0, done.returncode, args)
            self.assertEqual("", done.stdout)


if __name__ == "__main__":
    unittest.main()
