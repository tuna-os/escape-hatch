"""A run step names what it installs: an exact version, and a hash for a file (#118).

The `pinned-installs` job of actions-security.yml reports pip installs without a
hash, but it is report-only and reads only the workflows. This holds the policy
on every change, also for the scripts and recipes that a workflow runs: a hash
where the job has a write token or a secret, an exact version where it is
read-only. A script or recipe does not say which job runs it, so it needs a hash.
"""

import re
import subprocess
import unittest
from pathlib import Path

from test_job_timeouts import jobs

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"
# `pip install` where a command starts, not in the text of a message.
PIP = r"(?m)(?:^[ \t]*|\brun: |-m |/|[;&|] *|\bsudo )pip3?\"? install\b([^\n;&|]*)"
# Options of `pip install` that take the next word as their value.
VALUED = {"-r", "--requirement", "--target", "--retries", "--timeout"}


def pip_installs(source):
    """The arguments of each `pip install` in the text."""
    code = re.sub(r"(?m)^\s*#[^\n]*\n", "", source).replace("\\\n", " ")
    return re.findall(PIP, code)


def unhashed(source):
    return [args.strip() for args in pip_installs(source) if "--require-hashes" not in args.split()]


def privileged(workflow, job):
    """The job has a write token or a secret, of its own or from the workflow.

    secrets.GITHUB_TOKEN is that same token: the permissions say what it can do.
    """
    own = re.search(r"(?m)^    permissions:(.*(?:\n      .*)*)", job)
    top = re.search(r"(?m)^permissions:(.*(?:\n  .*)*)", workflow)
    grant = own or top
    return not grant or "write" in re.sub(r"#.*", "", grant[1]) or bool(
        re.search(r"secrets\.(?!GITHUB_TOKEN\b)", job))


def scripts():
    """The shell scripts, recipes and composite actions of the repository."""
    names = subprocess.run(
        ["git", "ls-files", "*.sh", "*justfile", "*Justfile", "*.just", "*action.yml", "*Containerfile*"],
        cwd=ROOT, check=True, text=True, stdout=subprocess.PIPE).stdout.splitlines()
    return [ROOT / name for name in names]


def unpinned(source):
    """The packages that a `pip install` in the text names without `==`."""
    found = []
    for args in pip_installs(source):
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

    def test_a_privileged_job_installs_by_hash(self):
        seen = 0
        for path in sorted(WORKFLOWS.glob("*.yml")):
            source = path.read_text()
            for name, job in jobs(source):
                if privileged(source, job):
                    seen += len(pip_installs(job))
                    with self.subTest(f"{path.name}: {name}"):
                        self.assertEqual(unhashed(job), [])
        self.assertTrue(seen, "no privileged job with a pip install: does the parser still work?")

    def test_a_script_or_recipe_installs_by_hash(self):
        paths = scripts()
        self.assertTrue(any(pip_installs(p.read_text()) for p in paths))
        for path in paths:
            with self.subTest(str(path.relative_to(ROOT))):
                self.assertEqual(unhashed(path.read_text()), [])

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
        self.assertEqual(unhashed("  sudo python3 -m pip install -r r.txt\n"), ["-r r.txt"])
        self.assertEqual(pip_installs('fail "needs it: pip install d"\n'), [])

    def test_the_parser_sees_a_write_token_and_a_secret(self):
        read = "permissions:\n  contents: read\njobs:\n"
        self.assertFalse(privileged(read, "    runs-on: x\n"))
        self.assertTrue(privileged(read, "    permissions:\n      contents: write # why\n"))
        self.assertTrue(privileged(read, "    env:\n      K: ${{ secrets.K }}\n"))
        self.assertFalse(privileged(read, "    env:\n      K: ${{ secrets.GITHUB_TOKEN }}\n"))
        self.assertTrue(privileged("permissions:\n  packages: write\njobs:\n", "    runs-on: x\n"))
        self.assertTrue(privileged("jobs:\n", "    runs-on: x\n"))


if __name__ == "__main__":
    unittest.main()
