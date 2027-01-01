"""T2 evidence counts only for the current image digest, and only while fresh (#1163)."""

import copy
import json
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

    def test_no_gating_record_gives_no_job(self):
        self.assertEqual([], jobs(catalog=with_entry(gating=[])))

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

    def test_missing_or_null_gating_gives_no_job(self):
        self.assertEqual([], jobs(catalog=with_entry(gating=None)))
        catalog = copy.deepcopy(CATALOG)
        del catalog["entries"][0]["gating"]
        self.assertEqual([], jobs(catalog=catalog))


if __name__ == "__main__":
    unittest.main()
