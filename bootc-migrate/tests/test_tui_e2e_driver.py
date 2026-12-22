"""Unit tests for the TUI E2E driver's screen-wait behavior."""

import importlib.util
import unittest
from pathlib import Path
from unittest import mock

DRIVER_PATH = Path(__file__).with_name("tui-e2e-driver.py")
SPEC = importlib.util.spec_from_file_location("tui_e2e_driver", DRIVER_PATH)
driver_module = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(driver_module)


class TuiWaitTests(unittest.TestCase):
    def make_driver(self, screen_text):
        driver = driver_module.TuiDriver.__new__(driver_module.TuiDriver)
        driver.screen = driver_module.Screen(driver_module.COLS, driver_module.ROWS)
        driver.screen.feed(screen_text.encode())
        driver.snapshot_dir = ""
        driver.snapshot_count = 0
        driver.pid = 123
        driver.exit_code = None
        driver.child_reaped = False
        driver._drain = lambda _timeout: self.fail("waited after a screen was already visible")
        driver._poll_exit = lambda: None

        def fail(message):
            raise RuntimeError(message)

        driver.fail = fail
        return driver

    def test_expect_aborts_when_migration_failed_screen_appears(self):
        driver = self.make_driver("Migration Failed")

        with self.assertRaisesRegex(RuntimeError, "migration failed"):
            driver.expect("Migration Complete", 30, "migration completion")

    def test_expect_aborts_when_the_running_screen_reports_failure(self):
        # The running screen stays up after a failed run, until Enter: only
        # its footer says so (PR #519 waited 35 minutes on it).
        driver = self.make_driver("Phase 2 \u00b7 OCI pull\r\n \u2717 Failed ")

        with self.assertRaisesRegex(RuntimeError, "migration failed"):
            driver.expect("Complete \u2014 press Enter", 30, "completion signal")

    def test_press_until_aborts_when_migration_failed_screen_appears(self):
        driver = self.make_driver("Migration Failed")
        driver.send = lambda _keys, _label: None

        with self.assertRaisesRegex(RuntimeError, "migration failed"):
            driver.press_until(
                driver_module.ENTER, "Migration Complete", 20, "running -> complete"
            )

    def test_expected_failure_screen_remains_a_successful_match(self):
        driver = self.make_driver("Migration Failed")
        driver.send = lambda _keys, _label: None
        driver._drain = lambda _timeout: True
        driver.snapshot = lambda _label: None

        self.assertEqual(
            driver.press_until(
                driver_module.ENTER, "Migration Failed", 1, "running -> failed"
            ),
            0,
        )

    def test_expect_reports_child_exit_code_instead_of_waiting_for_timeout(self):
        driver = self.make_driver("")
        driver._poll_exit = driver_module.TuiDriver._poll_exit.__get__(driver)
        driver._drain = lambda _timeout: True

        with mock.patch.object(
            driver_module.os, "waitpid", return_value=(driver.pid, 7 << 8)
        ):
            with self.assertRaisesRegex(RuntimeError, r"exited with status 7"):
                driver.expect("Migration Complete", 30, "migration completion")

    def test_expect_retries_waitpid_after_pty_eof_race(self):
        driver = self.make_driver("")
        driver._poll_exit = driver_module.TuiDriver._poll_exit.__get__(driver)
        driver._drain = lambda _timeout: False
        waitpid = mock.Mock(
            side_effect=[(0, 0), (0, 0), (driver.pid, 9 << 8)]
        )

        with (
            mock.patch.object(driver_module.os, "waitpid", waitpid),
            mock.patch.object(driver_module.time, "sleep"),
        ):
            with self.assertRaisesRegex(RuntimeError, r"exited with status 9"):
                driver.expect("Migration Complete", 30, "migration completion")

        self.assertEqual(waitpid.call_count, 3)

    def test_fail_does_not_signal_child_after_it_was_reaped(self):
        driver = self.make_driver("")
        driver._poll_exit = driver_module.TuiDriver._poll_exit.__get__(driver)
        driver.fail = driver_module.TuiDriver.fail.__get__(driver)
        driver.save_transcript = lambda: None

        with (
            mock.patch.object(
                driver_module.os, "waitpid", return_value=(driver.pid, 7 << 8)
            ),
            mock.patch.object(driver_module.os, "kill") as kill,
        ):
            driver._poll_exit()
            with self.assertRaises(SystemExit):
                driver.fail("child already exited")

        kill.assert_not_called()


if __name__ == "__main__":
    unittest.main()
