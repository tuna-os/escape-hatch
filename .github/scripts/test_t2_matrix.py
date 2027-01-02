"""T2 evidence counts only for the current image digest, and only while fresh (#1163)."""

import copy
import json
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

import t2_matrix as m

CATALOG = json.loads(Path(__file__).with_name("t2_catalog_fixture.json").read_text(encoding="utf-8"))
CHECK = CATALOG["entries"][0]["check"]
DIGEST = CHECK["digest"]
NOW = datetime(2027, 1, 10, tzinfo=timezone.utc)
OTHER, AMD64, ARM64 = ("sha256:" + n * 64 for n in "234")
# The raw manifest of a multi-platform tag, and of a single image.
INDEX = {"manifests": [{"digest": AMD64, "platform": {"os": "linux", "architecture": "amd64"}},
                       {"digest": ARM64, "platform": {"os": "linux", "architecture": "arm64"}}]}
SINGLE = {"config": {}, "layers": []}


def bootc_status(digest):
    return json.dumps({"status": {"booted": {"image": {"imageDigest": digest}}}})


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
        records = m.record(DIGEST, DIGEST, DIGEST, passed, NOW - timedelta(hours=1), booted=DIGEST)
        return jobs(*json.loads(json.dumps(records)))[0]["evidence"]

    def test_round_trip(self):
        self.assertEqual("current", self.round_trip(True))
        self.assertEqual("failed", self.round_trip(False))

    def test_the_record_names_the_cell(self):
        self.assertEqual([result(age=timedelta())], m.record(DIGEST, DIGEST, DIGEST, True, NOW, booted=DIGEST))

    def test_refuses_an_empty_job_digest(self):
        for digest in ("", None):
            with self.assertRaises(ValueError):
                m.record(digest, digest, digest, True, NOW, booted=digest)

    def test_a_failed_run_needs_a_tag_that_did_not_move(self):
        # A failed guest may never have booted: the booted digest does not help.
        for before, after in ((OTHER, DIGEST), (DIGEST, OTHER), ("", DIGEST), (DIGEST, "")):
            with self.assertRaises(ValueError):
                m.record(DIGEST, before, after, False, NOW, booted=DIGEST, manifest=SINGLE)

    def test_a_pass_records_the_image_that_booted(self):
        for booted, manifest in ((AMD64, INDEX), (DIGEST, INDEX), (DIGEST, SINGLE), (DIGEST, None)):
            records = m.record(DIGEST, DIGEST, OTHER, True, NOW, booted=booted, manifest=manifest)
            self.assertEqual([result(age=timedelta())], records, (booted, manifest))

    def test_a_pass_of_another_image_is_refused(self):
        # An unmoved tag does not prove what the VM booted.
        for booted, manifest in ((OTHER, INDEX), (ARM64, INDEX), (AMD64, SINGLE), (AMD64, None), (None, INDEX)):
            with self.assertRaises(ValueError) as raised:
                m.record(DIGEST, DIGEST, DIGEST, True, NOW, booted=booted, manifest=manifest)
            for value in (DIGEST, repr(booted)):
                self.assertIn(value, str(raised.exception))

    def run_record(self, e2e, step, *domains, after=DIGEST, flake="", booted=bootc_status(AMD64),
                   manifest=INDEX):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "jobs.json").write_text(json.dumps(api_jobs(step)))
            (root / "manifest.json").write_text(json.dumps(manifest))
            (root / "run-e2e.current").write_text("run_id=r1\nstatus=exited\n")
            (root / "r1").mkdir()
            (root / "r1" / "results.jsonl").write_text("".join(json.dumps(r) + "\n" for r in ledger(*domains)))
            if booted is not None:
                (root / "r1" / m.BOOTED_IMAGE).write_text(booted)
            return subprocess.run([sys.executable, m.__file__, "record", DIGEST, DIGEST, after, e2e, flake,
                                   str(root / "jobs.json"), directory, str(root / "manifest.json")],
                                  capture_output=True, text=True, check=False)

    def assert_written(self, done, passed):
        self.assertEqual(0, done.returncode, done.stderr)
        [record] = json.loads(done.stdout)
        self.assertEqual((DIGEST, passed), (record["digest"], record["passed"]))

    def assert_refused(self, done, *shown):
        self.assertNotEqual(0, done.returncode)
        self.assertEqual("", done.stdout)
        for value in shown:
            self.assertIn(value, done.stderr)

    def test_command_line(self):
        self.assert_written(self.run_record("success", "success"), True)
        self.assert_written(self.run_record("failure", "failure", "product", booted=None), False)
        for done in (self.run_record("failure", "failure", "product", flake="qga-channel-lost"),
                     self.run_record("failure", "skipped")):
            self.assertEqual((0, ""), (done.returncode, done.stdout), done.stderr)

    def test_a_moved_tag_does_not_discard_a_pass(self):
        self.assert_written(self.run_record("success", "success", after=OTHER), True)
        self.assert_written(self.run_record("success", "success", after=OTHER, booted=bootc_status(DIGEST),
                                            manifest=SINGLE), True)

    def test_a_pass_without_the_booted_job_image_is_refused(self):
        self.assert_refused(self.run_record("success", "success", after=OTHER, booted=bootc_status(ARM64)),
                            DIGEST, ARM64, OTHER)
        for booted in (None, "", "not json", "[]", "{}", bootc_status(None), '{"status": {"booted": null}}'):
            self.assert_refused(self.run_record("success", "success", booted=booted), DIGEST, "None")

    def test_a_failed_run_with_a_moved_tag_is_refused(self):
        self.assert_refused(self.run_record("failure", "failure", "product", after=OTHER), DIGEST, OTHER)


