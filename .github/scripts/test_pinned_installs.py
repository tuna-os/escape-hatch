"""A run step names what it installs: an exact version, and a hash for a file (#118).

The `pinned-installs` job of actions-security.yml reports pip installs without a
hash, but it is report-only. This holds the level below it on every change.
"""

import re
import unittest
from pathlib import Path

WORKFLOWS = Path(__file__).resolve().parents[1] / "workflows"
# Options of `pip install` that take the next word as their value.
VALUED = {"-r", "--requirement", "--target", "--retries", "--timeout"}


def unpinned(source):
    """The packages that a `pip install` in the text names without `==`."""
    code = re.sub(r"(?m)^\s*#[^\n]*\n", "", source).replace("\\\n", " ")
    found = []
    for args in re.findall(r"\bpip3?\"? install\b([^\n;&|]*)", code):
        words = iter(args.split())
        for word in words:
            if word in VALUED:
                next(words, None)
            elif not word.startswith("-") and "==" not in word:
                found.append(word)
    return found


class PinnedInstalls(unittest.TestCase):
    def test_every_pip_install_names_exact_versions(self):
        for path in sorted(WORKFLOWS.glob("*.yml")):
            with self.subTest(path.name):
                self.assertEqual(unpinned(path.read_text()), [])

    def test_every_oras_download_is_checked_before_it_is_unpacked(self):
        users = [p for p in sorted(WORKFLOWS.glob("*.yml")) if "tar -xzf oras.tar.gz" in p.read_text()]
        self.assertTrue(users)
        for path in users:
            with self.subTest(path.name):
                checked = r'echo "[0-9a-f]{64}  oras\.tar\.gz" \| sha256sum -c -\n\s*tar -xzf oras\.tar\.gz'
                self.assertTrue(re.search(checked, path.read_text()), "no sha256sum check before tar")

    def test_the_screenshots_publish_job_installs_nothing(self):
        publish = (WORKFLOWS / "screenshots.yml").read_text().split("\n  publish:\n")[1]
        self.assertNotRegex(publish, r"\bpip3? install\b")

    def test_the_parser_sees_the_forms_in_use(self):
        self.assertEqual(unpinned("run: pip install -q --target \"$T/x\" pytest && y\n"), ["pytest"])
        self.assertEqual(unpinned("run: \"$V/bin/pip\" install 'a==1' b || true\n"), ["b"])
        self.assertEqual(unpinned("run: pip install --require-hashes -r r.txt\n# pip install c\n"), [])


if __name__ == "__main__":
    unittest.main()
