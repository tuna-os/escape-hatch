"""A run step names what it installs: an exact version, and a hash for a file (#118).

The `pinned-installs` job of actions-security.yml reports pip installs without a
hash, but it is report-only and reads only the workflows. This holds the policy
on every change, also for the scripts and recipes that a workflow runs: a hash
where the job has a write token or a secret, an exact version where it is
read-only. A script or recipe does not say which job runs it, so it needs a hash.

npm, Go and Cargo have no such hash option: they need an exact version, and a
privileged job uses only `npm ci`, which checks the hashes of the lockfile.
There is no rule for apt. It checks signed repository metadata, and an exact
version there breaks when the archive drops it at the next update.
"""

import re
import subprocess
import tempfile
import unittest
from pathlib import Path

from test_job_timeouts import jobs

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"
# `pip install` in any spelling, except after "name: " in the text of a message.
PIP = (r"(?:\brun: [\"']?|-m|(?<!: )(?<![\w.-]))pip[\d.]*\"?"
       r"[ \t]+(?:-\S+[ \t]+(?:\w+[ \t]+)?)*install\b([^\n;&|]*)")
# The same for npm, Go and Cargo: the tool and the arguments of its install.
TOOL = (r"(?:\brun: [\"']?|(?<!: )(?<![\w.-]))(npm|go|cargo)(?:\.\w+)?[ \t]+"
        r"(?:[-+]\S+[ \t]+(?:[^-\s]\S*[ \t]+)??)*(install|i|add)(?![\w-])([^\n;&|]*)")
# Three numbers, so not 1, 1.2 or 1.2.x.
VERSION = r"\d+\.\d+\.\d+(?:[-+][\w.+-]+)?(?![^\s\"'`)])"
# Options of npm and Cargo installs that take the next word as their value.
TOOL_VALUED = {
    "npm": {"--prefix", "-C", "--registry", "--cache"},
    "cargo": {"--path", "--root", "--version", "--vers", "--features", "-F", "--target", "--bin",
              "--profile", "--registry", "--index", "-j", "--jobs"},
}
# Options of `pip install` that take the next word as their value.
VALUED = {"--target", "--retries", "--timeout"}
# One exact version: `a==1.2`, not `a==1.*`.
EXACT = r"[^=]==[\w.!+]+[\"')]*$"
# A secret in an expression, also as secrets['X'] or toJSON(secrets).
# secrets.GITHUB_TOKEN is the job token: the permissions say what it can do.
SECRET = r"(?is)\$\{\{(?:(?!\}\}).)*?\bsecrets\b(?!\.GITHUB_TOKEN\b)"

# Installs without a hash that wait for a change of their own, with their
# arguments. Take the entry out when the install gets its hashes.
WAITING = {}


def without_comments(source):
    """The text without its comment lines and empty lines."""
    return re.sub(r"(?m)^[ \t]*(?:#[^\n]*)?\n", "", source)


def pip_installs(source):
    """The arguments of each `pip install` in the text."""
    code = without_comments(source).replace("\\\n", " ")
    return re.findall(PIP, code)


def unhashed(source):
    return [args.strip() for args in pip_installs(source) if "--require-hashes" not in args.split()]


def hidden(source):
    """Each `pip install` or checksum check whose failure leaves no trace."""
    code = without_comments(source).replace("\\\n", " ")
    silent = r"(?:&>>?|2>>?)[ \t]*/dev/null|\|\|[ \t]*(?:true|:)(?![\w-])"
    return [line.strip() for line in code.splitlines()
            if re.search(PIP + r"|\bsha256sum -c\b", line) and re.search(silent, line)]


