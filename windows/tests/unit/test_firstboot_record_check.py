#!/usr/bin/env python3
"""Controls for the E2E first-boot record comparison (tests/e2e/lib/firstboot_record_check.py)."""
import copy
import importlib.util
import json
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location(
    "firstboot_record_check", ROOT / "tests/e2e/lib/firstboot_record_check.py")
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)

FOLDERS = ("Desktop", "Documents", "Downloads", "Music", "Pictures", "Videos")


def record(folders=FOLDERS, failed=()):
    bindings = [{"source": f"/run/initramfs/wootc-host/Users/wootc/{f}",
                 "target": f"/home/wootc/{f}", "user": "wootc"} for f in folders]
    return {"bootId": "a5e5", "kernel": "7.2.5", "writtenAt": "t",
            "failedUnits": list(failed),
            "bridge": {"boundFolders": len(bindings), "matchedUsers": 1 if bindings else 0,
                       "bitlockerUnlocked": False, "bindings": bindings}}


def converted(*folders):
    return lambda binding: Path(binding["target"]).name in folders


class FirstbootRecord(unittest.TestCase):
    def test_identical_boot_passes(self):
        check.compare(record(), record(), converted())

    def test_folder_converted_since_first_boot_passes(self):
        # Probe 44889931801: the suite converted ~/Music before the check.
        now = record([f for f in FOLDERS if f != "Music"])
        check.compare(record(), now, converted("Music"))

    def test_lost_binding_without_conversion_fails(self):
        now = record([f for f in FOLDERS if f != "Music"])
        with self.assertRaisesRegex(ValueError, "differs from current boot: bridge"):
            check.compare(record(), now, converted())

    def test_converted_folder_still_bound_fails(self):
        with self.assertRaisesRegex(ValueError, "differs from current boot: bridge"):
            check.compare(record(), record(), converted("Music"))

    def test_other_identity_change_fails(self):
        now = record()
        now["bootId"] = "other"
        with self.assertRaisesRegex(ValueError, "differs from current boot: bootId"):
            check.compare(record(), now, converted())

    def test_measurement_time_and_foreign_failed_units_are_not_identity(self):
        now = record(failed=["mcelog.service"])
        now["writtenAt"] = "later"
        check.compare(record(), now, converted())

    def test_failed_wootc_unit_fails(self):
        with self.assertRaisesRegex(ValueError, "wootc units failed: wootc-host-bind.service"):
            check.compare(record(failed=["wootc-host-bind.service"]), record(), converted())

    def test_first_boot_record_is_not_modified(self):
        persisted = record()
        before = copy.deepcopy(persisted)
        check.compare(persisted, record([f for f in FOLDERS if f != "Music"]), converted("Music"))
        self.assertEqual(persisted, before)


