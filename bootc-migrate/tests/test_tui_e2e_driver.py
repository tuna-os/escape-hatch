"""Unit tests for the TUI E2E driver's screen-wait behavior."""

import importlib.util
import unittest
from pathlib import Path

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
        driver._drain = lambda _timeout: self.fail("waited after a screen was already visible")

        def fail(message):
            raise RuntimeError(message)

        driver.fail = fail
        return driver

    def test_expect_aborts_when_migration_failed_screen_appears(self):
        driver = self.make_driver("Migration Failed")

        with self.assertRaisesRegex(RuntimeError, "migration failed"):
            driver.expect("Migration Complete", 30, "migration completion")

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


if __name__ == "__main__":
    unittest.main()
