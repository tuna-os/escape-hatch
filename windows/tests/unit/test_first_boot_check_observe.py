#!/usr/bin/env python3
"""first_boot_check_observe of tests/e2e/run-e2e.sh (#1133), against a stubbed guest call.

The function is report-only: whatever the guest does, it returns 0, calls no
fail function, and leaves an artifact set that says what happened.
"""
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
E2E = ROOT / "tests/e2e"
RUNNER = E2E / "run-e2e.sh"
TOOL = "/var/usrlocal/bin/wootc-first-boot-check"
ERR = "/tmp/first-boot-check.err"

GOOD = {"checks": [{"id": "files", "status": "ok", "recovery": None},
                   {"id": "windows-entry", "status": "ok", "recovery": None},
                   {"id": "network", "status": "problem", "recovery": "network-none"}],
        "always": ["login", "go-back", "linux-does-not-start"],
        "recovery": {"network-none": {"title": "t", "steps": ["a step"]}}}
MISMATCH = dict(GOOD, always=["login"])


def function_source():
    source = RUNNER.read_text()
    start = source.index("\nfirst_boot_check_observe() {\n")
    return source[start:source.index("\n}\n", start) + 3]


# The stub of qga_call. In "canned" mode the guest answers with OUT, ERRTEXT and RC.
# In "guest" mode the guest script really runs here, with the fixed paths moved
# into the test directory and only the tools in $STUBS on the PATH.
STUB = r'''
qga_call() {
    printf '%s\n' "$*" >> "$CALLS"
    case "$*" in
        *"cat $ERRFILE"*) printf '%s' "${ERRTEXT:-}"; return 0 ;;
    esac
    if [ "$MODE" = canned ]; then
        printf '%s' "${OUT:-}"
        return "${RC:-0}"
    fi
    local script=$4
    script=${script//$TOOLPATH/$STUBTOOL}
    script=${script//$ERRFILE/$STUBERR}
    PATH="$STUBS" /bin/sh -c "$script"
}
step() { echo "STEP $*"; }; info() { echo "INFO $*"; }; pass() { echo "PASS $*"; }; warn() { echo "WARN $*"; }
fail() { echo "FAIL $*"; }; infra_fail() { echo "INFRA_FAIL $*"; }; product_fail() { echo "PRODUCT_FAIL $*"; }
product_pass() { echo "PRODUCT_PASS $*"; }
set -Eeuo pipefail
'''


