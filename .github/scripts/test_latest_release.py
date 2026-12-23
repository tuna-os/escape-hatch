"""GitHub's `latest` release is always one of Escape Hatch (media-writer-v*).

This repository also releases the Windows installers (v*) and bootc-migrate
(bootc-migrate-v*), but it has one `latest`. iso.tunaos.org, README.md and the
app pages link releases/latest/download/<app file>. When another release is
`latest`, each of these links is a 404.
"""

import json
import os
import re
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"
APP_RELEASE = "release.yml"

# Answers the calls of the step from files, and records each call.
GH = r"""#!/usr/bin/env python3
import json, os, subprocess, sys
args = sys.argv[1:]
with open("calls", "a") as log:
    log.write(" ".join(args) + "\n")
state = json.load(open("state.json"))
if args[0] != "api":
    sys.exit(0)
if "PATCH" in args:
    path = next(a for a in args if a.startswith("repos/"))
    state["latest"] = next(r["tag_name"] for r in state["releases"] if str(r["id"]) == path.rsplit("/", 1)[1])
    json.dump(state, open("state.json", "w"))
    sys.exit(0)
path = next(a for a in args if a.startswith("repos/"))
answer = {"tag_name": state["latest"]} if path.endswith("/releases/latest") else state["releases"]
query = args[args.index("--jq") + 1]
sys.exit(subprocess.run(["jq", "-r", query], input=json.dumps(answer), text=True).returncode)
"""


def code(source):
    """The text without its comment lines, and with continued lines joined."""
    return re.sub(r"(?m)^[ \t]*#[^\n]*\n", "", source).replace("\\\n", " ")


def release(number, tag, **fields):
    return {"id": number, "tag_name": tag, "draft": False, "prerelease": False, **fields}


class LatestRelease(unittest.TestCase):
    def test_only_the_app_release_asks_for_latest(self):
        creators = set()
        for path in sorted(WORKFLOWS.glob("*.yml")):
            source = code(path.read_text())
            with self.subTest(workflow=path.name):
                for command in re.findall(r"\bgh release create\b[^\n]*", source):
                    creators.add(path.name)
                    # Without the flag, GitHub decides by date and version.
                    wanted = r"--latest(?!=)" if path.name == APP_RELEASE else r"--latest=false\b"
                    self.assertRegex(command, wanted)
                for step in re.split(r"(?m)^ *- (?=\w+:)", source):
                    if "uses: softprops/action-gh-release@" in step:
                        creators.add(path.name)
                        self.assertRegex(step, r"(?m)^ *make_latest: false$")
        # The scan sees the three release lines of this repository.
        self.assertLessEqual({APP_RELEASE, "bootc-migrate-release.yml", "windows-release.yml"}, creators)

    def run_windows_step(self, latest, releases):
        """Run the shipped step after the setup upload of v1.0.0."""
        source = (WORKFLOWS / "windows-winui-preview.yml").read_text()
        step = source[source.index("- name: Keep the app release latest and dispatch winget"):]
        script = textwrap.dedent(step[step.index("run: |\n") + len("run: |\n"):])
        with tempfile.TemporaryDirectory() as tmp:
            for name, body in (("gh", GH), ("curl", "#!/bin/sh\nexit 0\n")):
                (Path(tmp) / name).write_text(body)
                (Path(tmp) / name).chmod(0o755)
            state = Path(tmp) / "state.json"
            state.write_text(json.dumps({"latest": latest, "releases": releases}))
            result = subprocess.run(
                ["bash", "-e", "-c", script], cwd=tmp, capture_output=True, text=True,
                env={**os.environ, "PATH": f"{tmp}:{os.environ['PATH']}", "TAG": "v1.0.0",
                     "GITHUB_REPOSITORY": "o/r", "GITHUB_EVENT_NAME": "workflow_dispatch"})
            return result, json.loads(state.read_text())["latest"], (Path(tmp) / "calls").read_text()

    def test_a_windows_release_leaves_the_app_release_latest(self):
        releases = [release(3, "v1.0.0"), release(2, "media-writer-v0.30.1")]
        result, latest, calls = self.run_windows_step("media-writer-v0.30.1", releases)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(latest, "media-writer-v0.30.1")
        self.assertNotIn("PATCH", calls)
        self.assertIn("workflow run windows-winget-publish.yml", calls)

    def test_a_windows_release_that_took_latest_gives_it_back(self):
        # A person can publish the release by hand, and GitHub then marks it.
        releases = [release(6, "v1.0.0"), release(5, "media-writer-v0.31.0", draft=True),
                    release(4, "media-writer-v0.30.2", prerelease=True),
                    release(3, "media-writer-v0.30.1"), release(2, "media-writer-v0.30.0")]
        result, latest, calls = self.run_windows_step("v1.0.0", releases)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(latest, "media-writer-v0.30.1")
        self.assertIn("workflow run windows-winget-publish.yml", calls)

    def test_no_app_release_to_give_latest_to_is_an_error(self):
        result, _, _ = self.run_windows_step("v1.0.0", [release(3, "v1.0.0")])
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("::error::", result.stdout)


if __name__ == "__main__":
    unittest.main()
