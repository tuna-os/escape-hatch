"""Every job has a cap, and no cap is tight enough to kill a healthy run (#359).

The timeout audit of tuna-os/ci checks that a cap exists and is not too high.
This checks the other side: about 1.5x p95 of a short job is 5 minutes, which
a cold cache or a slow mirror can use up. The floors depend on what a job does.
"""

import re
import unittest
from pathlib import Path

WORKFLOWS = Path(__file__).resolve().parents[1] / "workflows"

# (what the job does, pattern in the job, lowest cap in minutes)
FLOORS = (
    # A release that is stopped can stay half published.
    ("creates a release", r"\bgh release create\b", 60),
    # Most install Fedora packages. In run 50958855637 a slow mirror kept one such
    # build busy for over 46 minutes, until a tighter cap stopped it.
    ("runs containers", r"/podman-runtime\b|\b(?:podman|docker) (?:build|run)\b", 60),
    ("publishes the WinUI app", r"\bdotnet publish\b", 30),
    ("builds with Swift", r"\bswift (?:build|test)\b", 20),
    # deploy-pages alone waits up to 10 minutes.
    ("publishes", r"\bgit\b[^\n]* push\b|/deploy-pages@|\bgh release (?:upload|edit)\b", 15),
    ("runs on macOS", r"(?m)^    runs-on: macos-", 15),
    ("runs on Windows", r"(?m)^    runs-on: windows-", 10),
    ("compiles", r"\b(?:cargo|go|dotnet) (?:build|test|install)\b", 10),
    (
        "downloads tools",
        r"\bapt-get\b[^\n]* install\b|\bpip3? install\b|\bgh extension install\b"
        r"|uses: docker://|/zizmor-action@",
        10,
    ),
)

# Capped before the floors, and #359 only adds or lowers caps.
OLDER_CAPS = {"iso-builder-ci.yml: qualification-contract"}


def jobs(source):
    """Yield (name, text) of each job, as written in this repository's style."""
    body = re.split(r"(?m)^jobs:[^\n]*\n", source, maxsplit=1)[1]
    parts = re.split(r"(?m)^  ([\w-]+):[^\n]*\n", body)
    return list(zip(parts[1::2], parts[2::2]))


def without_comments(text):
    return re.sub(r"(?m)^\s*#[^\n]*\n", "", text)


def too_low(text):
    """The floors that the fixed cap of a job is below."""
    cap = re.search(r"(?m)^    timeout-minutes: (\d+)\b", text)
    if not cap:
        return []  # An expression picks the cap for each run.
    code = without_comments(text)
    return [
        f"{what}: {cap[1]} < {floor}"
        for what, pattern, floor in FLOORS
        if int(cap[1]) < floor and re.search(pattern, code)
    ]


class JobTimeouts(unittest.TestCase):
    def own_jobs(self):
        """Each job that does not call a reusable workflow."""
        found = [
            (f"{path.name}: {name}", text)
            for path in sorted(WORKFLOWS.glob("*.y*ml"))
            for name, text in jobs(path.read_text())
            if not re.search(r"(?m)^    uses: ", text)
        ]
        self.assertGreater(len(found), 100, "the job parser lost jobs")
        return found

    def test_every_job_has_a_cap(self):
        for name, text in self.own_jobs():
            with self.subTest(name):
                self.assertRegex(text, r"(?m)^    timeout-minutes: \S")

    def test_no_cap_is_below_the_floor_for_its_work(self):
        for name, text in self.own_jobs():
            if name in OLDER_CAPS:
                continue
            with self.subTest(name):
                self.assertEqual(too_low(text), [])

    def test_a_cap_above_60_says_what_is_known_of_its_p95(self):
        for name, text in self.own_jobs():
            cap = re.search(r"((?:^    #[^\n]*\n)*)^    timeout-minutes: (\d+)", text, re.M)
            if cap and int(cap[2]) > 60:
                with self.subTest(name):
                    self.assertIn("p95", cap[1])

    def test_the_intel_install_wait_ends_inside_its_job(self):
        # The boot script waits an hour by default. A job that is stopped first
        # loses the script's own diagnosis. Leave an hour for the build before it:
        # with a slow Fedora mirror it was not done after 46 minutes.
        text = dict(jobs((WORKFLOWS / "macos-bootstrap-x86_64.yml").read_text()))["build-and-boot"]
        cap = int(re.search(r"(?m)^    timeout-minutes: (\d+)", text)[1])
        wait = re.search(r"(?m)^ +INSTALL_TIMEOUT: \D?(\d+)", text)
        self.assertLessEqual(int(wait[1]) if wait else 3600, (cap - 60) * 60)

    def test_a_floor_ignores_comments_and_expression_caps(self):
        job = "    timeout-minutes: {}\n    steps:\n      {}- run: swift test\n"
        self.assertTrue(too_low(job.format("5", "")))
        self.assertFalse(too_low(job.format("20", "")))
        self.assertFalse(too_low(job.format("5", "# ")))
        self.assertFalse(too_low(job.format("${{ inputs.cap }}", "")))


if __name__ == "__main__":
    unittest.main()
