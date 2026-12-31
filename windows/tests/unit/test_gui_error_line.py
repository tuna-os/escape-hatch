#!/usr/bin/env python3
"""The GUI install failure names the app's error (#949): wootc_drive_error_line
turns the guest's text into one safe line."""
import json
from pathlib import Path
import subprocess
import unittest

E2E = Path(__file__).resolve().parents[1] / 'e2e'


def line(error):
    out = subprocess.run(['bash', '-c', 'source "$1/lib/result-runner.sh"; wootc_drive_error_line "$2"', '_',
                          str(E2E), json.dumps({'error': error})], capture_output=True, text=True, check=True)
    return out.stdout


class GuiErrorLineTests(unittest.TestCase):
    def test_one_line_without_control_characters(self):
        self.assertEqual(line('signature check failed:\r\n\t\x1b[31mtoo large\x00\x07'),
                         'signature check failed: [31mtoo large')

    def test_cut_to_500_characters(self):
        got = line('word ' * 400)
        self.assertLessEqual(len(got), 500)
        self.assertGreater(len(got), 400)

    def test_shell_text_stays_text(self):
        text = '$(echo run) `id` ${HOME} %s'
        self.assertEqual(line(text), text)

    def test_the_fixture_password_is_removed(self):
        self.assertNotIn('wootc-test-123!', line('bad password wootc-test-123!'))

    def test_the_failure_message_carries_it(self):
        run = (E2E / 'run-e2e.sh').read_text()
        self.assertIn('fail "GUI install pipeline surfaced an error: $(wootc_drive_error_line "$drive_state")"', run)


if __name__ == '__main__':
    unittest.main()