def privileged(workflow, job):
    """The job has a write token or a secret, of its own or from the workflow."""
    job = without_comments(job)
    # The keys around `jobs:`. Every job inherits the permissions and env there.
    shared = re.sub(r"(?m)^jobs:[^\n]*\n(?: [^\n]*\n)*", "", without_comments(workflow))
    own = re.search(r"(?m)^    permissions:(.*(?:\n      .*)*)", job)
    top = re.search(r"(?m)^permissions:(.*(?:\n  .*)*)", shared)
    grant = own or top
    return (not grant or "write" in re.sub(r"#.*", "", grant[1])
            or any(re.search(SECRET, text) for text in (shared, job)))


def workflows(folder=WORKFLOWS):
    """The files that GitHub reads as workflows: it accepts both extensions."""
    return sorted(p for p in folder.iterdir() if p.suffix in (".yml", ".yaml"))


def scripts():
    """The shell scripts, recipes and composite actions of the repository."""
    names = subprocess.run(
        ["git", "ls-files", "*.sh", "*.bash", "*.ps1", "*justfile", "*Justfile", "*.just", "*Makefile",
         "*action.yml", "*action.yaml", "*Containerfile*", "*Dockerfile*"],
        cwd=ROOT, check=True, text=True, stdout=subprocess.PIPE).stdout.splitlines()
    return [ROOT / name for name in names]


def unpinned(source):
    """What a `pip install` without hashes names without one exact version.

    A requirements file counts: nothing here reads the versions in it.
    """
    found = []
    for args in unhashed(source):
        words = iter(args.split())
        for word in words:
            if word in VALUED:
                next(words, None)
            elif word.startswith(("-r", "--requirement")):
                found.append(" ".join([word, *words]))
            elif not word.startswith("-") and not re.search(EXACT, word):
                found.append(word)
    return found


def tool_installs(source):
    """(tool, arguments) of each npm, Go and Cargo install in the text, not of `npm ci`."""
    code = without_comments(source).replace("\\\n", " ")
    # Only npm has short names for it: `cargo add` edits a manifest.
    return [(tool, args) for tool, verb, args in re.findall(TOOL, code) if tool == "npm" or verb == "install"]


def loose(source):
    """What an npm, Go or Cargo install names without one exact version."""
    found = []
    for tool, args in tool_installs(source):
        args = re.sub(r"(?:(?<=\s)\d)?>.*", "", args)  # A redirection is not a package.
        if tool == "go":  # Without @version, go.mod and go.sum pin the package.
            found += [w for w in args.split() if "@" in w and not re.search("@v" + VERSION, w)]
            continue
        if tool == "cargo" and re.search(r"--vers(?:ion)?[ =][\"']?=?" + VERSION, args):
            continue
        if tool == "cargo" and "--git" in args:
            found.append(args.strip())
            continue
        words = iter(args.split())
        for word in words:
            name = word.strip("\"'`()")
            if name in TOOL_VALUED[tool]:
                next(words, None)
            elif name and not re.match(r"-|\.{1,2}(?:/|$)", name) and not re.search(r"\w@=?" + VERSION, name):
                found.append(name)
    return found