def api_jobs(conclusion):
    """The jobs of a run, as the GitHub API lists them."""
    steps = [] if conclusion is None else [{"name": m.HARNESS_STEP + " (full install)", "conclusion": conclusion}]
    return {"jobs": [{"name": "plan", "steps": []}, {"name": "e2e / e2e", "steps": steps}]}


def assertion(name, domain):
    return {"kind": "assertion", "domain": domain, "assertionId": name, "status": "passed"}


# Windows staged the handoff: the run reached the point where the image is used.
HANDOFF = assertion("layer-windows-oem", "product")
RESET = assertion("layer-fixture-reset", "infrastructure")


def failure(domain, message="Phase 2 Linux system did not boot"):
    return {"kind": "failure", "domain": domain, "message": message}


def ledger(*failures, reached=(RESET, HANDOFF)):
    rows = [failure(f) if f in ("product", "runner", "infrastructure") else f for f in failures]
    return [{"kind": "started"}, *reached, *rows, {"kind": "terminal"}]


class Verdict(unittest.TestCase):
    def verdict(self, e2e, step, *failures, flake="", **run):
        return m.verdict(e2e, api_jobs(step), flake, ledger(*failures, **run))

    def test_pass(self):
        self.assertIs(True, self.verdict("success", "success"))

    def test_a_product_failure_counts_against_the_image(self):
        for domains in (("product",), ("runner", "product"), ("infrastructure", "product")):
            self.assertIs(False, self.verdict("failure", "failure", *domains), domains)

    def test_an_untyped_failure_says_nothing(self):
        # "runner" is the domain of an untyped fail. Its cause is not known.
        for reached in ((), (RESET,), (RESET, HANDOFF)):
            self.assertIsNone(self.verdict("failure", "failure", "runner", reached=reached), reached)

    def test_a_registry_outage_says_nothing(self):
        rows = (failure("runner", "Deployer error: [ 41.2] [wootc] [FAIL] deployer failed with status 1; "
                                  "rebooting to Windows in 30s"),
                failure("runner", "Deployment FAILED after 2m"))
        self.assertIsNone(self.verdict("failure", "failure", *rows))

    def test_a_flake_says_nothing(self):
        for flake in ("qga-channel-lost", "serial-feed-lost"):
            self.assertIsNone(self.verdict("failure", "failure", "product", flake=flake))

    def test_a_run_that_stopped_outside_the_harness_says_nothing(self):
        # A native build, KVM, apt or an upload failed.
        for step in (None, "skipped", "cancelled", "success"):
            self.assertIsNone(self.verdict("failure", step, "product"), step)
        for e2e, step in (("cancelled", "failure"), ("skipped", "skipped"), ("success", "skipped")):
            self.assertIsNone(self.verdict(e2e, step, "product"), (e2e, step))

    def test_an_infrastructure_failure_of_the_harness_says_nothing(self):
        self.assertIsNone(self.verdict("failure", "failure", "infrastructure"))
        self.assertIsNone(self.verdict("failure", "failure", "runner", "infrastructure"))

    def test_no_classified_failure_says_nothing(self):
        self.assertIsNone(self.verdict("failure", "failure"))
        self.assertIsNone(m.verdict("failure", api_jobs("failure"), "", []))