class FirstBootAcrossARestart(unittest.TestCase):
    """#265: an image restarts itself during the first boot (Bazzite's hardware
    setup, run 49823320382). The record names boot 1; the check runs in boot 2."""
    FIRST = "2e751fc8-eb91-43c9-b0a6-f759b0e626ae"
    LISTING = ('[{"index":-1,"boot_id":"2e751fc8eb9143c9b0a6f759b0e626ae"},'
               '{"index":0,"boot_id":"b02b9ac2ee1f48608a96940823a343ee"}]')

    def test_oldest_journal_boot_is_the_first_boot(self):
        self.assertEqual(check.first_boot_id(self.LISTING), self.FIRST)

    def test_record_of_the_first_boot_passes_in_a_later_boot(self):
        persisted, now = record(), record()
        persisted["bootId"], now["bootId"] = self.FIRST, "b02b9ac2-ee1f-4860-8a96-940823a343ee"
        check.compare(persisted, now, converted(), first_boot=self.FIRST)

    def test_record_of_a_later_boot_fails(self):
        # The record is written once; a record that names any boot other than
        # the installation's first is not this installation's evidence.
        persisted, now = record(), record()
        persisted["bootId"] = now["bootId"] = "b02b9ac2-ee1f-4860-8a96-940823a343ee"
        with self.assertRaises(ValueError):
            check.compare(persisted, now, converted(), first_boot=self.FIRST)

    def test_other_fields_still_compare_with_the_running_boot(self):
        persisted, now = record(), record()
        persisted["bootId"] = self.FIRST
        now["kernel"] = "7.3.8"
        with self.assertRaises(ValueError):
            check.compare(persisted, now, converted(), first_boot=self.FIRST)

    def test_empty_or_malformed_listing_raises(self):
        for listing in ("[]", '[{"index":0,"boot_id":"xyz"}]'):
            with self.assertRaises(ValueError):
                check.first_boot_id(listing)

    def test_every_differing_field_is_named_with_both_values(self):
        persisted, now = record(), record()
        now["kernel"], now["secureBoot"] = "7.3.8", False
        with self.assertRaises(ValueError) as caught:
            check.compare(persisted, now, converted())
        for part in ("kernel", "7.2.5", "7.3.8", "secureBoot", "null", "false"):
            self.assertIn(part, str(caught.exception))

    def test_a_failed_unit_says_which_boot_it_failed_in(self):
        for persisted, now, where in ((record(failed=["wootc-a.service"]), record(), "recorded boot"),
                                      (record(), record(failed=["wootc-a.service"]), "running boot")):
            with self.assertRaisesRegex(ValueError, "wootc units failed: wootc-a.service.*" + where):
                check.compare(persisted, now, converted())

    def test_native_summary_expects_the_first_boot(self):
        text = (ROOT / "tests/e2e/native-proof.py").read_text()
        self.assertIn("record.get('firstBootId') or current['bootId']", text)
        runner = (ROOT / "tests/e2e/run-e2e.sh").read_text()
        self.assertIn('"${P2_FIRST_BOOT_ID:-${P2_BOOT_ID:-}}"', runner)


class FirstBootStoppedBeforeItsRecord(unittest.TestCase):
    """The image can restart before the first boot is measured. The product then
    measures the next boot (docs/firstboot-evidence.md), and names that one."""
    FIRST = "2e751fc8-eb91-43c9-b0a6-f759b0e626ae"
    SECOND = "b02b9ac2-ee1f-4860-8a96-940823a343ee"
    START = "[wootc-firstboot] phase: firstboot-evidence"
    DONE = "[wootc-firstboot] Phase-2 first-boot health reported: state.json -> healthy (7.2.5), evidence in x"
    RESUMED = "[wootc-firstboot] first-boot evidence already recorded; completing its publication"

    def journal(self, *entries):
        return "\n".join(json.dumps({"_BOOT_ID": boot.replace("-", ""), "MESSAGE": text})
                         for boot, text in entries) + "\n"

    def expected(self, *entries):
        return check.recorded_boot_id(self.FIRST, self.journal(*entries))

    def test_the_boot_that_measured_is_expected(self):
        self.assertEqual(self.expected((self.FIRST, self.START), (self.SECOND, self.START),
                                       (self.SECOND, self.DONE)), self.SECOND)

    def test_a_first_boot_that_reported_stays_expected(self):
        self.assertEqual(self.expected((self.FIRST, self.DONE), (self.SECOND, self.DONE)), self.FIRST)

    def test_a_completed_publication_still_names_the_first_boot(self):
        self.assertEqual(self.expected((self.FIRST, self.START), (self.SECOND, self.RESUMED),
                                       (self.SECOND, self.DONE)), self.FIRST)

    def test_without_a_report_the_first_boot_is_expected(self):
        self.assertEqual(check.recorded_boot_id(self.FIRST, ""), self.FIRST)
        self.assertEqual(self.expected((self.SECOND, self.START)), self.FIRST)

    def test_a_message_that_is_not_text_is_no_report(self):
        listing = json.dumps({"_BOOT_ID": "x", "MESSAGE": [1, 2]}) + "\n" + json.dumps({"MESSAGE": None})
        self.assertEqual(check.recorded_boot_id(self.FIRST, listing), self.FIRST)

    def test_the_product_logs_the_lines_this_reads(self):
        product = (ROOT / "payload/migration/wootc-firstboot-evidence").read_text()
        for line in (check.REPORTED, check.RESUMED):
            self.assertIn('log "' + line, product)


if __name__ == "__main__":
    unittest.main()