class PinnedInstalls(unittest.TestCase):
    def test_every_npm_go_and_cargo_install_names_exact_versions(self):
        paths = workflows() + scripts()
        self.assertTrue(any(tool_installs(p.read_text()) for p in paths))
        for path in paths:
            with self.subTest(str(path.relative_to(ROOT))):
                self.assertEqual(loose(path.read_text()), [])

    def test_a_privileged_job_uses_only_npm_ci(self):
        for path in workflows():
            source = path.read_text()
            for name, job in jobs(source):
                if privileged(source, job):
                    with self.subTest(f"{path.name}: {name}"):
                        self.assertEqual(tool_installs(job), [])

    def test_the_parser_accepts_exact_npm_go_and_cargo_versions(self):
        for command in ("npm ci", "npm install", "npm install ./tool", "cargo add a", "npm i -g a@1.2.3 @s/b@2.0.0-rc.1",
                        "npm --prefix app install --registry https://r.example a@1.2.3",
                        "npm install a@1.2.3 >/dev/null 2>&1",
                        "go install ./cmd/a", "go install x.example/a@v1.2.3",
                        "GOBIN=/b go install -ldflags '-s -w' \"x.example/a@v0.0.0-20260102030405-0123456789ab\"",
                        "cargo install a@1.2.3 --locked", "cargo install --locked --version 1.2.3 a",
                        "cargo +stable install a --version==1.2.3", "cargo install --path ./a", "cargo install --path a"):
            with self.subTest(command):
                self.assertEqual(loose(f"run: {command}\n"), [])
        self.assertEqual(tool_installs("npm ci\n# npm install a\n"), [])
        self.assertEqual(tool_installs('fail "needs it: cargo install a"\n'), [])

    def test_the_parser_sees_loose_npm_go_and_cargo_versions(self):
        for command in ("npm install a", "npm i a@latest", "npm add @s/a", "npm install -g a@^1.2.3", "npm install a@1.2",
                        "npm --prefix app install a", "npm -g i a", "npm install \\\n  a", "npm install a@1.2.x", "x && npm install a",
                        "go install x.example/a@latest", "go install x.example/a@v1", "$(go install x.example/a@main)",
                        "go install x.example/a@${VERSION}",
                        "cargo install a", "cargo install a@1", "cargo install --version ^1.2.3 a", "cargo install a --version 1.2",
                        "cargo +stable install --locked a", "cargo install --git https://g.example/a"):
            with self.subTest(command):
                self.assertEqual(len(loose(f"run: {command}\n")), 1)

    def test_every_pip_install_names_exact_versions(self):
        for path in workflows():
            with self.subTest(path.name):
                self.assertEqual(unpinned(path.read_text()), [])

    def test_a_privileged_job_installs_by_hash(self):
        seen = 0
        for path in workflows():
            source = path.read_text()
            self.assertTrue(jobs(source), f"{path.name}: the job parser found no job")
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
            name = str(path.relative_to(ROOT))
            with self.subTest(name):
                self.assertEqual(unhashed(path.read_text()), WAITING.get(name, []))

    def test_a_failed_hash_check_is_not_hidden(self):
        for path in workflows() + scripts():
            with self.subTest(str(path.relative_to(ROOT))):
                self.assertEqual(hidden(path.read_text()), [])

    def test_every_oras_download_is_checked_before_it_is_unpacked(self):
        url = "oras-project/oras/releases/download/"
        checked = (r'echo "[0-9a-f]{64}  oras\.tar\.gz" \| sha256sum -c -\n'
                   r"\s*tar -xzf oras\.tar\.gz")
        users = [p for p in workflows() + scripts() if url in p.read_text()]
        self.assertTrue(users)
        for path in users:
            with self.subTest(path.name):
                source = path.read_text()
                self.assertEqual(len(re.findall(checked, source)), source.count(url),
                                 "a download without a sha256sum check before tar")

    def test_the_screenshots_publish_job_installs_nothing(self):
        publish = (WORKFLOWS / "screenshots.yml").read_text().split("\n  publish:\n")[1]
        self.assertNotRegex(publish, r"\bpip3? install\b")

    def test_the_parser_sees_the_forms_in_use(self):
        self.assertEqual(unpinned("run: pip install -q --target \"$T/x\" pytest && y\n"), ["pytest"])
        self.assertEqual(unpinned("run: \"$V/bin/pip\" install 'a==1' b || true\n"), ["b"])
        self.assertEqual(unpinned("run: pip install --require-hashes -r r.txt\n# pip install c\n"), [])
        self.assertEqual(unhashed("  sudo python3 -m pip install -r r.txt\n"), ["-r r.txt"])
        self.assertEqual(pip_installs('fail "needs it: pip install d"\n'), [])
        for command in ("pip3.14 install e", "pip -q install e", "pip --retries 5 install e",
                        "python3 -mpip install e", "uv pip install e", "run: 'pip install e'",
                        "if ! pip install e; then", "X=1 pip install e", "$(pip install e)"):
            with self.subTest(command):
                self.assertEqual(len(unhashed(command + "\n")), 1)

    def test_the_parser_sees_a_hidden_failure(self):
        for tail in ("2>/dev/null || true", "|| true", "|| :", "2> /dev/null", "&>/dev/null", "\\\n  || true"):
            with self.subTest(tail):
                self.assertEqual(len(hidden(f"pip install --require-hashes -r r.txt {tail}\n")), 1)
                self.assertEqual(len(hidden(f"echo \"$H  f\" | sha256sum -c - {tail}\n")), 1)
        self.assertEqual(hidden("pip install --require-hashes -r r.txt || warn \"no\"\nx || true\n"), [])

    def test_only_one_version_or_a_hash_is_a_pin(self):
        self.assertEqual(unpinned("pip install 'a==1.2' \"b[x]==2\" c==3.post1\n"), [])
        self.assertEqual(unpinned("pip install a==1.* b>=2\n"), ["a==1.*", "b>=2"])
        # Nothing here reads the file, so its versions are unknown without hashes.
        for option in ("-r r.txt", "-rr.txt", "--requirement r.txt", "--requirement=r.txt"):
            with self.subTest(option):
                self.assertEqual(len(unpinned(f"pip install {option}\n")), 1)

    def test_both_workflow_extensions_are_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name in ("a.yml", "b.yaml", "actions.lock"):
                (Path(tmp) / name).touch()
            self.assertEqual([p.name for p in workflows(Path(tmp))], ["a.yml", "b.yaml"])

    def test_the_parser_sees_a_write_token_and_a_secret(self):
        read = "permissions:\n  contents: read\njobs:\n"
        self.assertFalse(privileged(read, "    runs-on: x\n"))
        self.assertTrue(privileged(read, "    permissions:\n      contents: write # why\n"))
        self.assertTrue(privileged(read, "    env:\n      K: ${{ secrets.K }}\n"))
        self.assertFalse(privileged(read, "    env:\n      K: ${{ secrets.GITHUB_TOKEN }}\n"))
        self.assertTrue(privileged("permissions:\n  packages: write\njobs:\n", "    runs-on: x\n"))
        self.assertTrue(privileged("jobs:\n", "    runs-on: x\n"))

    def test_a_job_inherits_the_secrets_of_its_workflow(self):
        read, job = "permissions:\n  contents: read\n", "    runs-on: x\n"
        env = "env:\n  K: ${{ secrets.%s }}\n"
        self.assertTrue(privileged(read + env % "K" + "jobs:\n", job))
        self.assertTrue(privileged(read + "jobs:\n  a:\n" + job + "\n" + env % "K", job))
        self.assertFalse(privileged(read + env % "GITHUB_TOKEN" + "jobs:\n", job))
        # What a workflow accepts, says or gives to another job is not in this job.
        accepts = "on:\n  workflow_call:\n    secrets:\n      K:\n        required: true\n"
        self.assertFalse(privileged(accepts + read + "# ${{ secrets.K }}\njobs:\n", job))
        other = "  other:\n    env:\n      K: ${{ secrets.K }}\n"
        self.assertFalse(privileged(read + "jobs:\n" + other + "  a:\n" + job, job))

    def test_every_form_of_a_secret_or_a_write_token_counts(self):
        read = "permissions:\n  contents: read\njobs:\n"
        for job in ("    env:\n      K: ${{ secrets['K'] }}\n",
                    "    env:\n      K: ${{ toJSON(secrets) }}\n",
                    "    env:\n      K: ${{ SECRETS.K }}\n",
                    "    env:\n      K: ${{ secrets.GITHUB_TOKEN_2 }}\n",
                    "    permissions: write-all\n",
                    "    permissions:\n      contents: read\n\n    # why\n      packages: write\n"):
            with self.subTest(job):
                self.assertTrue(privileged(read, job))


if __name__ == "__main__":
    unittest.main()