def job(name, start, end, conclusion="success"):
    return {"name": name, "conclusion": conclusion, "started_at": start, "completed_at": end}


JOBS = {"jobs": [job("plan", "2027-01-10T00:00:00Z", "2027-01-10T00:00:30Z"),
                 job("e2e", "2027-01-10T00:01:00Z", "2027-01-10T00:31:01Z", "failure"),
                 {"name": "record", "conclusion": None, "started_at": "2027-01-10T00:32:00Z", "completed_at": None}]}


class Cost(unittest.TestCase):
    def test_totals_and_rounding_per_job(self):
        cost = m.cost(JOBS)
        self.assertEqual(["plan", "e2e"], [j["name"] for j in cost["jobs"]])
        self.assertEqual(["success", "failure"], [j["conclusion"] for j in cost["jobs"]])
        self.assertEqual([0.5, 30 + 1 / 60], [j["minutes"] for j in cost["jobs"]])
        self.assertAlmostEqual(30.5 + 1 / 60, cost["job_minutes"])
        self.assertEqual(1 + 31, cost["billed_minutes"])
        self.assertAlmostEqual(31.0166666, cost["wall_clock_minutes"], places=4)
        self.assertFalse(cost["gating"])
        self.assertEqual("vm", cost["evidence"])

    def test_no_completed_job_costs_nothing(self):
        cost = m.cost({"jobs": JOBS["jobs"][2:]})
        self.assertEqual((0, 0, 0), (cost["job_minutes"], cost["billed_minutes"], cost["wall_clock_minutes"]))

    def test_the_command_prints_the_cost(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "jobs.json"
            path.write_text(json.dumps(JOBS), encoding="utf-8")
            out = subprocess.run([sys.executable, str(Path(m.__file__)), "cost", str(path)],
                                 check=True, capture_output=True, text=True).stdout
        self.assertEqual(32, json.loads(out)["billed_minutes"])


class Wiring(unittest.TestCase):
    """The names that the workflows and the script must share."""

    def read(self, name):
        return (Path(__file__).parents[1] / "workflows" / name).read_text(encoding="utf-8")

    def test_the_harness_step_exists(self):
        self.assertEqual(1, self.read("windows-e2e-hosted.yml").count("- name: " + m.HARNESS_STEP))

    def test_the_record_job_reads_the_flake_verdict(self):
        source = self.read("t2-golden-path.yml")
        self.assertIn("FLAKE: ${{ needs.e2e.outputs.flake_verdict }}", source)
        self.assertIn('"$FLAKE"', source)

    def test_the_harness_writes_the_booted_image(self):
        harness = Path(__file__).parents[2] / "windows" / "tests" / "e2e" / "run-e2e.sh"
        self.assertIn(f'> "$ARTIFACT_DIR/{m.BOOTED_IMAGE}" 2>/dev/null || true', harness.read_text(encoding="utf-8"))
        self.assertIn(m.BOOTED_IMAGE, self.read("t2-golden-path.yml"))

    def test_the_record_job_reads_the_evidence_of_a_pass(self):
        source = self.read("t2-golden-path.yml")
        self.assertNotIn("if: needs.e2e.result == 'failure'", source)
        self.assertIn('skopeo inspect --raw "docker://${IMAGE%:*}@$DIGEST"', source)

    def test_the_record_job_uploads_the_cost_even_without_a_result(self):
        source = self.read("t2-golden-path.yml")
        self.assertIn("t2_matrix.py cost", source)
        self.assertIn("name: t2-cost-${{ github.run_id }}-${{ github.run_attempt }}", source)
        upload = source[source.index("uses: actions/upload-artifact", source.index("Measure the cost")):]
        self.assertNotIn("written", upload.split("- ")[0])
        self.assertLess(source.index("t2_matrix.py cost"), source.index("t2_matrix.py record \"$DIGEST\""))


if __name__ == "__main__":
    unittest.main()
