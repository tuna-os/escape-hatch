import re
import shlex
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"


def curl_commands(source):
    return re.findall(r"(?m)^[ \t]*curl\b(?:[^\n]*\\\n[ \t]*)*[^\n]*", source)


class WindowsDownloadRetries(unittest.TestCase):
    def assert_download_retries(self, workflow, url_marker):
        source = (WORKFLOWS / workflow).read_text()
        commands = [command for command in curl_commands(source) if url_marker in command]
        self.assertEqual(len(commands), 1, f"expected one curl command for {url_marker}")
        arguments = shlex.split(commands[0].replace("\\\n", " "))
        self.assertIn("--retry", arguments)
        retry_option = arguments.index("--retry")
        self.assertEqual(arguments[retry_option + 1], "5")
        self.assertIn("--retry-all-errors", arguments)

    def test_actionlint_download_retries(self):
        self.assert_download_retries(
            "windows-ci.yml",
            "github.com/rhysd/actionlint/releases/download/",
        )

    def test_jsign_download_retries(self):
        self.assert_download_retries(
            "windows-release.yml",
            "github.com/ebourg/jsign/releases/download/",
        )


if __name__ == "__main__":
    unittest.main()