class Observe(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.dir = Path(self.temp.name)
        self.artifacts = self.dir / "artifacts"
        self.artifacts.mkdir()
        self.stubs = self.dir / "stubs"
        self.stubs.mkdir()
        self.calls = self.dir / "calls"

    def tearDown(self):
        self.temp.cleanup()

    def run_function(self, bitlocker="off", **env):
        script = STUB + function_source() + "\nfirst_boot_check_observe\necho \"RETURNED $?\"\n"
        full = {**os.environ, "MODE": "canned", "CALLS": str(self.calls), "ARTIFACT_DIR": str(self.artifacts),
                "SCRIPT_DIR": str(E2E), "WOOTC_E2E_BITLOCKER": bitlocker, "TOOLPATH": TOOL, "ERRFILE": ERR,
                "STUBS": str(self.stubs), "STUBTOOL": str(self.dir / "tool"), "STUBERR": str(self.dir / "err"), **env}
        done = subprocess.run(["bash", "-c", script], capture_output=True, text=True, env=full, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("RETURNED 0", done.stdout)
        for word in ("FAIL ", "INFRA_FAIL", "PRODUCT_FAIL"):
            self.assertNotIn(f"\n{word}", "\n" + done.stdout)
        return done.stdout

    def artifact(self, name):
        path = self.artifacts / name
        return path.read_text() if path.exists() else None

    def assert_not_run(self, output, rc=None):
        text = self.artifact("first-boot-check-report.txt")
        self.assertIsNotNone(text, "an unsuccessful call must leave a report")
        self.assertTrue(text.startswith("not run"), text)
        if rc is not None:
            self.assertIn(str(rc), text.splitlines()[0])
        self.assertNotIn("::warning", output)

    def test_tool_missing_is_not_run_with_the_reason_and_no_partial_json(self):
        output = self.run_function(RC="127", OUT='{"che', ERRTEXT="the tool is not installed\n")
        self.assert_not_run(output, 127)
        self.assertIn("the tool is not installed", self.artifact("first-boot-check-report.txt"))
        self.assertIsNone(self.artifact("first-boot-check.json"))
        self.assertIn("the tool is not installed", self.artifact("first-boot-check.stderr"))

    def test_timeout_is_not_run(self):
        output = self.run_function(RC="124", OUT="", ERRTEXT="")
        self.assert_not_run(output, 124)
        self.assertIsNone(self.artifact("first-boot-check.json"))

    def test_guest_exit_nonzero_is_not_run_and_drops_the_truncated_json(self):
        output = self.run_function(RC="1", OUT='{"checks": [', ERRTEXT="Traceback\nboom\n")
        self.assert_not_run(output, 1)
        self.assertIn("boom", self.artifact("first-boot-check-report.txt"))
        self.assertIsNone(self.artifact("first-boot-check.json"))

    def test_bad_json_with_exit_zero_is_not_run_and_keeps_the_output(self):
        output = self.run_function(RC="0", OUT="not json")
        self.assert_not_run(output)
        self.assertEqual(self.artifact("first-boot-check.json"), "not json")

    def test_good_result_is_recorded_without_a_warning(self):
        output = self.run_function(RC="0", OUT=json.dumps(GOOD))
        self.assertNotIn("::warning", output)
        self.assertEqual(json.loads(self.artifact("first-boot-check.json")), GOOD)
        report = self.artifact("first-boot-check-report.txt")
        self.assertIn("network\tproblem\tnetwork-none", report)
        self.assertNotIn("mismatch:", report)
        self.assertIsNotNone(self.artifact("first-boot-check.stderr"))

    def test_mismatch_is_a_warning_and_never_a_failure(self):
        output = self.run_function(RC="0", OUT=json.dumps(MISMATCH))
        self.assertEqual(output.count("::warning"), 1)
        self.assertIn("mismatch:", self.artifact("first-boot-check-report.txt"))

    def test_bitlocker_from_the_environment_reaches_the_helper(self):
        data = dict(GOOD, checks=[dict(item) for item in GOOD["checks"]])
        data["checks"][0] = {"id": "files", "status": "problem", "recovery": "network-none"}
        self.assertIn("::warning", self.run_function(RC="0", OUT=json.dumps(data), bitlocker="off"))
        self.assertNotIn("::warning", self.run_function(RC="0", OUT=json.dumps(data), bitlocker="on"))

    def test_missing_python_helper_is_not_run(self):
        output = self.run_function(RC="0", OUT=json.dumps(GOOD), SCRIPT_DIR=str(self.dir))
        self.assert_not_run(output)

    # The guest script itself: which way it becomes the user wootc.
    def stub_tool(self, name, body):
        path = self.stubs / name
        path.write_text(f"#!/bin/sh\n{body}\n")
        path.chmod(0o755)

    def guest(self, *, tools, tool_installed=True):
        """Run the real guest script with only `tools` (and the basics) on its PATH."""
        self.stub_tool("id", 'echo 4242')
        self.stub_tool("getent", 'echo "wootc:x:4242:4242::/var/home/wootc:/bin/bash"')
        self.stub_tool("timeout", 'shift; exec "$@"')
        self.stub_tool("cut", 'exec /usr/bin/cut "$@"')
        for name in tools:
            self.stub_tool(name, f'echo "{name} $*" >> "{self.dir}/ran"; echo \'{json.dumps(GOOD)}\'')
        if tool_installed:
            (self.dir / "tool").write_text("#!/bin/sh\n")
            (self.dir / "tool").chmod(0o755)
        output = self.run_function(MODE="guest")
        ran = (self.dir / "ran").read_text() if (self.dir / "ran").exists() else ""
        return output, ran

    def test_guest_prefers_runuser_with_the_users_environment(self):
        _, ran = self.guest(tools=["runuser", "setpriv", "systemd-run", "env"])
        self.assertTrue(ran.startswith("runuser -u wootc -- "), ran)
        self.assertEqual(ran.count("\n"), 1)
        self.assertEqual(json.loads(self.artifact("first-boot-check.json")), GOOD)

    def test_guest_without_runuser_uses_setpriv_as_wootc_not_root(self):
        _, ran = self.guest(tools=["setpriv", "systemd-run", "env"])
        self.assertTrue(ran.startswith("setpriv --reuid=wootc"), ran)
        self.assertIn("--init-groups", ran)
        self.assertEqual(ran.count("\n"), 1)

    def test_guest_without_runuser_and_setpriv_uses_the_user_bus(self):
        _, ran = self.guest(tools=["systemd-run"])
        self.assertIn("systemd-run -M wootc@.host --user", ran)
        self.assertIn("--json", ran)

    def test_guest_passes_home_runtime_dir_and_bus_of_the_user(self):
        _, ran = self.guest(tools=["runuser", "env"])
        self.assertIn("HOME=/var/home/wootc", ran)
        self.assertIn("XDG_RUNTIME_DIR=/run/user/4242", ran)
        self.assertIn("DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/4242/bus", ran)

    def test_guest_without_the_tool_exits_127_and_runs_nothing(self):
        output, ran = self.guest(tools=["runuser", "env"], tool_installed=False)
        self.assertEqual(ran, "")
        self.assert_not_run(output, 127)


if __name__ == "__main__":
    unittest.main()
