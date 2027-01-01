"""T2 evidence counts only for the current image digest, and only while fresh (#1163)."""

import copy
import json
import re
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
        def run(e2e, step, *domains, after=DIGEST, flake=""):
            with tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                (root / "jobs.json").write_text(json.dumps(api_jobs(step)))
                (root / "run-e2e.current").write_text("run_id=r1\nstatus=exited\n")
                (root / "r1").mkdir()
                (root / "r1" / "results.jsonl").write_text("".join(json.dumps(r) + "\n" for r in ledger(*domains)))
                return subprocess.run([sys.executable, m.__file__, "record", DIGEST, DIGEST, after, e2e, flake,
                                       str(root / "jobs.json"), directory],
                                      capture_output=True, text=True, check=False)

        for done, passed in ((run("success", "success"), True), (run("failure", "failure", "product"), False)):
            self.assertEqual(0, done.returncode, done.stderr)
            self.assertIs(passed, json.loads(done.stdout)[0]["passed"])
        for done in (run("failure", "failure", "product", flake="qga-channel-lost"), run("failure", "skipped")):
            self.assertEqual((0, ""), (done.returncode, done.stdout), done.stderr)
        done = run("success", "success", after="sha256:" + "2" * 64)
        self.assertNotEqual(0, done.returncode)
        self.assertEqual("", done.stdout)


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

    def test_the_harness_failed_on_the_image(self):
        # "runner" is the domain of an untyped fail, for example "did not boot".
        for domains in (("product",), ("runner",), ("infrastructure", "product")):
            self.assertIs(False, self.verdict("failure", "failure", *domains), domains)

    def test_an_untyped_failure_before_the_handoff_says_nothing(self):
        # For example QEMU did not start, or Windows setup did not complete.
        for reached in ((), (RESET,)):
            self.assertIsNone(self.verdict("failure", "failure", "runner", reached=reached), reached)

    def test_every_known_failure_of_the_image_counts(self):
        for marker in m.IMAGE_FAILURES:
            self.assertIs(False, self.verdict("failure", "failure", failure("runner", marker + ": detail")), marker)

    def test_any_other_untyped_failure_says_nothing(self):
        # The host, the harness, the Windows fixture or the guest agent.
        for message in ("Runner disk is FULL: only 2 GiB free", "Windows OEM setup failed:",
                        "Cannot verify user data: the Phase-2 guest agent never answered", "A new harness failure"):
            rows = (failure("runner", message),)
            self.assertIsNone(self.verdict("failure", "failure", *rows), message)
            self.assertIs(False, self.verdict("failure", "failure", "product", *rows), message)

    def test_the_first_untyped_failure_is_the_cause(self):
        host = failure("runner", "Windows OEM setup failed (read through QGA):")
        after = failure("runner", "Deployment did not complete within 90 minutes")
        self.assertIsNone(self.verdict("failure", "failure", host, after))
        self.assertIs(False, self.verdict("failure", "failure", after, host))

    def test_the_windows_ui_check_says_nothing_unless_it_is_a_product_failure(self):
        rows = (failure("runner", "Native return UIA/framebuffer observation timed out after 900s"),
                failure("runner", "Control-panel proof: the installed native shell did not render "
                                  "this boot's observed facts"))
        self.assertIsNone(self.verdict("failure", "failure", *rows))
        self.assertIs(False, self.verdict("failure", "failure", "product", *rows))

    def test_a_crash_of_the_harness_says_nothing(self):
        # wootc_report_abort in lib/result-runner.sh writes this form.
        crash = failure("runner", 'qga_powershell "$x" (exit 1) during: Schedule Phase 2')
        self.assertIsNone(self.verdict("failure", "failure", crash))
        self.assertIs(False, self.verdict("failure", "failure", "runner", crash))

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


class Wiring(unittest.TestCase):
    """The names that the workflows and the script must share."""

    def read(self, name):
        return (Path(__file__).parents[1] / "workflows" / name).read_text(encoding="utf-8")

    def test_the_harness_step_exists(self):
        self.assertEqual(1, self.read("windows-e2e-hosted.yml").count("- name: " + m.HARNESS_STEP))

    HARNESS = Path(__file__).parents[2] / "windows" / "tests" / "e2e"

    def test_the_harness_writes_what_the_script_reads(self):
        source = (self.HARNESS / "run-e2e.sh").read_text(encoding="utf-8")
        for marker in m.IMAGE_FAILURES:
            self.assertIn('fail "' + marker, source)
        self.assertIn("wootc_layer_oem ", source)
        layers = (self.HARNESS / "lib" / "layer-evidence.sh").read_text(encoding="utf-8")
        self.assertIn("assertion product " + m.HANDOFF.removeprefix("layer-"), layers)

    def test_no_failure_of_the_windows_ui_check_counts_against_the_image(self):
        # With gui_install false the run ends in verify_oem_native_summary.
        messages = []
        for name in ("oem-native-summary.sh", "native-proof.sh"):
            source = (self.HARNESS / "lib" / name).read_text(encoding="utf-8")
            messages += re.findall(r'(?<![\w])fail "([^"$]+)', source)
        self.assertIn("Independent first-boot UI facts unavailable", messages)
        for message in messages:
            self.assertFalse(message.startswith(m.IMAGE_FAILURES), message)

    def test_the_record_job_reads_the_flake_verdict(self):
        source = self.read("t2-golden-path.yml")
        self.assertIn("FLAKE: ${{ needs.e2e.outputs.flake_verdict }}", source)
        self.assertIn('"$FLAKE"', source)


if __name__ == "__main__":
    unittest.main()
