"""Exercise the harness inputs that failed E2E run 39227338849."""

import configparser
import hashlib
import os
import re
import socket
import subprocess
import tempfile
import textwrap
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASE = (ROOT / "tests/package-base.sh").read_text()
HARNESS = (ROOT / "tests/run-e2e.sh").read_text()


def scenario_value(cell_name, key):
    """The value of one key of one e2e cell."""
    scenarios = (ROOT / ".github/e2e-scenarios.yml").read_text()
    cell = scenarios.split(f"- name: {cell_name}\n", 1)[1].split("\n- name:", 1)[0]
    (value,) = [
        line.split(":", 1)[1].strip().strip('"')
        for line in cell.splitlines()
        if line.startswith(f"  {key}:")
    ]
    return value


class HarnessRegressions(unittest.TestCase):
    def test_a_move_that_the_app_did_not_finish_fails_the_cell(self):
        # app_drive always exits 0, so the app's own RESULT line decides.
        start = HARNESS.index('    if [ "$E2E_APP_MOVE" = 1 ]; then\n        app_drive move')
        block = HARNESS[start : HARNESS.index("\n    fi\n", start) + 8]
        for output, expected in (
            ("RESULT ok moved to Bonito", 0),
            ("RESULT fail the move ended at failed", 1),
            ("error: no display", 1),
        ):
            with self.subTest(output), tempfile.TemporaryDirectory() as directory:
                script = block.replace("/tmp/", f"{directory}/")
                subprocess.run(
                    ["bash", "-c", "app_drive() { echo \"$OUTPUT\"; }\nfetch_app_shots() { :; }\n" + script],
                    env={**os.environ, "E2E_APP_MOVE": "1", "VM_TARGET_IMAGE": "x", "OUTPUT": output},
                    check=True,
                    capture_output=True,
                )
                self.assertEqual(Path(directory, "e2e-migrate.rc").read_text(), f"MIGRATE_RC={expected}\n")

    def test_an_app_move_on_an_ostree_host_is_judged_by_the_apps_result(self):
        # #1192: the ostree-rebase mode ran the command and never the app.
        self.assertIn("package-install|composefs-migrate|ostree-rebase) ;;", HARNESS)
        start = HARNESS.index('    if [ "$E2E_APP_MOVE" = 1 ]; then\n        # The app\'s own RESULT')
        block = HARNESS[start : HARNESS.index("\n    else\n", start)] + "\n    fi\n"
        for output, expected in (("RESULT ok moved", 0), ("RESULT fail no", 1)):
            with self.subTest(output), tempfile.TemporaryDirectory() as directory:
                script = block.replace("/tmp/", f"{directory}/")
                result = subprocess.run(
                    ["bash", "-c", "app_drive() { echo \"$OUTPUT\"; }\nfetch_app_shots() { :; }\n" + script],
                    env={**os.environ, "E2E_APP_MOVE": "1", "VM_TARGET_IMAGE": "x", "OUTPUT": output},
                    capture_output=True,
                )
                self.assertEqual(result.returncode, expected)

    def test_helpers_are_defined_before_the_ostree_rebase_branch_calls_them(self):
        # The ostree-rebase branch exits before the later rollback section, so
        # a helper defined there is "command not found" for the Go back block.
        for name in ("wait_for_ssh_with_msg", "capture_boot_id", "assert_boot_id_changed"):
            with self.subTest(name=name):
                self.assertEqual(HARNESS.count(f"\n{name}() {{"), 1)
                first_use = re.search(rf"(?<![\w])(?<!\n){name}(?!\(\) \{{)(?=[ )\"])", HARNESS)
                self.assertLess(HARNESS.index(f"\n{name}() {{"), first_use.start())

    def test_the_ostree_rebase_go_back_checks_the_old_system_starts(self):
        # #1192: Go back from the app, then the old image, its files, and a
        # second restart that stays on it.
        start = HARNESS.index('    if [ -n "${E2E_APP_FLATPAK:-}" ]; then\n        # #1192')
        end = HARNESS.index('    step "=== ostree-rebase PASSED ==="', start)
        block = HARNESS[start:end]
        self.assertLess(block.index("app_way_back probe"), block.index("app_way_back go-back"))
        self.assertLess(block.index("app_way_back go-back"), block.index("assert_boot_id_changed"))
        stubs = r"""
set -euo pipefail
BASE_IMAGE=old:stable; VM_TARGET_IMAGE=reg/bonito:gnome; SSH_OPTS=
step() { :; }; sleep() { :; }; capture_boot_id() { echo id; }
assert_boot_id_changed() { :; }; wait_for_ssh_with_msg() { :; }; fetch_app_shots() { :; }
app_way_back() { case "$1" in probe) echo "RESULT ok";; *) echo "$GO_BACK";; esac; }
ssh() {
    case "${!#}" in
        *marker.conf*) printf '%s\n' "booted image: $BOOTED" "etc-rebase-value" "$VAR_LINE" ;;
        *booted*) echo "$BOOTED" ;;
    esac
}
"""
        base = {"GO_BACK": "go-back started: bootc rollback", "BOOTED": "old:stable", "VAR_LINE": "var-rebase-value"}
        for name, change, passes in (
            ("old system starts", {}, True),
            ("the target still runs", {"BOOTED": "reg/bonito:gnome"}, False),
            ("the shared /var file is gone", {"VAR_LINE": ""}, False),
            ("Go back did not start", {"GO_BACK": "RESULT fail"}, False),
        ):
            with self.subTest(name):
                result = subprocess.run(
                    ["bash", "-c", stubs + block],
                    env={**os.environ, "E2E_APP_FLATPAK": "x", **base, **change},
                    capture_output=True,
                )
                self.assertEqual(result.returncode == 0, passes, result.stdout + result.stderr)

    def test_the_recovered_boot_check_accepts_both_composefs_kargs(self):
        # #912: dakota boots with composefs.digest=, and the check after the
        # ESP wipe recovery looked for composefs= only (run 52799582120).
        start = HARNESS.index('assert_boot_id_changed "$PRE_FAULT_RECOVERY_BOOT_ID"')
        end = HARNESS.index('assert_system_healthy "boot transaction recovery"', start)
        (karg_re,) = [line for line in HARNESS.splitlines() if line.startswith("CFS_KARG_RE=")]
        stubs = r"""
set -euo pipefail
SSH_OPTS=; PRE_FAULT_RECOVERY_BOOT_ID=id
assert_boot_id_changed() { :; }
ssh() { local command="${!#}"; eval "${command//\/proc\/cmdline/$CMDLINE_FILE}"; }
"""
        for cmdline, passes in (
            ("rw composefs.digest=v1-sha512-12:abc quiet", True),
            ("composefs=abc rw", True),
            ("rw rd.composefs=abc ostree=/ostree/boot.0", False),
        ):
            with self.subTest(cmdline), tempfile.TemporaryDirectory() as directory:
                path = Path(directory, "cmdline")
                path.write_text(cmdline + "\n")
                result = subprocess.run(
                    ["bash", "-c", f"{karg_re}\n{stubs}{HARNESS[start:end]}"],
                    env={**os.environ, "CMDLINE_FILE": str(path)},
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(result.returncode == 0, passes, result.stdout + result.stderr)
                if not passes:
                    self.assertIn(cmdline, result.stdout)

    def run_go_back(self, start, end, app_flatpak, **outputs):
        # A piece of the harness's rollback test, with the guest and the app
        # replaced by stubs that record each call.
        stubs = """
set -euo pipefail
CFS_KARG_RE='composefs='; SSH_OPTS=; ORIG_BOOTORDER=1,2; ROLLBACK_BOOTORDER=2,1
step() { :; }; sleep() { :; }; capture_boot_id() { echo id; }
assert_boot_id_changed() { :; }; wait_for_ssh_with_msg() { :; }; fetch_app_shots() { :; }
ssh() { echo "ssh ${!#}" >>"$CALLS"; case "${!#}" in *cmdline*) echo "$CMDLINE" ;; esac; }
app_way_back() {
    echo "app $1" >>"$CALLS"
    case "$1" in probe) echo "$PROBE" ;; *) echo "$GO_BACK" ;; esac
}
"""
        with tempfile.TemporaryDirectory() as directory:
            calls = Path(directory, "calls")
            calls.touch()
            result = subprocess.run(
                ["bash", "-c", stubs + HARNESS[start:end]],
                env={**os.environ, "CALLS": str(calls), "E2E_APP_FLATPAK": app_flatpak, **outputs},
                capture_output=True,
            )
            return result.returncode, calls.read_text()

    def test_the_updater_masks_get_the_label_the_policy_gives_them(self):
        # #912: albacore:gnome's systemctl left the masks etc_t, and the move
        # carried that label into the health check (run 52891277110).
        start = HARNESS.index("hold_timed_updaters() {")
        function = HARNESS[start : HARNESS.index("\n}\n", start) + 3]
        stubs = 'ssh() { printf "%s\\n" "${@: -1}"; }\nSSH_OPTS=; IS_PACKAGE_INSTALL=false\n'
        out = subprocess.run(
            ["bash", "-c", stubs + function + "hold_timed_updaters"],
            check=True, capture_output=True, text=True,
        ).stdout
        self.assertIn("restorecon", out)
        self.assertLess(out.index("systemctl mask"), out.index("restorecon"))

    def test_the_boot_transaction_is_checked_without_efibootmgr(self):
        # #912: the check runs on the source, and marlin ships no efibootmgr.
        # On efivarfs a read that seeks (`od -j`) returned nothing.
        start = HARNESS.index("<<'BOOTTXNASSERT'\n") + len("<<'BOOTTXNASSERT'\n")
        script = HARNESS[start : HARNESS.index("\nBOOTTXNASSERT\n", start)]
        guid = "8be4df61-93ca-11d2-aa0d-00e098032b8c"
        cases = (
            ([7, 0], 0, "OK: journal committed"),
            ([8, 0], 1, "FAIL: BootNext=0008, target=0007"),
            (None, 1, "FAIL: cannot read BootNext"),
            ([], 1, "FAIL: cannot read BootNext"),
        )
        for next_entry, code, message in cases:
            with self.subTest(next_entry), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                (root / "journal").write_text("{}")
                if next_entry is not None:
                    (root / f"BootNext-{guid}").write_bytes(bytes([7, 0, 0, 0, *next_entry]))
                (root / f"BootOrder-{guid}").write_bytes(bytes([7, 0, 0, 0, 8, 0, 7, 0]))
                body = script.replace("/var/lib/bootc-rebase/boot-transaction.json", str(root / "journal"))
                body = body.replace("/sys/firmware/efi/efivars", directory)
                stubs = (
                    "efibootmgr() { echo 'efibootmgr: command not found' >&2; return 127; }\n"
                    'od() { case " $* " in *" -j"*) return 0;; esac; command od "$@"; }\n'
                    'jq() { case "$2" in .phase) echo committed;; .target_entry) echo 0007;; *) echo 0008;; esac; }\n'
                )
                run = subprocess.run(["bash", "-c", stubs + body], capture_output=True, text=True)
                output = run.stdout + run.stderr
                self.assertEqual(run.returncode, code, output)
                self.assertIn(message, output)
                if "cannot read" in message:
                    # The `ls -l` of the entry says whether it is there.
                    self.assertIn(f"BootNext-{guid}", output)

    def test_a_failed_image_swap_reaches_its_diagnostics(self):
        # #912: errexit and pipefail ended the harness at the pipeline.
        start = HARNESS.index('running bootc-rebase --target-backend composefs ${SWAP_FLAGS}')
        start = HARNESS.index("\n", start) + 1
        block = HARNESS[start : HARNESS.index('grep -q "Image swap staged"', start)]
        with tempfile.TemporaryDirectory() as directory:
            block = block.replace("/tmp/rebase-out.log", f"{directory}/out.log")
            stubs = r"""
set -euo pipefail
SSH_OPTS=; SIGNATURE_ENV=; VM_TARGET_IMAGE=img; SWAP_FLAGS=
ssh() {
    case "${@: -1}" in
        *bootc-rebase*) echo pulling; return 1 ;;
        *) printf '%s\n' "${@: -1}" ;;
    esac
}
"""
            run = subprocess.run(["bash", "-c", stubs + block], capture_output=True, text=True)
        self.assertEqual(run.returncode, 1)
        self.assertIn("[swap-failure] df -h", run.stdout)
        self.assertIn("FAIL: bootc-rebase exited nonzero (1)", run.stdout)

    def test_the_wiped_esp_cell_leaves_port_22_to_the_harness_socket(self):
        # #912: the recovered source booted sshd.service beside e2e-sshd.socket.
        start = HARNESS.index('    FAULT_ENV=""\n')
        block = HARNESS[start : HARNESS.index("    set +e\n", start)]
        stubs = 'ssh() { printf "%s\\n" "${@: -1}"; }\nSSH_OPTS=\n'
        for fault, wanted in (("after-esp-wipe", True), ("before-arm", False), ("", False)):
            with self.subTest(fault):
                out = subprocess.run(
                    ["bash", "-c", stubs + block + ":"],
                    env={**os.environ, "E2E_BOOT_TXN_FAULT": fault},
                    check=True, capture_output=True, text=True,
                ).stdout
                # A mask, not a disable: the image also wants sshd.service
                # from /usr/lib, which `systemctl disable` leaves in place.
                words = out.split()
                for unit in ("sshd.service", "sshd.socket"):
                    self.assertEqual("mask" in words and unit in words, wanted)

    def test_a_failed_upgrade_check_shows_the_resolver_and_ca_store(self):
        start = HARNESS.index("assert_follows_target_tag() {")
        function = HARNESS[start : HARNESS.index("\n}\n", start) + 3]
        stubs = r"""
set -euo pipefail
SSH_OPTS=; VM_TARGET_IMAGE=img
ssh() {
    case "${@: -1}" in
        "bootc status --json") echo '{}' ;;
        "bootc upgrade --check") return 1 ;;
        *) printf '%s\n' "${@: -1}" ;;
    esac
}
jq() { echo img; }
"""
        run = subprocess.run(
            ["bash", "-c", stubs + function + "assert_follows_target_tag"],
            capture_output=True, text=True,
        )
        self.assertEqual(run.returncode, 1)
        for wanted in (
            "/etc/resolv.conf", "systemd-resolved", "/var/lib/ca-certificates",
            "/sysroot/ostree/deploy/*/deploy/*/etc/resolv.conf", "tmpfiles.d",
        ):
            self.assertIn(wanted, run.stdout)

    def test_a_failed_dry_run_on_a_composefs_host_shows_its_output(self):
        # #912: the output and the FAIL line stayed inside $( ), so the Debian
        # cell ended with no message at all (run 52891277110).
        start = HARNESS.index("CFS_SRC=$(ssh")
        block = HARNESS[start : HARNESS.index('echo "$CFS_SRC" | sed \'s/^/  /\'\n\n', start)]
        stubs = "set -euo pipefail\nSSH_OPTS=; SIGNATURE_ENV=; TARGET_IMAGE=x\nssh() { echo 'Error: boom'; return 1; }\n"
        run = subprocess.run(["bash", "-c", stubs + block], capture_output=True, text=True)
        self.assertEqual(run.returncode, 1)
        self.assertIn("Error: boom", run.stdout)
        self.assertIn("FAIL:", run.stdout)

    def test_a_composefs_move_goes_back_through_the_app(self):
        start = HARNESS.index("\ndone\n", HARNESS.index('ROLLBACK_BOOTORDER="$FEDORA')) + 6
        end = HARNESS.index("\nsleep 3\n", start)
        ok, started = "RESULT ok way back offered", "go-back started"
        code, calls = self.run_go_back(start, end, "app.flatpak", PROBE=ok, GO_BACK=started)
        self.assertEqual((code, calls), (0, "app probe\napp go-back\n"))
        for probe, go_back in (
            ("RESULT fail no way back", started),
            (ok, "RESULT fail no row"),
            (ok, f"{started}\nRESULT fail go back failed"),
        ):
            with self.subTest(probe=probe, go_back=go_back):
                code, _ = self.run_go_back(start, end, "app.flatpak", PROBE=probe, GO_BACK=go_back)
                self.assertNotEqual(code, 0)
        code, calls = self.run_go_back(start, end, "")
        self.assertEqual(code, 0)
        self.assertIn("efibootmgr --bootorder 2,1", calls)
        self.assertNotIn("app ", calls)

    def test_going_back_from_the_app_survives_one_more_restart(self):
        start = HARNESS.index("    # Going back is permanent")
        start = HARNESS.rindex("\nif ", 0, start)
        end = HARNESS.index("\nfi\n", start) + 4
        for cmdline, passes in (("ostree=/a", True), ("composefs=abc", False), ("quiet", False)):
            with self.subTest(cmdline):
                code, calls = self.run_go_back(start, end, "app.flatpak", CMDLINE=cmdline)
                self.assertEqual(code == 0, passes)
                self.assertIn("systemctl reboot", calls)

    def boot_state(self, grubenv):
        # The real boot_state_snapshot (#167), with ssh replaced by a local
        # shell and the guest's tools by stubs that read the given GRUB env.
        start = HARNESS.index("boot_state_snapshot() {")
        function = HARNESS[start : HARNESS.index("\n}\n", start) + 3]
        stubs = """
ostree() { :; }; lsblk() { :; }; efibootmgr() { :; }; find() { :; }
grub2-editenv() { cat "$GRUBENV"; }
sha256sum() { case "$1" in */grubenv) command sha256sum "$GRUBENV" ;; esac; }
"""
        with tempfile.TemporaryDirectory() as directory:
            env_file = Path(directory, "grubenv")
            env_file.write_text(grubenv)
            result = subprocess.run(
                ["bash", "-c", 'SSH_OPTS=\nssh() { { echo "$STUBS"; cat; } | bash; }\n' + function + "boot_state_snapshot"],
                env={**os.environ, "STUBS": stubs, "GRUBENV": str(env_file)},
                capture_output=True,
                text=True,
                check=True,
            )
        return result.stdout

    def test_grub_marking_the_boot_good_is_not_a_boot_state_change(self):
        # Run 52440730114, B7: only grubenv differed after a refusal that took
        # two minutes. A user session's grub-boot-success.timer writes it.
        before = self.boot_state("saved_entry=ostree-1\nboot_success=0\nboot_indeterminate=1\n")
        self.assertEqual(self.boot_state("saved_entry=ostree-1\nboot_success=1\n"), before)
        for changed in ("saved_entry=other\n", "saved_entry=ostree-1\nnext_entry=other\n"):
            with self.subTest(changed):
                self.assertNotEqual(self.boot_state(changed), before)

    def test_a_busy_guest_that_is_slow_to_greet_is_not_a_lost_guest(self):
        # Run 52440730114, E4: the first command after the second migration
        # gave up after 2 s without an SSH banner. The real SSH options, against
        # a server that sends its banner after 5 s.
        (options,) = [line for line in HARNESS.splitlines() if line.startswith("SSH_OPTS=")]
        with socket.create_server(("127.0.0.1", 0)) as server:

            def greet_late():
                connection, _ = server.accept()
                with connection:
                    time.sleep(5)
                    try:
                        connection.sendall(b"SSH-2.0-late\r\n")
                    except OSError:
                        pass

            thread = threading.Thread(target=greet_late)
            thread.start()
            result = subprocess.run(
                ["bash", "-c", f"SSH_PORT={server.getsockname()[1]}\n{options}\nssh $SSH_OPTS -o BatchMode=yes root@127.0.0.1 true"],
                capture_output=True,
                text=True,
                check=False,
                timeout=60,
            )
            thread.join()
        self.assertNotIn("timed out", result.stderr)

    def test_a_tool_that_reads_stdin_cannot_end_the_health_check(self):
        # The real assert_system_healthy, with ssh replaced by a local shell
        # and a health script whose first command drains stdin, as ausearch does.
        start = HARNESS.index("assert_system_healthy() {")
        function = HARNESS[start : HARNESS.index("\n}\n", start) + 3]
        with tempfile.TemporaryDirectory() as directory:
            Path(directory, "e2e-health.sh").write_text("cat >/dev/null\necho reached\nexit 1\n")
            script = Path(directory, "run.sh")
            script.write_text(
                "set -euo pipefail\n"
                "SSH_OPTS= E2E_EXPECT_DM= E2E_ALLOWED_FAILED_UNITS= E2E_ALLOWED_MISLABELED=\n"
                'step() { :; }\nssh() { bash -c "${@: -1}"; }\n'
                + function
                + "assert_system_healthy test\necho PASSED\n"
            )
            result = subprocess.run(["bash", str(script)], capture_output=True, text=True, check=False)
        self.assertIn("[health] reached", result.stdout)
        self.assertNotIn("PASSED", result.stdout)
        self.assertEqual(result.returncode, 1)

    def run_health_check(self, health, *calls):
        # The real health functions, with ssh replaced by a local shell and
        # e2e-health.sh by the given script. Returns the exit status, the
        # [baseline] lines and the whole output.
        functions = ""
        for name in ("assert_system_healthy", "print_health_baseline"):
            start = HARNESS.index(f"{name}() {{")
            functions += HARNESS[start : HARNESS.index("\n}\n", start) + 3]
        with tempfile.TemporaryDirectory() as directory:
            Path(directory, "e2e-health.sh").write_text(health)
            script = Path(directory, "run.sh")
            script.write_text(
                "set -euo pipefail\n"
                "SSH_OPTS= E2E_EXPECT_DM= E2E_ALLOWED_FAILED_UNITS= E2E_ALLOWED_MISLABELED=\n"
                "BASE_IMAGE=example/base:gnome\n"
                'step() { :; }\nssh() { bash -c "${@: -1}"; }\n'
                + functions
                + "\n".join(calls)
                + "\necho PASSED\n"
            )
            env = {**os.environ, "TMPDIR": directory}
            result = subprocess.run(
                ["bash", str(script)], env=env, capture_output=True, text=True, check=False
            )
        output = result.stdout + result.stderr
        baseline = [line for line in output.splitlines() if line.startswith("[baseline]")]
        return result.returncode, baseline, output

    def run_baseline(self, health):
        rc, baseline, output = self.run_health_check(
            health, "assert_system_healthy test report", "print_health_baseline"
        )
        self.assertEqual(rc, 0, output)
        self.assertTrue(output.endswith("PASSED\n"), output)
        self.assertIn("example/base:gnome", baseline[0])
        return baseline, output

    def test_baseline_summary_repeats_the_findings(self):
        relabel = (
            "Would relabel /etc/foomatic/hashes.d/hashes.new"
            " from system_u:object_r:etc_runtime_t:s0 to system_u:object_r:etc_t:s0"
        )
        baseline, output = self.run_baseline(
            "echo 'OK: fine'\n"
            "echo 'FAIL: unit failed: libstoragemgmt.service'\n"
            "echo '    journal: FAIL: not a finding of the check'\n"
            "echo 'FAIL: 2 path(s) are mislabeled'\n"
            f"echo '    {relabel}'\n"
            "echo '    Would relabel /var/home/user/x from a to b'\n"
            "exit 1\n"
        )
        text = "\n".join(baseline)
        self.assertIn("FAIL: unit failed: libstoragemgmt.service", text)
        self.assertIn(relabel, text)
        self.assertNotIn("/var/home/user/x", text)
        self.assertNotIn("not a finding", text)
        self.assertNotIn("no findings", text)
        self.assertNotIn("incomplete", text)
        # The full output is still printed live.
        self.assertIn("[health] OK: fine", output)

    def test_baseline_summary_of_a_clean_image(self):
        baseline, _ = self.run_baseline("echo 'OK: fine'\nexit 0\n")
        self.assertEqual(baseline[1:], ["[baseline] no findings"])

    def test_baseline_summary_repeats_the_contract_fail_lines(self):
        fail = "TUNAOS_BRANDING_FAIL image=example failed=os-release,logo"
        long = "TUNAOS_BASE_FAIL failed=" + "x" * 600
        others = [f"TUNAOS_C{i}_FAIL failed=a" for i in range(6)]
        journal = "".join(
            f"echo '      [ 12.3] host check[1]: {line}'\n"
            for line in [fail, fail, long, *others]
        )
        baseline, _ = self.run_baseline(
            f"echo 'FAIL: unit failed: a.service'\n{journal}exit 1\n"
        )
        self.assertEqual(
            baseline[1:],
            [
                "[baseline] FAIL: unit failed: a.service",
                f"[baseline] {fail}",
                f"[baseline] {long[:500]}...",
                *[f"[baseline] {line}" for line in others[:3]],
            ],
        )

    def test_baseline_summary_of_a_broken_check_is_incomplete(self):
        for label, health in [
            ("no finding", "echo 'OK: fine'\nexit 1\n"),
            ("no output", "exit 255\n"),
            ("ssh broke after a finding", "echo 'FAIL: unit failed: a.service'\nexit 255\n"),
        ]:
            with self.subTest(label):
                text = "\n".join(self.run_baseline(health)[0])
                self.assertIn("incomplete", text)
                self.assertNotIn("no findings", text)
                self.assertEqual("a.service" in text, "a.service" in health)

    def test_baseline_summary_is_limited_and_says_so(self):
        baseline, _ = self.run_baseline(
            'for i in $(seq 40); do echo "FAIL: unit failed: u$i.service"; done\nexit 1\n'
        )
        shown = sum("FAIL:" in line for line in baseline)
        self.assertEqual(shown, 10)
        self.assertIn(f"{40 - shown} more", baseline[-1])

    def test_baseline_summary_ends_with_the_deciding_lines(self):
        # Run 51104588358 (#531): 20 relabel lines hid the failed units.
        directories = "mislabeled /etc directories: /etc/foomatic/hashes.d=1 /etc/systemd/system=40"
        label = "label of /etc/foomatic/hashes.d/hashes.new: mislabeled"
        baseline, _ = self.run_baseline(
            "echo 'FAIL: unit failed: libstoragemgmt.service'\n"
            "echo 'FAIL: 41 path(s) under /etc or /var/home are mislabeled'\n"
            f"echo '  {directories}'\n"
            f"echo '  {label}'\n"
            "for i in $(seq 20); do"
            ' echo "    Would relabel /etc/systemd/system/u$i from a to b"; done\n'
            "echo '    Would relabel /var/home/user/x from a to b'\n"
            "exit 1\n"
        )
        kinds = [
            next(
                (
                    kind
                    for kind in ("Would relabel", "17 more", "/var/home not", directories, "FAIL:")
                    if kind in line
                ),
                line,
            )
            for line in baseline[1:]
        ]
        self.assertEqual(
            kinds,
            ["Would relabel"] * 3
            + ["17 more", "/var/home not", directories]
            + ["FAIL:"] * 2
            + [f"[baseline] {label}"],
        )
        self.assertIn("libstoragemgmt.service", "\n".join(baseline))

    def test_baseline_summary_cuts_long_lines_visibly(self):
        for prefix, limit in [("FAIL: ", 200), ("  mislabeled /etc directories: ", 300)]:
            for length in (limit, limit + 1):
                with self.subTest(prefix=prefix, length=length):
                    text = prefix.strip() + " "
                    text += "x" * (length - len(text))
                    baseline, _ = self.run_baseline(
                        f"echo '{prefix[: len(prefix) - len(prefix.lstrip())]}{text}'\nexit 1\n"
                    )
                    expected = text if length == limit else text[:limit] + "..."
                    self.assertIn(f"[baseline] {expected}", baseline)

    def test_clean_and_incomplete_baselines_keep_the_label_line(self):
        label = "label of /etc/foomatic/hashes.d/hashes.new: as the policy says"
        baseline, _ = self.run_baseline(f"echo '  {label}'\nexit 0\n")
        self.assertEqual(baseline[1:], ["[baseline] no findings", f"[baseline] {label}"])
        baseline, _ = self.run_baseline(f"echo '  {label}'\nexit 255\n")
        self.assertEqual(baseline[1], f"[baseline] {label}")
        self.assertIn("incomplete", baseline[-1])

    def test_baseline_summary_repeats_the_lsm_lines(self):
        label = "label of /etc/foomatic/hashes.d/hashes.new: mislabeled"
        lsm = "echo 'lsm: one'\necho 'lsm: two'\necho '    journal: lsm: quoted'\n"
        shown = ["[baseline] lsm: one", "[baseline] lsm: two"]
        baseline, _ = self.run_baseline(f"echo '  {label}'\n{lsm}exit 0\n")
        self.assertEqual(
            baseline[1:], ["[baseline] no findings", *shown, f"[baseline] {label}"]
        )
        fail = "FAIL: unit failed: a.service"
        baseline, _ = self.run_baseline(f"echo '{fail}'\necho '  {label}'\n{lsm}exit 1\n")
        self.assertEqual(
            baseline[1:], [*shown, f"[baseline] {fail}", f"[baseline] {label}"]
        )

    def test_a_finding_still_fails_without_report_mode(self):
        rc, _, output = self.run_health_check(
            "echo 'FAIL: unit failed: a.service'\nexit 1\n", "assert_system_healthy test"
        )
        self.assertEqual(rc, 1, output)
        self.assertIn("[health] FAIL: unit failed: a.service", output)
        self.assertNotIn("PASSED", output)

    def test_plan_mode_prints_the_baseline_just_before_it_passes(self):
        lines = [line.strip() for line in HARNESS.splitlines()]
        passed = lines.index('step "=== ostree-rebase-plan PASSED ==="')
        self.assertEqual(lines[passed - 1], "print_health_baseline")

    def test_cloud_init_package_names_match_the_base(self):
        # Execute the real distro selection and real cloud-config heredoc,
        # without downloading or modifying a disk.
        selection = BASE[BASE.index('case "$PACKAGE_BASE" in') : BASE.index("\nesac") + 6]
        seed = BASE[
            BASE.index('cat > "$USER_DATA" <<EOF') : BASE.index(
                "\nEOF", BASE.index('cat > "$USER_DATA" <<EOF')
            )
            + 4
        ]
        for base, expected in [
            ("ubuntu-cloud", "network-manager"),
            ("debian-cloud", "network-manager"),
            ("fedora-cloud", "NetworkManager"),
            ("fedora-workstation", "NetworkManager"),
        ]:
            with self.subTest(base=base), tempfile.TemporaryDirectory() as directory:
                output = Path(directory) / "cloud-config"
                env = {
                    **os.environ,
                    "PACKAGE_BASE": base,
                    "USER_DATA": str(output),
                    "SSH_PUBLIC_KEY": "ssh-ed25519 TEST",
                    "FEDORA_CLOUD_URL": "https://example/fedora",
                    "UBUNTU_CLOUD_URL": "https://example/ubuntu",
                    "FEDORA_CLOUD_SHA256": "0",
                    "UBUNTU_CLOUD_SHA256": "0",
                    "DEBIAN_CLOUD_URL": "https://example/debian",
                    "DEBIAN_CLOUD_SHA512": "0",
                }
                subprocess.run(["bash", "-euc", selection + "\n" + seed], env=env, check=True)
                packages = output.read_text().split("packages:\n", 1)[1].split("runcmd:", 1)[0]
                self.assertEqual(
                    [line.removeprefix("  - ") for line in packages.splitlines()],
                    ["openssh-server", "podman", expected],
                )

    def test_package_base_checksum_uses_the_published_algorithm(self):
        # Debian publishes SHA512SUMS only; the other bases pin SHA256.
        # Run the real selection and verification, with the overrides.
        selection = BASE[BASE.index('case "$PACKAGE_BASE" in') : BASE.index("\nesac") + 6]
        verify = next(
            line for line in BASE.splitlines() if line.endswith('sum -c -') or line.endswith('" -c -')
        )
        image = b"image"
        for base, variable, digest in [
            ("debian-cloud", "E2E_PACKAGE_BASE_SHA512", hashlib.sha512),
            ("ubuntu-cloud", "E2E_PACKAGE_BASE_SHA256", hashlib.sha256),
            ("fedora-cloud", "E2E_PACKAGE_BASE_SHA256", hashlib.sha256),
        ]:
            for content, passes in [(image, True), (b"tampered", False)]:
                with self.subTest(base=base, passes=passes), tempfile.TemporaryDirectory() as directory:
                    source = Path(directory) / "image.qcow2"
                    source.write_bytes(content)
                    env = {
                        **os.environ,
                        "PACKAGE_BASE": base,
                        "SOURCE_PATH": str(source),
                        "E2E_PACKAGE_BASE_URL": "https://example/image.qcow2",
                        variable: digest(image).hexdigest(),
                        **{
                            f"{distro}_CLOUD_{key}": "0"
                            for distro in ("FEDORA", "UBUNTU", "DEBIAN")
                            for key in ("URL", "NAME", "SHA256", "SHA512")
                        },
                    }
                    result = subprocess.run(
                        ["bash", "-euc", selection + "\n" + verify], env=env, capture_output=True
                    )
                    self.assertEqual(result.returncode == 0, passes, result.stderr)

    def test_previous_system_id_matches_the_package_base(self):
        start = HARNESS.index('    case "$E2E_PACKAGE_BASE" in\n        ubuntu-cloud)')
        check = HARNESS[start : HARNESS.index("esac", start) + 4]
        accepted = HARNESS[HARNESS.index('    case "$E2E_PACKAGE_BASE" in') :]
        accepted = accepted[: accepted.index("esac") + 4]
        for base, distro in [
            ("debian-cloud", "debian"),
            ("ubuntu-cloud", "ubuntu"),
            ("fedora-cloud", "fedora"),
            ("fedora-workstation", "fedora"),
        ]:
            with self.subTest(base=base):
                script = 'soft_fail() { echo "$*"; exit 1; }\n' + accepted + "\n" + check
                env = {**os.environ, "E2E_PACKAGE_BASE": base, "SOURCE_ID": distro}
                subprocess.run(["bash", "-euc", script], env=env, check=True)

    def test_migrations_ask_for_boot_diagnostics_explicitly(self):
        # himachal (2026-12-04): CI=true copied from here to a laptop turned
        # off its boot splash. The tool reads only --debug-boot or
        # BOOTC_MIGRATE_DEBUG_BOOT now, so the harness must pass one of them.
        commands = [
            line.strip()
            for line in HARNESS.splitlines()
            if line.strip().startswith('MIGRATE_CMD="')
            and ("bootc-migrate" in line or "bootc-rebase" in line)
        ]
        self.assertEqual(len(commands), 3, commands)
        for command in commands:
            with self.subTest(command=command):
                self.assertNotIn("CI=true", command)
                self.assertTrue(
                    "--debug-boot" in command
                    or "BOOTC_MIGRATE_DEBUG_BOOT=1" in command
                )

    def test_package_manager_fixture_is_valid_ini_and_keeps_marker(self):
        # Evaluate the exact echo payload written immediately before dnf runs.
        line = next(
            line.strip()
            for line in HARNESS.splitlines()
            if "e2e-package-manager-edit" in line and ">> /etc/dnf/dnf.conf" in line
        )
        command = line.split(" >> ", 1)[0]
        marker = subprocess.check_output(["bash", "-ec", command], text=True)
        config = configparser.ConfigParser()
        config.read_string("[main]\ngpgcheck=1\n" + marker)
        self.assertEqual(dict(config["main"]), {"gpgcheck": "1"})
        self.assertIn("e2e-package-manager-edit", marker)
        self.assertIn("package-manager sidecar does not contain the source edit", HARNESS)

    def test_package_install_asserts_status_and_commit_reminder(self):
        block = HARNESS.split("assert_package_install() {", 1)[1].split("assert_system_healthy", 1)[1]
        self.assertIn('assert_l2_present "package-install" "/var/tmp/bootc-rebase" "package -> ostree via PackageInstall"', block)
        self.assertIn("Migrated from:", block)
        self.assertIn("Rollback entry:", block)
        self.assertIn("Software report:", block)
        self.assertIn("run \\`bootc-rebase commit\\` when ready", block)
        self.assertIn("carried-etc.txt", block)
        self.assertIn("package-host migration follow-up pending", block)

    def test_bootloader_trial_uses_writable_staging_through_undo(self):
        block = HARNESS.split('if [ "$E2E_MODE" = "bootloader-trial" ]; then', 1)[1]
        block = block.split('step "===', 1)[0]
        self.assertNotIn("/usr/local/bin", block)
        self.assertIn("umask 077; mktemp -d /var/tmp/bootc-trial.XXXXXXXX", block)
        for operation in ["--to systemd-boot", "--promote", "--undo"]:
            calls = [
                line for line in HARNESS.splitlines() if "migrate-bootloader " + operation in line
            ]
            self.assertEqual(len(calls), 1)
            self.assertIn("$TRIAL_BIN_DIR/bootc-rebase", calls[0])

    def test_discovery_diagnostics_preserve_stage_failure(self):
        start = HARNESS.index(
            "    if ! ssh $SSH_OPTS root@localhost",
            HARNESS.index('step "=== bootloader-trial: staging'),
        )
        end = HARNESS.index("    TRIAL_ID=", start)
        block = HARNESS[start:end]
        for stage_status, diagnostic_status in [(1, 0), (1, 23), (0, 0)]:
            with self.subTest(stage=stage_status, diagnostic=diagnostic_status):
                with tempfile.TemporaryDirectory() as directory:
                    script = block.replace(
                        "/tmp/bootloader-trial-stage.log", str(Path(directory) / "stage.log")
                    )
                    stubs = """
ssh() {
    case "$*" in
        *migrate-bootloader*) echo stage-output; return "$STAGE_STATUS" ;;
        *) cat >/dev/null; echo diagnostic-output; return "$DIAGNOSTIC_STATUS" ;;
    esac
}
"""
                    result = subprocess.run(
                        ["bash", "-euc", stubs + script],
                        env={
                            **os.environ,
                            "SSH_OPTS": "",
                            "TRIAL_BIN_DIR": "/fixture",
                            "VM_TARGET_IMAGE": "example.invalid/test",
                            "STAGE_STATUS": str(stage_status),
                            "DIAGNOSTIC_STATUS": str(diagnostic_status),
                        },
                        capture_output=True,
                        text=True,
                        check=False,
                    )
                    self.assertEqual(result.returncode, stage_status)
                    self.assertIn("[bootloader-stage] stage-output", result.stdout)
                    self.assertEqual("diagnostic-output" in result.stdout, stage_status != 0)
                    self.assertEqual(
                        "WARN: could not collect" in result.stdout, diagnostic_status != 0
                    )

    def test_remote_diagnostics_retain_early_failures_and_continue(self):
        body = HARNESS.split("<<'TRIAL_DISCOVERY_DIAGNOSTICS'\n", 1)[1].split(
            "\nTRIAL_DISCOVERY_DIAGNOSTICS", 1
        )[0]
        with tempfile.TemporaryDirectory() as directory:
            fixture = Path(directory)
            (fixture / "cmdline").write_text("ostree=/fixture/deployment\n")
            bls = fixture / "boot/loader/entries"
            bls.mkdir(parents=True)
            (bls / "fixture.conf").write_text("title test fixture\n")
            body = body.replace("/proc/cmdline", str(fixture / "cmdline"))
            for path in ["/sysroot", "/usr/lib/modules", "/boot"]:
                body = body.replace(path, str(fixture / path.lstrip("/")))
            stubs = """
ostree() { echo ostree-attempt; return "$OSTREE_STATUS"; }
readlink() { echo readlink-attempt; return "$READLINK_STATUS"; }
find() { echo find-attempt; return "$FIND_STATUS"; }
uname() { echo fixture-kernel; }
"""
            for failures in [(0, 0, 0), (7, 0, 0), (0, 7, 0), (0, 0, 7)]:
                with self.subTest(failures=failures):
                    result = subprocess.run(
                        ["bash", "-uc", stubs + body],
                        env={
                            **os.environ,
                            **dict(
                                zip(
                                    ["OSTREE_STATUS", "READLINK_STATUS", "FIND_STATUS"],
                                    map(str, failures),
                                    strict=True,
                                )
                            ),
                        },
                        capture_output=True,
                        text=True,
                        check=False,
                    )
                    self.assertEqual(result.returncode, int(any(failures)))
                    self.assertIn("ostree-attempt", result.stdout)
                    self.assertIn("readlink-attempt", result.stdout)
                    self.assertIn("fixture-kernel", result.stdout)
                    self.assertIn("title test fixture", result.stdout)

    def test_disk_dump_shows_the_login_state_without_a_password_hash(self):
        # A swapped VM started and refused every login (run 50989016549), and
        # the log could not say why. Run the real dump on a disk tree.
        start = HARNESS.index("<<'DISKDUMP'")
        script = HARNESS[HARNESS.index("\n", start) + 1 : HARNESS.index("\nDISKDUMP\n", start)]
        with tempfile.TemporaryDirectory() as directory:
            disk = Path(directory)
            ssh = disk / "state/os/default/var/roothome/.ssh"
            ssh.mkdir(parents=True)
            (ssh / "authorized_keys").write_text("ssh-ed25519 TEST\n")
            etc = disk / "state/deploy/abc/etc"
            (etc / "ssh/sshd_config.d").mkdir(parents=True)
            (etc / "shadow").write_text(
                "root:!unprovisioned:15289::::::\nrealuser:$6$SECRETHASH:20000::::::\n"
            )
            (etc / "passwd").write_text("root:x:0:0::/root:/bin/bash\n")
            (etc / "ssh/sshd_config").write_text("# note\nUsePAM yes\n")
            (etc / "ssh/sshd_config.d/90-e2e.conf").write_text("PermitRootLogin yes\n")
            out = subprocess.run(
                ["bash", "-s", directory], input=script, capture_output=True, text=True, check=True
            ).stdout
        for expected in (
            "roothome/.ssh/authorized_keys",
            "root: password locked",
            "realuser: password set",
            "UsePAM yes",
            "PermitRootLogin yes",
        ):
            self.assertIn(expected, out)
        self.assertNotIn("SECRETHASH", out)

    def test_remote_setup_propagates_failed_executable_staging(self):
        setup = HARNESS.split("<<'TRIAL_BIN_SETUP'\n", 1)[1].split("\nTRIAL_BIN_SETUP", 1)[0]
        with tempfile.TemporaryDirectory() as directory:
            for name in ["bootc-rebase", "bootc-migrate"]:
                (Path(directory) / name).touch()
            # Inject only stat's root ownership result; no host permission changes.
            stubs = "stat() { if [[ $2 == '%u:%a' ]]; then echo 0:700; else echo 0; fi; }; "
            result = subprocess.run(
                ["bash", "-c", stubs + "chmod() { return 17; }; " + setup, "bash", directory],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(result.returncode, 17)
            # Replacing a staged binary with a symlink must fail before chmod.
            binary = Path(directory) / "bootc-rebase"
            binary.unlink()
            binary.symlink_to("bootc-migrate")
            result = subprocess.run(
                ["bash", "-c", stubs + "chmod() { echo REACHED; }; " + setup, "bash", directory],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn("REACHED", result.stdout)


GEOCLUE_TIMEOUT_LOG = """\
\x1b[1;34m[e2e 21:16:01] === post-migration: system health ===\x1b[0m
[health]   system state: degraded
[health]   boot completed degraded; failed units are checked below
[health] FAIL: unit failed: geoclue.service
[health]     \u00d7 geoclue.service - Location Lookup Service
[health]          Loaded: loaded (/usr/lib/systemd/system/geoclue.service; static)
[health]          Active: failed (Result: timeout) since Fri 2026-11-13 21:16:58 UTC; 3min ago
[health]         Process: 3726 ExecStart=/usr/libexec/geoclue (code=killed, signal=TERM)
[health]   ok: system D-Bus is active
FAIL: the migrated system is not healthy (see the [health] lines above)
"""


class LivedInFingerprints(unittest.TestCase):
    """#167 D11: the lived-in fixture enrols a fingerprint and checks it."""

    def run_fixture(self, damage):
        # The real functions of lived-in.sh on a scratch directory: seed, then
        # `damage` in place of the migration, then assert.
        script = (ROOT / "tests/lived-in.sh").read_text()
        functions = script[script.index("fail() {") : script.index('case "$MODE" in')]
        with tempfile.TemporaryDirectory() as directory:
            return subprocess.run(
                ["bash", "-c", "set -euo pipefail\n" + functions
                 + "seed_fingerprint\n" + damage + "\nassert_fingerprint\n"],
                env={**os.environ, "ADMIN": "e2eadmin",
                     "FPRINT_DIR": f"{directory}/fprint",
                     "EXPECT": f"{directory}/expect",
                     "EXPECT_FILE": f"{directory}/expect"},
                capture_output=True, text=True, check=False,
            )

    def test_a_kept_enrolment_passes(self):
        result = self.run_fixture(":")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("OK:", result.stdout)

    def test_a_lost_or_changed_enrolment_fails(self):
        for damage in (
            'rm -r "$FPRINT_DIR"',
            'find "$FPRINT_DIR" -type f -delete',
            'find "$FPRINT_DIR" -type f -exec sh -c \'echo x >> "$1"\' _ {} +',
            'find "$FPRINT_DIR" -type f -exec chmod 644 {} +',
            'chmod 755 "$FPRINT_DIR/$ADMIN"',
        ):
            with self.subTest(damage=damage):
                result = self.run_fixture(damage)
                self.assertIn("FAIL:", result.stdout, result.stderr)
                self.assertNotEqual(result.returncode, 0)

    def test_the_fixture_runs_both_halves(self):
        script = (ROOT / "tests/lived-in.sh").read_text()
        seed = script[script.index("\nseed() {") : script.index("\nassert_lived_in() {")]
        check = script[script.index("\nassert_lived_in() {") : script.index('case "$MODE" in')]
        self.assertRegex(seed, r"(?m)^    seed_fingerprint$")
        self.assertRegex(check, r"(?m)^    assert_fingerprint$")


class LivedInPasswordLogin(unittest.TestCase):
    """#1132: after the move, the lived-in fixture types the password into su."""

    def run_check(self, accepts, setup=":"):
        # The real functions of lived-in.sh, with a stand-in su that prompts on
        # the pty and runs the command only when `accepts` holds.
        script = (ROOT / "tests/lived-in.sh").read_text()
        functions = script[script.index("fail() {") : script.index('case "$MODE" in')]
        with tempfile.TemporaryDirectory() as directory:
            su = Path(directory) / "su"
            su.write_text(
                "#!/bin/bash\n"
                "read -rsp 'Password: ' password\n"
                f"{accepts} || {{ echo 'su: Authentication failure'; exit 1; }}\n"
                'exec /bin/bash -c "$4"\n'
            )
            su.chmod(0o755)
            return subprocess.run(
                ["bash", "-c", "set -euo pipefail\n" + functions
                 # The account switch needs root; the login itself does not.
                 + 'as_admin() { "$@"; }\n' + setup + "\nassert_password_login\n"],
                env={**os.environ, "ADMIN": "e2eadmin",
                     "ADMIN_PASSWORD": "right-password",
                     "PATH": f"{directory}:{os.environ['PATH']}"},
                capture_output=True, text=True, check=False, timeout=200,
            )

    def assert_fails(self, result):
        self.assertIn("FAIL:", result.stdout, result.stderr)
        self.assertNotIn("OK:", result.stdout)

    def test_only_the_seeded_password_logging_in_passes(self):
        result = self.run_check('[ "$password" = right-password ]')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stdout.count("OK:"), 1, result.stdout)
        self.assertNotIn("FAIL:", result.stdout)

    def test_a_refused_login_fails(self):
        self.assert_fails(self.run_check("false"))

    def test_an_accepted_wrong_password_fails(self):
        self.assert_fails(self.run_check("true"))

    def test_a_missing_python3_fails(self):
        result = self.run_check('[ "$password" = right-password ]', setup="PATH=")
        self.assert_fails(result)
        self.assertIn("python3", result.stdout)

    def test_the_login_mode_takes_the_account_and_password(self):
        # The package-install commit check logs in realuser through this mode.
        script = (ROOT / "tests/lived-in.sh").read_text()
        functions = script[script.index("fail() {") : script.index('case "$MODE" in')]
        dispatch = script[script.index('case "$MODE" in') :]
        stubs = """
as_admin() { "$@"; }
assert_password_login() { echo "login $ADMIN $ADMIN_PASSWORD"; }
MODE="$1"
"""
        result = subprocess.run(
            ["bash", "-c", "set -euo pipefail\n" + functions + stubs + dispatch,
             "lived-in", "login", "realuser", "secret"],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(result.stdout, "login realuser secret\n", result.stderr)

    def test_the_assert_mode_runs_the_login(self):
        script = (ROOT / "tests/lived-in.sh").read_text()
        check = script[script.index("\nassert_lived_in() {") : script.index('case "$MODE" in')]
        self.assertRegex(check, r"(?m)^    assert_password_login$")


class CommittedAccountChecks(unittest.TestCase):
    """#1132: after the commit, the account, login, SSH key and profile stay."""

    def run_check(self, broken="", before="uid=1000(realuser) groups=1000(realuser)",
                  sysroot_now="5000"):
        # check_committed with the guest replaced by a stub. `broken` names the
        # one item that the commit lost.
        start = HARNESS.index("        check_committed() {")
        end = HARNESS.index("\n        }\n", start) + 11
        helper_start = HARNESS.index("        avail_bytes() {")
        helper = HARNESS[helper_start : HARNESS.index("\n        }\n", helper_start) + 11]
        stubs = r"""
set -euo pipefail
SSH_OPTS=; SCRIPT_DIR="$PWD/tests"
soft_fail() { echo "FAIL: $*"; }
ssh() {
    case "${!#}" in
        "id realuser"*) [ "$BROKEN" = id ] && echo "uid=1001(realuser)" || echo "$ID_BEFORE" ;;
        *"bash -s -- login realuser e2e-package-password") cat >/dev/null; [ "$BROKEN" != login ] ;;
        *authorized_keys*) [ "$BROKEN" != key ] ;;
        *e2e-package.nmconnection*) [ "$BROKEN" != profile ] ;;
        *home-package-marker*) echo package-home-data ;;
        *os-release*) printf Bonito ;;
        "efibootmgr -v") printf 'Boot0001* Bonito\tHD(1)/\\EFI\\fedora\\shimx64.efi\n' ;;
        *"df -B1"*"/sysroot"*) echo "$SYSROOT_NOW" ;;
        *"df -B1"*"/boot"*) echo 100 ;;
        *e2e-reclaim-probe*) [ "$BROKEN" != probe ] ;;
        *"commit --plan-json"*) [ "$BROKEN" = replan ] ;;
        *"ls -A /sysroot"*) [ "$BROKEN" = touched ] && date +%s%N || echo listing ;;
        *rollback.json*) [ "$BROKEN" != back ] ;;
    esac
}
"""
        with tempfile.TemporaryDirectory() as state:
            return subprocess.run(
                ["bash", "-c", stubs + helper + HARNESS[start:end] + 'check_committed "after commit"'],
                cwd=ROOT,
                env={**os.environ, "BROKEN": broken, "ID_BEFORE": before,
                     "REALUSER_ID": before, "USER_HOME": "/var/home/realuser", "STATE": state,
                     "SYSROOT_AVAIL_BEFORE": "1000", "BOOT_AVAIL_BEFORE": "100",
                     "SYSROOT_NOW": sysroot_now},
                capture_output=True, text=True, check=False,
            )

    def test_an_intact_account_passes(self):
        result = self.run_check()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("FAIL:", result.stdout)

    def test_each_loss_fails(self):
        for broken, message in (
            ("id", "uid or groups"),
            ("login", "password login"),
            ("key", "SSH key"),
            ("profile", "NetworkManager"),
        ):
            with self.subTest(broken):
                result = self.run_check(broken)
                self.assertEqual(result.stdout.count("FAIL:"), 1, result.stdout + result.stderr)
                self.assertIn(message, result.stdout)

    def test_each_space_reclaim_failure_fails(self):
        # #1165: free space that did not grow, a full /var, a second commit
        # that still has a plan, a changed /sysroot, and a snapshot that is back.
        for broken, sysroot_now, message in (
            ("", "1000", "no more free bytes"),
            ("", "", "unreadable"),
            ("probe", "5000", "probe write"),
            ("replan", "5000", "second commit"),
            ("touched", "5000", "changed /sysroot"),
            ("back", "5000", "is back"),
        ):
            with self.subTest(broken or sysroot_now):
                result = self.run_check(broken, sysroot_now=sysroot_now)
                self.assertEqual(result.stdout.count("FAIL:"), 1, result.stdout + result.stderr)
                self.assertIn(message, result.stdout)

    def test_the_reclaimed_space_is_read_from_the_same_path_before_and_after(self):
        helper = HARNESS[HARNESS.index("        avail_bytes() {") :]
        helper = helper[: helper.index("\n        }\n")]
        self.assertIn("df -B1 --output=avail", helper)
        self.assertLess(HARNESS.index("SYSROOT_AVAIL_BEFORE=$(avail_bytes /sysroot"),
                        HARNESS.index("APP_OUT=$(app_way_back remove)"))
        self.assertIn("avail_now=$(avail_bytes /sysroot", HARNESS)

    def test_the_app_is_installed_before_the_free_bytes_are_read(self):
        # The Flatpak runtime lands on /sysroot. Installed after the baseline,
        # it would eat the space that the commit frees (review of #1341).
        start = HARNESS.index("SYSROOT_AVAIL_BEFORE=$(avail_bytes /sysroot")
        prepare = HARNESS.index("app_prepare | ", HARNESS.rindex("step \"=== package-install: commit", 0, start))
        self.assertLess(prepare, start)
        between = HARNESS[start : HARNESS.index("check_committed() {", start)]
        for install in ("flatpak install", "APP_NEEDS_CMD", "app.flatpak", "app_prepare"):
            self.assertNotIn(install, between)

    def test_only_the_prepare_step_installs_the_app(self):
        start = HARNESS.index("app_prepare() {")
        prepare = HARNESS[start : HARNESS.index("\napp_drive() {", start)]
        drive = HARNESS[HARNESS.index("\napp_drive() {") : HARNESS.index("\napp_way_back() {")]
        self.assertIn("flatpak install", prepare)
        self.assertIn("APP_NEEDS_CMD", prepare)
        self.assertNotIn("flatpak install", drive)
        self.assertNotIn("APP_NEEDS_CMD", drive)
        self.assertIn("app_prepare", drive)

    def test_the_plan_is_read_without_applying_before_the_removal(self):
        start = HARNESS.index("SYSROOT_AVAIL_BEFORE=$(avail_bytes /sysroot")
        block = HARNESS[start : HARNESS.index("APP_OUT=$(app_way_back remove)", start)]
        self.assertIn("bootc-rebase commit --plan-json", block)
        self.assertNotIn("--apply", block)
        for kept in ("/sysroot/usr", "/sysroot/etc", "/var/lib/bootc-rebase/package-rollback.json"):
            self.assertIn(kept, block)

    def test_the_app_is_cancelled_first_and_its_dialog_is_shot_to_the_bottom(self):
        driver = (ROOT / "tests/app-way-back-driver.py").read_text()
        remove = driver[driver.index('if action == "remove":') : driver.index("def main()")]
        self.assertLess(remove.index("app-remove-dialog-bottom.png"), remove.index('"response", "cancel"'))
        self.assertLess(remove.index('"response", "cancel"'), remove.index('"response", "remove"'))
        self.assertIn("get_extra_child", driver)

    def test_an_account_missing_before_the_commit_fails(self):
        result = self.run_check(before="")
        self.assertIn("uid or groups", result.stdout, result.stderr)

    def test_the_account_is_recorded_before_the_commit(self):
        record = HARNESS.index('REALUSER_ID=$(ssh $SSH_OPTS root@localhost "id realuser"')
        self.assertLess(record, HARNESS.index("APP_OUT=$(app_way_back remove)"))
        self.assertLess(record, HARNESS.index("bootc-rebase commit --apply --yes\""))


class AppStep(unittest.TestCase):
    """Run 53147824505: the switched system (fedora-bootc) had no Flatpak, so
    the app never ran and the only failure said the row removed nothing."""

    def drive(self, install_works):
        start = HARNESS.index("# The installed app does the step")
        functions = HARNESS[start : HARNESS.index("\napp_way_back() {", start)]
        # The VM: no flatpak until the harness installs it on a writable /usr.
        stubs = r"""
set -euo pipefail
SSH_OPTS=
ssh() {
    local command="${!#}"
    printf '%s\n---\n' "$command" >> "$STATE/calls"
    case "$command" in
        *"dnf -y install flatpak"*) [ "$INSTALL_WORKS" = 1 ] && touch "$STATE/flatpak" ;;
        "command -v flatpak"*) test -e "$STATE/flatpak" ;;
        "flatpak info"*) return 1 ;;
        *"app-way-back-driver.py remove"*) cat >/dev/null; echo "RESULT ok removed" ;;
        *) cat >/dev/null ;;
    esac
}
"""
        with tempfile.TemporaryDirectory() as state:
            bundle = Path(state, "app.flatpak")
            bundle.write_text("bundle")
            result = subprocess.run(
                ["bash", "-c", f"{stubs}{functions}\napp_drive remove"],
                cwd=ROOT,
                env={**os.environ, "STATE": state, "E2E_APP_FLATPAK": str(bundle),
                     "INSTALL_WORKS": "1" if install_works else "0"},
                capture_output=True,
                text=True,
                stdin=subprocess.DEVNULL,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            return result.stdout, Path(state, "calls").read_text()

    def test_a_vm_without_flatpak_gets_it_before_the_app(self):
        output, calls = self.drive(install_works=True)
        self.assertIn("RESULT ok removed", output)
        self.assertLess(calls.index("bootc usr-overlay"), calls.index("flatpak install --system"))

    def test_a_vm_that_cannot_get_flatpak_says_so(self):
        output, calls = self.drive(install_works=False)
        (result,) = [line for line in output.splitlines() if line.startswith("RESULT ")]
        self.assertTrue(result.startswith("RESULT fail "), result)
        self.assertIn("flatpak", result)
        self.assertNotIn("flatpak install --system", calls)

    def test_the_remove_failure_repeats_why_the_app_failed(self):
        start = HARNESS.index("            APP_OUT=$(app_way_back remove)")
        block = HARNESS[start : HARNESS.index("            fetch_app_shots", start)]
        why = HARNESS.index("app_why() {")
        helper = HARNESS[why : HARNESS.index("\n}\n", why) + 3]
        for output, reason in (
            ("  [app] RESULT fail no remove dialog: refused\n  [app] later noise", "no remove dialog: refused"),
            ("  [app] sh: line 4: flatpak: command not found\n\n", "flatpak: command not found"),
            ("", "no output"),
        ):
            with self.subTest(output):
                result = subprocess.run(
                    ["bash", "-c", "set -euo pipefail\n" + helper
                     + 'app_way_back() { printf "%s" "$OUTPUT"; }\nsoft_fail() { echo "FAIL: $*"; }\n' + block],
                    env={**os.environ, "OUTPUT": output},
                    capture_output=True,
                    text=True,
                    check=True,
                )
                (failure,) = [line for line in result.stdout.splitlines() if line.startswith("FAIL: ")]
                self.assertIn(reason, failure)


class KnownFlakeSignature(unittest.TestCase):
    """tests/e2e-known-flake.sh decides the one e2e retry (#368)."""

    def matches(self, log):
        with tempfile.NamedTemporaryFile("w", suffix=".log", delete=False) as handle:
            handle.write(log)
        try:
            result = subprocess.run(
                [str(ROOT / "tests/e2e-known-flake.sh"), handle.name], check=False
            )
        finally:
            os.unlink(handle.name)
        return result.returncode == 0

    def test_geoclue_timeout_alone_matches(self):
        self.assertTrue(self.matches(GEOCLUE_TIMEOUT_LOG))
        # A baseline health report of the same unit does not change that.
        baseline = "[health] FAIL: unit failed: geoclue.service\n"
        baseline += "NOTE: baseline health findings above are reported, not asserted\n"
        self.assertTrue(self.matches(baseline + GEOCLUE_TIMEOUT_LOG))

    def test_every_other_failure_does_not_match(self):
        verdict = "FAIL: the migrated system is not healthy (see the [health] lines above)\n"
        cases = {
            "empty log": "",
            "passing run": "OK: migration complete\n",
            "a second failed unit": GEOCLUE_TIMEOUT_LOG.replace(
                verdict,
                "[health] FAIL: unit failed: power-profiles-daemon.service\n"
                "[health]          Active: failed (Result: timeout)\n" + verdict,
            ),
            "another unit times out": GEOCLUE_TIMEOUT_LOG.replace(
                "geoclue.service", "gdm.service"
            ),
            "geoclue crashed, not timed out": GEOCLUE_TIMEOUT_LOG.replace(
                "Result: timeout", "Result: core-dump"
            ),
            "another assertion failed": GEOCLUE_TIMEOUT_LOG
            + "FAIL: /home did not survive\n",
            "an earlier assertion failed": "FAIL: the ESP was not restored\n"
            + GEOCLUE_TIMEOUT_LOG,
            "an error elsewhere": "ERROR: bootc install failed\n" + GEOCLUE_TIMEOUT_LOG,
            "a panic elsewhere": "thread 'main' panicked at src/main.rs\n"
            + GEOCLUE_TIMEOUT_LOG,
            "no health verdict": GEOCLUE_TIMEOUT_LOG.replace(verdict, ""),
            "health failed for another check": GEOCLUE_TIMEOUT_LOG.replace(
                verdict, "[health] FAIL: logind does not answer\n" + verdict
            ),
        }
        for name, log in cases.items():
            with self.subTest(name):
                self.assertFalse(self.matches(log))

    def count_luks_prompts(self, capture):
        start = HARNESS.index("count_luks_prompts() {")
        function = HARNESS[start : HARNESS.index("\n}\n", start) + 3]
        with tempfile.TemporaryDirectory() as directory:
            log = Path(directory) / "qemu.log"
            log.write_bytes(capture)
            result = subprocess.run(
                ["bash", "-euc", function + 'count_luks_prompts "$1"', "-", str(log)],
                check=True, capture_output=True, text=True,
            )
        return int(result.stdout)

    def test_luks_prompt_split_by_a_kernel_line_still_counts(self):
        # Serial capture from run 47380286120 attempt 1, fourth boot: a kernel
        # line landed inside the prompt and the passphrase was never sent.
        split = (
            b"[    3.554280] systemd-tty-ask-password-agent[486]: Starting password query on /dev/ttyS0.\n"
            b"\x1b[0;1;39mPlease enter passphrase for disk[    4.152465] fbcon: bochs-drmdrmfb (fb0) is primary device\n"
            b" root: (press TAB for no echo) \x1b[0m[    4.183428] Console: switching to colour frame buffer device 160x50\n"
            b"systemd-vconsole-setup.service: Deactivated successfully.\n"
        )
        whole = b"\x1b[0;1;39mPlease enter passphrase for disk root: (press TAB for no echo) \x1b[0m\r\n"
        self.assertEqual(self.count_luks_prompts(split), 1)
        self.assertEqual(self.count_luks_prompts(whole + b"booted\n" + split), 2)
        # The prompt has no trailing newline when the boot waits on it.
        self.assertEqual(self.count_luks_prompts(whole + whole.rstrip()), 2)
        self.assertEqual(self.count_luks_prompts(b"[    1.0] no prompt yet\n"), 0)
        self.assertEqual(self.count_luks_prompts(b""), 0)

    def test_workflow_retries_once_and_only_on_the_signature(self):
        workflow = (
            ROOT.parent / ".github/workflows/bootc-migrate-e2e-tests.yml"
        ).read_text()
        step = workflow[workflow.index("- name: Run E2E test suite") :]
        step = step[: step.index("\n      - name:", 1)]
        self.assertEqual(step.count("./tests/run-e2e.sh"), 2)
        self.assertIn("./tests/e2e-known-flake.sh e2e-run.log", step)
        self.assertIn("#368", step)
        # The retry must not restore the first attempt's checkpoint.
        checkpoint = (
            HARNESS.split('CHECKPOINT="$WORKSPACE_DIR/', 1)[1].split('"', 1)[0]
        )
        retry = step[step.index("RETRY 1/1") :]
        self.assertLess(
            retry.index(f"rm -f {checkpoint}"), retry.index("./tests/run-e2e.sh")
        )

    def test_harness_decides_the_signature_opt_out_from_the_target(self):
        # The matrix, the single-cell workflow and the `just e2e*` recipes all
        # run run-e2e.sh. It decides alone, so no caller can forget to opt out.
        decision_start = HARNESS.index('\ncase "$VM_TARGET_IMAGE" in\n    ghcr.io/tuna-os/')
        decision_end = HARNESS.index("\nesac\n", decision_start) + len("\nesac\n")
        migration_step = HARNESS.index('step "=== Running migration inside VM ==="')
        start = HARNESS.index('if [ "$IS_PACKAGE_INSTALL" = true ]; then', migration_step)
        end = HARNESS.index("\n# #256:", start)
        command_builder = HARNESS[start:end]
        self.assertIn('ssh $SSH_OPTS root@localhost "$MIGRATE_CMD"', HARNESS[end:])

        opt_out = "BOOTC_MIGRATE_ALLOW_UNSIGNED"
        script = "\n".join(
            [
                "IS_PACKAGE_INSTALL=false",
                "E2E_PACKAGE_CROSS_FAMILY=0",
                'VM_TARGET_IMAGE="$1"',
                'E2E_MODE="$2"',
                HARNESS[decision_start:decision_end],
                command_builder,
                'printf "%s\\n" "$MIGRATE_CMD"',
            ]
        )
        clean_env = {k: v for k, v in os.environ.items() if k != opt_out}
        digest = "sha256:" + "0" * 64
        for target, opted_out in [
            ("ghcr.io/projectbluefin/dakota:stable", False),
            (f"ghcr.io/projectbluefin/dakota@{digest}", False),
            ("ghcr.io/projectbluefin/dakota-nvidia:stable", False),
            (f"ghcr.io/projectbluefin/dakota-nvidia@{digest}", False),
            ("ghcr.io/projectbluefin/dakota-evil:stable", True),
            (f"ghcr.io/projectbluefin/dakota-evil@{digest}", True),
            ("ghcr.io/projectbluefin/dakota-nvidia-evil:stable", True),
            ("ghcr.io/projectbluefin/dakota/evil:stable", True),
            ("ghcr.io/projectbluefin-evil/dakota:stable", True),
            ("example.com/ghcr.io/projectbluefin/dakota:stable", True),
            ("ghcr.io/projectbluefin/utah:testing", True),
            ("ghcr.io/bootcrew/opensuse-bootc:latest", False),
            ("ghcr.io/bootcrew/ubuntu-bootc:latest", True),
            ("ghcr.io/ublue-os/bluefin:gts", False),
            ("quay.io/fedora/fedora-bootc:44", True),
            ("ghcr.io/tuna-os-fork/marlin:gnome", True),
            ("ghcr.io/tuna-os/marlin:gnome", False),
        ]:
            for mode in ["composefs-migrate", "tui-migrate"]:
                # An exported variable must not weaken the check either.
                for env in [clean_env, {**clean_env, opt_out: "1"}]:
                    with self.subTest(target=target, mode=mode, exported=opt_out in env):
                        command = subprocess.run(
                            ["bash", "-euc", script, "bash", target, mode],
                            env=env,
                            capture_output=True,
                            text=True,
                            check=True,
                        ).stdout
                        self.assertEqual(command.startswith(f"{opt_out}=1 "), opted_out)
                        self.assertEqual(command.count(opt_out), int(opted_out))
                        self.assertIn(f"--target-image {target} ", command)


    def test_every_route_uses_the_signature_opt_out(self):
        # A command that installs $VM_TARGET_IMAGE and leaves the opt-out away
        # fails on every third-party target. --plan checks no signature.
        commands = [
            line
            for line in HARNESS.splitlines()
            if "--target-image '$VM_TARGET_IMAGE' --target-backend" in line
            and "--plan" not in line
        ]
        self.assertEqual(len(commands), 6)
        for line in commands:
            self.assertRegex(line.strip(), r'^"\$\{?SIGNATURE_ENV\}?')

    def test_every_route_refuses_before_its_real_run(self):
        real_runs = [
            'step "=== ostree-rebase: running bootc-rebase',
            'step "=== composefs-to-ostree: running bootc-rebase',
            'step "=== image-swap: running bootc-rebase',
        ]
        for real_run in real_runs:
            before = HARNESS[: HARNESS.index(real_run)].rstrip().splitlines()[-1]
            with self.subTest(route=real_run):
                self.assertIn("assert_signer_refusals ", before)
        shared = HARNESS[HARNESS.index('step "=== Running migration inside VM ==="') :]
        shared = shared[: shared.index('root@localhost "$MIGRATE_CMD"')]
        self.assertIn("bootc-rebase --source-backend package", shared.split("assert_signer_refusals ")[1])
        self.assertIn("bootc-migrate --force", shared.split("assert_signer_refusals ")[2])


class MislabeledPaths(unittest.TestCase):
    """The real SELinux section of e2e-health.sh, with the SELinux tools stubbed."""

    HEALTH = (ROOT / "tests/e2e-health.sh").read_text()
    HASHES = "/etc/foomatic/hashes.d/hashes.new"

    def run_selinux_section(self, paths, base=(), allowed="", hashes_exists=None):
        # hashes_exists: None keeps the real path in the script. True or False
        # moves it into the fixture, and the output names the real path again.
        section = self.HEALTH[
            self.HEALTH.index("# ---- 6. SELinux") : self.HEALTH.index("# ---- 7. /var")
        ]
        with tempfile.TemporaryDirectory() as directory:
            fixture = Path(directory)
            hashes = self.HASHES
            if hashes_exists is not None:
                hashes = str(fixture / "hashes.new")
                section = section.replace(self.HASHES, hashes)
                if hashes_exists:
                    Path(hashes).touch()
            section = section.replace(
                "/var/lib/e2e-health/label-baseline", str(fixture / "label-baseline")
            )
            (fixture / "label-baseline").write_text("".join(f"{path}\n" for path in sorted(base)))
            (fixture / "relabel").write_text(
                "".join(
                    f"Would relabel {path.replace(self.HASHES, hashes)} from a to b\n"
                    for path in paths
                )
            )
            stubs = f"""set -u
export LC_ALL=C
fail=0
bad() {{ echo "FAIL: $*"; fail=1; }}
ok() {{ echo "OK: $*"; }}
getenforce() {{ echo Enforcing; }}
journalctl() {{ :; }}
ausearch() {{ :; }}
matchpathcon() {{ :; }}
restorecon() {{ cat "{fixture}/relabel"; }}
E2E_ALLOWED_MISLABELED="{allowed}"
"""
            result = subprocess.run(
                ["bash", "-c", stubs + section + 'exit "$fail"\n'],
                capture_output=True,
                text=True,
                check=False,
            )
        self.assertEqual(result.stderr, "")
        return result.returncode, result.stdout.replace(hashes, self.HASHES).splitlines()

    def test_every_new_etc_path_is_counted_by_directory(self):
        # The foomatic path sorts after the 20 paths that the sample shows.
        paths = [f"/etc/alternatives/a{i:02}" for i in range(30)]
        paths += [self.HASHES, "/etc/top", "/etc/base/old", "/var/home/user/x"]
        rc, lines = self.run_selinux_section(paths, base=["/etc/base/old"])
        self.assertEqual(rc, 1)
        self.assertEqual(sum("Would relabel" in line for line in lines), 20)
        self.assertIn(
            "  mislabeled /etc directories: /etc=1 /etc/alternatives=30 /etc/foomatic/hashes.d=1",
            lines,
        )

    def test_no_directory_line_without_a_new_etc_path(self):
        for label, paths, expected_rc in [
            ("none", [], 0),
            ("only home", ["/var/home/user/x"], 1),
        ]:
            with self.subTest(label):
                rc, lines = self.run_selinux_section(paths)
                self.assertEqual(rc, expected_rc)
                self.assertFalse([line for line in lines if "directories:" in line])

    def test_the_label_line_says_what_the_policy_says(self):
        for label, kwargs, expected, expected_rc in [
            ("mislabeled", {"paths": [self.HASHES], "hashes_exists": True}, "mislabeled", 1),
            # Decided before the base and the allow list are taken out.
            (
                "on the base",
                {"paths": [self.HASHES], "base": [self.HASHES]},
                "mislabeled",
                0,
            ),
            ("allowed", {"paths": [self.HASHES], "allowed": self.HASHES}, "mislabeled", 0),
            ("correct", {"paths": [], "hashes_exists": True}, "as the policy says", 0),
            # A longer path with the same start is another file.
            (
                "other file",
                {"paths": [self.HASHES + ".bak"], "hashes_exists": True},
                "as the policy says",
                1,
            ),
            ("absent", {"paths": [], "hashes_exists": False}, "no such file", 0),
        ]:
            with self.subTest(label):
                rc, lines = self.run_selinux_section(**kwargs)
                self.assertEqual(rc, expected_rc, lines)
                self.assertEqual(
                    [line for line in lines if line.startswith("  label of ")],
                    [f"  label of {self.HASHES}: {expected}"],
                )

    def test_a_new_etc_path_shows_its_label_and_write_time(self):
        # #912: the log named the wrong label but not what wrote the file.
        rc, lines = self.run_selinux_section(["/etc/passwd", "/var/home/user/x"])
        self.assertEqual(rc, 1, lines)
        written = [line for line in lines if line.startswith("    written: ")]
        self.assertEqual(len(written), 1, lines)
        self.assertIn("/etc/passwd", written[0])

    def test_albacore_xfce_to_gnome_allows_no_path_in_etc(self):
        # #531 allowed the hashes file. The relabel fix is on albacore:gnome
        # (tunaOS#6361), so only /var/home is allowed now.
        allowed = scenario_value(
            '"tunaOS albacore xfce -> gnome (OstreeDeploy, --de-migrate)"',
            "allowed_mislabeled",
        )
        for path, expected_rc in [
            (self.HASHES, 1),
            ("/var/home/user/x", 0),
            ("/etc/foomatic/hashes.d/other", 1),
            (self.HASHES + ".bak", 1),
            ("/etc/passwd", 1),
        ]:
            with self.subTest(path):
                rc, lines = self.run_selinux_section([path], allowed=allowed)
                self.assertEqual(rc, expected_rc, lines)

    def test_fedora_to_bluefin_allows_only_homebrew(self):
        # #972: Bluefin's brew-setup.service unpacks Homebrew after the move.
        allowed = scenario_value(
            "Fedora Workstation -> Bluefin (package install)", "allowed_mislabeled"
        )
        for path, expected_rc in [
            ("/var/home/linuxbrew", 0),
            ("/var/home/linuxbrew/.linuxbrew/bin/brew", 0),
            ("/var/home/linuxbrew-other", 1),
            ("/var/home/user/x", 1),
            ("/etc/passwd", 1),
        ]:
            with self.subTest(path):
                rc, lines = self.run_selinux_section([path], allowed=allowed)
                self.assertEqual(rc, expected_rc, lines)


class LsmDiagnostic(unittest.TestCase):
    """The libstoragemgmt block at the end of e2e-health.sh only informs (#531)."""

    HEALTH = (ROOT / "tests/e2e-health.sh").read_text()

    def run_block(self, fail, unit=True, files=None, journal="", run_dirs=False):
        """Run the real end of the script, its exit included, on a fixture root."""
        block = self.HEALTH[self.HEALTH.index("# ---- 9. ") :]
        stubs = f"""set -u
fail={fail}
systemctl() {{
    case "$1" in
        cat) return {0 if unit else 1} ;;
        is-enabled) echo enabled ;;
        show) printf 'Result=exit-code\\nActiveState=failed\\n' ;;
    esac
}}
journalctl() {{ cat "$STUB/journal"; }}
"""
        with tempfile.TemporaryDirectory() as directory:
            for path in (
                "/etc/passwd",
                "/usr/lib/passwd",
                "/etc/group",
                "/usr/lib/group",
                "/etc/tmpfiles.d",
                "/run/tmpfiles.d",
                "/usr/lib/tmpfiles.d",
                " /run/lsm",
            ):
                self.assertIn(path, block)
                lead = path[: len(path) - len(path.lstrip())]
                block = block.replace(path, f"{lead}{directory}{path.lstrip()}")
            for path, text in (files or {}).items():
                target = Path(directory + path)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(text)
            if run_dirs:
                Path(directory, "run/lsm/ipc").mkdir(parents=True)
                Path(directory, "run/lsm/ipc").chmod(0o750)
            Path(directory, "journal").write_text(journal)
            result = subprocess.run(
                ["bash", "-c", stubs + block + ":"],
                env={**os.environ, "STUB": directory},
                capture_output=True,
                text=True,
                check=False,
            )
        self.assertEqual(result.stderr, "")
        return result.returncode, result.stdout.replace(directory, "").splitlines()

    def test_the_exit_status_stays_and_no_unit_prints_nothing(self):
        for fail in (0, 1):
            for unit in (True, False):
                with self.subTest(fail=fail, unit=unit):
                    # No account, directory, tmpfiles.d line or journal exists.
                    rc, lines = self.run_block(fail, unit=unit)
                    self.assertEqual(rc, fail)
                    self.assertEqual(bool(lines), unit)
                    self.assertTrue(all(line.startswith("lsm: ") for line in lines), lines)
                    if unit:
                        text = "\n".join(lines)
                        self.assertIn("/run/lsm/ipc: missing", text)
                        self.assertIn("/etc/passwd=absent", text)

    def test_it_prints_the_facts_and_only_the_id_fields(self):
        rc, lines = self.run_block(
            1,
            files={
                "/etc/passwd": "root:x:0:0:root:/root:/bin/sh\n",
                "/usr/lib/passwd": "libstoragemgmt:x:991:990:secret gecos:/:/sbin/nologin\n",
                "/etc/group": "libstoragemgmt:x:985:member\n",
                "/usr/lib/tmpfiles.d/libstoragemgmt.conf": (
                    "# comment about /run/lsm\n"
                    "d /run/lsm 0755 libstoragemgmt libstoragemgmt -\n"
                    "d /run/lsmother 0755 root root -\n"
                ),
                "/etc/tmpfiles.d/old.conf": "d /var/run/lsm/ipc 0755 root root -\n",
            },
            journal="Failed to resolve user 'libstoragemgmt'\nunrelated\n",
            run_dirs=True,
        )
        self.assertEqual(rc, 1)
        text = "\n".join(lines)
        for expected in (
            "enabled",
            "ActiveState=failed",
            "Result=exit-code",
            "/usr/lib/passwd=991:990",
            "/etc/passwd=absent",
            "/etc/group=985",
            "/usr/lib/group=absent",
            "/usr/lib/tmpfiles.d/libstoragemgmt.conf:d /run/lsm 0755",
            "/etc/tmpfiles.d/old.conf:d /var/run/lsm/ipc",
            "Failed to resolve user",
        ):
            self.assertIn(expected, text)
        (ipc,) = [line for line in lines if line.startswith("lsm: /run/lsm/ipc: ")]
        self.assertTrue(ipc.endswith(" 750"), ipc)
        for unexpected in ("secret", "member", "comment", "lsmother", "unrelated"):
            self.assertNotIn(unexpected, text)

    def test_it_is_limited_in_lines_and_width(self):
        rc, lines = self.run_block(
            0,
            files={"/etc/tmpfiles.d/a.conf": ("d /run/lsm/" + "x" * 400 + "\n") * 30},
            journal=("lsm " + "y" * 400 + "\n") * 30,
        )
        self.assertEqual(rc, 0)
        self.assertLessEqual(len(lines), 12)
        self.assertLessEqual(max(map(len, lines)), 200)
        self.assertEqual(sum("yyy" in line for line in lines), 3)


class FailedUnitAllowances(unittest.TestCase):
    """The health check reports a known failure without counting it."""

    HEALTH = (ROOT / "tests/e2e-health.sh").read_text()

    def test_the_failed_units_block_has_no_geoclue_exception(self):
        # A geoclue timeout must fail the cell, or green cells cannot show
        # that the GLib deadlock behind it is gone (GNOME/glib#4078).
        block = self.HEALTH[
            self.HEALTH.index("for unit in $failed_units; do") : self.HEALTH.index("permitted=0")
        ]
        self.assertNotIn("geoclue", block)
        self.assertNotIn('DEFAULT_ALLOWED_FAILED_UNITS="geoclue', self.HEALTH)

    def run_failed_units_check(
        self, os_release_text, unit_results, unit_journals=None, allowed_units=""
    ):
        """Run the real failed-units check block from e2e-health.sh with stubs."""
        start = self.HEALTH.index('allowed="$DEFAULT_ALLOWED_FAILED_UNITS')
        end = self.HEALTH.index('[ "$unexpected" = 0 ] && ok "no unexpected failed units"')
        end = self.HEALTH.index("\n", end) + 1
        loop = self.HEALTH[start:end]
        with tempfile.TemporaryDirectory() as directory:
            os_release = Path(directory) / "os-release"
            if os_release_text is not None:
                os_release.write_text(os_release_text)
            script = loop.replace("/etc/os-release", str(os_release))
            journal_dir = Path(directory) / "journals"
            journal_dir.mkdir()
            for unit, text in (unit_journals or {}).items():
                (journal_dir / unit).write_text(text)
            list_lines = "\n".join(
                f"{unit} loaded failed failed" for unit in unit_results
            )
            result_cases = "\n".join(
                f'            {unit}) echo "{res}" ;;'
                for unit, res in unit_results.items()
            )
            preamble = f"""set -u
fail=0
bad() {{ echo "FAIL: $*"; fail=1; }}
ok() {{ echo "OK: $*"; }}
describe_failed_unit() {{ :; }}
DEFAULT_ALLOWED_FAILED_UNITS=""
E2E_ALLOWED_FAILED_UNITS="{allowed_units}"
systemctl() {{
    case "$1" in
        list-units)
            cat <<'UNITS'
{list_lines}
UNITS
            ;;
        show)
            case "$5" in
{result_cases}
            esac
            ;;
        status) : ;;
    esac
}}
journalctl() {{
    unit=
    while [ $# -gt 0 ]; do
        if [ "$1" = -u ]; then shift; unit=$1; fi
        shift
    done
    [ -n "$unit" ] && cat "{journal_dir}/$unit" 2>/dev/null
    return 0
}}
"""
            proc = subprocess.run(
                ["bash", "-c", preamble + script + 'exit "$fail"\n'],
                capture_output=True,
                text=True,
                check=False,
            )
            return proc.returncode, proc.stdout

    def test_albacore_xfce_to_gnome_allows_image_failures_but_not_libstoragemgmt(self):
        # #531: mcelog fails because of the runner's CPU, and the branding
        # contract fails on the unmigrated image too. libstoragemgmt did not
        # fail there, so it must still fail the cell.
        allowed = scenario_value(
            '"tunaOS albacore xfce -> gnome (OstreeDeploy, --de-migrate)"',
            "allowed_failed_units",
        )
        for unit, expected_rc in [
            ("mcelog.service", 0),
            ("tunaos-branding-contract.service", 0),
            ("libstoragemgmt.service", 1),
        ]:
            with self.subTest(unit):
                rc, out = self.run_failed_units_check(
                    "ID=albacore\n", {unit: "exit-code"}, allowed_units=allowed
                )
                self.assertEqual(rc, expected_rc, out)

    def test_failed_units_behavior_across_images_units_and_results(self):
        metacopy_busy = (
            'Dec 13 04:10:10 bluefin podman[698]: level=warning msg="Failed to '
            "unmount check directory /var/lib/containers/storage/overlay/"
            'metacopy-check1119490977/merged: device or resource busy"\n'
            "Dec 13 04:10:21 bluefin podman[698]: Error: unlinkat "
            "/var/lib/containers/storage/overlay/"
            "metacopy-check1119490977/merged: device or resource busy\n"
        )
        cases = [
            # label, os-release, {unit: Result}, {unit: journal}, expected_rc,
            # expect_warning, expected_fail_units
            (
                "dakota geoclue timeout fails",
                'ID="bluefin-dakota"\n',
                {"geoclue.service": "timeout"},
                {},
                1,
                False,
                ["geoclue.service"],
            ),
            (
                "dakota geoclue core-dump still fails",
                'ID="bluefin-dakota"\n',
                {"geoclue.service": "core-dump"},
                {},
                1,
                False,
                ["geoclue.service"],
            ),
            (
                "dakota geoclue exit-code still fails",
                'ID="bluefin-dakota"\n',
                {"geoclue.service": "exit-code"},
                {},
                1,
                False,
                ["geoclue.service"],
            ),
            (
                "non-dakota bluefin geoclue timeout still fails",
                'ID=bluefin\n',
                {"geoclue.service": "timeout"},
                {},
                1,
                False,
                ["geoclue.service"],
            ),
            (
                "fedora geoclue timeout still fails",
                'ID=fedora\n',
                {"geoclue.service": "timeout"},
                {},
                1,
                False,
                ["geoclue.service"],
            ),
            (
                "missing os-release geoclue timeout still fails",
                None,
                {"geoclue.service": "timeout"},
                {},
                1,
                False,
                ["geoclue.service"],
            ),
            (
                "dakota other unit timeout still fails",
                'ID="bluefin-dakota"\n',
                {"power-profiles-daemon.service": "timeout"},
                {},
                1,
                False,
                ["power-profiles-daemon.service"],
            ),
            (
                "dakota geoclue timeout alongside another failed unit fails for both",
                'ID="bluefin-dakota"\n',
                {"geoclue.service": "timeout", "gdm.service": "exit-code"},
                {},
                1,
                False,
                ["geoclue.service", "gdm.service"],
            ),
            (
                "podman busy metacopy probe is warned and not counted",
                'ID="bluefin-dakota"\n',
                {"podman-clean-transient.service": "exit-code"},
                {"podman-clean-transient.service": metacopy_busy},
                0,
                True,
                [],
            ),
            (
                "podman busy metacopy probe is warned on any image",
                'ID=bluefin\n',
                {"podman-clean-transient.service": "exit-code"},
                {"podman-clean-transient.service": metacopy_busy},
                0,
                True,
                [],
            ),
            (
                "another podman-clean-transient failure still fails",
                'ID="bluefin-dakota"\n',
                {"podman-clean-transient.service": "exit-code"},
                {"podman-clean-transient.service": "Error: reading storage failed\n"},
                1,
                False,
                ["podman-clean-transient.service"],
            ),
            (
                "the probe warning without the fatal unlinkat still fails",
                'ID="bluefin-dakota"\n',
                {"podman-clean-transient.service": "exit-code"},
                {"podman-clean-transient.service": metacopy_busy.splitlines()[0]},
                1,
                False,
                ["podman-clean-transient.service"],
            ),
            (
                "a busy unlinkat outside the probe directory still fails",
                'ID="bluefin-dakota"\n',
                {"podman-clean-transient.service": "exit-code"},
                {
                    "podman-clean-transient.service": metacopy_busy.replace(
                        "metacopy-check", "layer"
                    )
                },
                1,
                False,
                ["podman-clean-transient.service"],
            ),
            (
                "a probe unlinkat with another error still fails",
                'ID="bluefin-dakota"\n',
                {"podman-clean-transient.service": "exit-code"},
                {
                    "podman-clean-transient.service": metacopy_busy.replace(
                        "device or resource busy", "permission denied"
                    )
                },
                1,
                False,
                ["podman-clean-transient.service"],
            ),
            (
                "the probe text with a timeout result still fails",
                'ID="bluefin-dakota"\n',
                {"podman-clean-transient.service": "timeout"},
                {"podman-clean-transient.service": metacopy_busy},
                1,
                False,
                ["podman-clean-transient.service"],
            ),
            (
                "another unit with the probe text still fails",
                'ID="bluefin-dakota"\n',
                {"systemd-journald.service": "exit-code"},
                {"systemd-journald.service": metacopy_busy},
                1,
                False,
                ["systemd-journald.service"],
            ),
        ]
        for (
            label,
            os_release,
            unit_results,
            unit_journals,
            expected_rc,
            expect_warning,
            fail_units,
        ) in cases:
            with self.subTest(label):
                rc, out = self.run_failed_units_check(
                    os_release, unit_results, unit_journals
                )
                self.assertEqual(rc, expected_rc, out)
                self.assertEqual("WARNING:" in out, expect_warning, out)
                for unit in fail_units:
                    self.assertIn(f"FAIL: unit failed: {unit}", out)
                if not fail_units:
                    self.assertNotIn("FAIL:", out)


class FailureTriageAnnotations(unittest.TestCase):
    """The triage step shows the failing assertions on the check run."""

    PREFIX = "::error title=E2E assertion::"
    WORKFLOWS = ("bootc-migrate-e2e-tests.yml", "bootc-migrate-e2e-single.yml")

    def run_triage(self, workflow_name, log):
        workflow = (ROOT.parent / ".github/workflows" / workflow_name).read_text()
        step = workflow.split("- name: Failure triage into job summary\n", 1)[1]
        step = step.split("\n      - name:", 1)[0]
        script = textwrap.dedent(step.split("run: |\n", 1)[1])
        script = script.replace("${{ matrix.scenario.name }}", "cell")
        # Any other expression would put workflow data inside the script.
        self.assertNotIn("${{", script)
        with tempfile.TemporaryDirectory() as directory:
            if log is not None:
                Path(directory, "e2e-run.log").write_bytes(log)
            summary = Path(directory, "summary.md")
            # The shell GitHub uses for a step that names none.
            proc = subprocess.run(
                ["bash", "-e", "-c", script],
                cwd=directory,
                env={**os.environ, "GITHUB_STEP_SUMMARY": str(summary)},
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            return proc.stdout.splitlines(), summary.read_text()

    def test_assertions_become_bounded_escaped_annotations(self):
        cases = [
            (
                "colour, carriage returns and percent signs",
                b"\x1b[31mFAIL: disk 100% full%0A::x\x1b[0m\r\nok\n",
                ["FAIL: disk 100%25 full%250A::x"],
            ),
            (
                "every kind of failure line",
                b"FAIL: a\nERROR: b\nMigration Failed: c\nthread panicked at d\n",
                ["FAIL: a", "ERROR: b", "Migration Failed: c", "thread panicked at d"],
            ),
            (
                "the last eight distinct lines, in log order",
                b"".join(b"FAIL: %d\n" % n for n in range(10)) + b"FAIL: 3\n" * 9,
                [f"FAIL: {n}" for n in (2, 4, 5, 6, 7, 8, 9, 3)],
            ),
            (
                "no assertion: the last phase banner",
                b"=== Phase 1 ===\n\x1b[1m[e2e 10:00:01]\x1b[0m === Phase 2 ===\nhung\n",
                ["[e2e 10:00:01] === Phase 2 ==="],
            ),
            ("neither", b"hung\n", []),
            ("no log", None, []),
        ]
        for workflow in self.WORKFLOWS:
            for label, log, expected in cases:
                with self.subTest(label, workflow=workflow):
                    out, summary = self.run_triage(workflow, log)
                    self.assertEqual(out, [self.PREFIX + line for line in expected])
                    self.assertIn("cell", summary)
                    self.assertNotIn(self.PREFIX, summary)

    def test_long_lines_are_cut(self):
        for workflow, limit in zip(self.WORKFLOWS, (300, 1500), strict=True):
            with self.subTest(workflow=workflow):
                out, _ = self.run_triage(workflow, b"FAIL: " + b"x" * 5000 + b"\n")
                self.assertEqual(out, [self.PREFIX + "FAIL: " + "x" * (limit - 6)])

    def test_single_cell_shows_why_the_initrd_rebuild_failed(self):
        causes = [
            "dracut[E]: FAILED: dracut-install",
            "dracut[F]: Creation of /esp/initrd failed",
            "cp: error writing '/var/tmp/x': No space left on device",
            "[phase5] initrd rebuild failed; free space now: /var/tmp 1 MiB",
        ]
        noise = ["dracut[I]: *** Creating image file ***", "[phase5] Rebuilding initrd"]
        log = "\n".join(noise + causes + noise) + "\n"
        out, summary = self.run_triage(self.WORKFLOWS[1], log.encode())
        self.assertEqual(out, [self.PREFIX + line for line in causes])
        assertions = summary.split("### Assertions and errors", 1)[1]
        assertions = assertions.split("### Log tail", 1)[0]
        for line in causes:
            self.assertIn(line, assertions)
        for line in noise:
            self.assertNotIn(line, assertions)


class SlowAppInstall(unittest.TestCase):
    """A first-boot app install that is still running is not a broken boot."""

    HEALTH = (ROOT / "tests/e2e-health.sh").read_text()
    INSTALL = "flatpak-preinstall.service"
    QUEUED = "11 multi-user.target start waiting\n12 graphical.target start waiting\n"

    def section(self, number):
        start = self.HEALTH.index(f"# ---- {number}. ")
        return self.HEALTH[start : self.HEALTH.index("\n# ---- ", start) + 1]

    def run_boot_checks(self, waits, jobs="", failed=(), inactive=()):
        """Run the real boot, failed-unit and graphical checks with stubs.

        waits: the answer of each `is-system-running --wait`; "" is a wait
        that ran out. Returns the exit status, the output and the number of
        waits.
        """
        stubs = """set -u
fail=0
bad() { echo "FAIL: $*"; fail=1; }
ok() { echo "OK: $*"; }
timeout() { shift; "$@"; }
sleep() { command sleep 0.05; }
DEFAULT_ALLOWED_FAILED_UNITS=""
systemctl() {
    case "$*" in
        "is-system-running --wait")
            echo x >> "$STUB/waits"
            n=$(wc -l < "$STUB/waits")
            state=$(sed -n "${n}p" "$STUB/states")
            [ -n "$state" ] || return 124
            echo "$state" ;;
        is-system-running) echo starting ;;
        list-jobs*) cat "$STUB/jobs" ;;
        list-units*failed*) cat "$STUB/failed" ;;
        get-default) echo graphical.target ;;
        "show -p Id --value display-manager.service") echo gdm.service ;;
        is-active*) ! grep -qxF "${*: -1}" "$STUB/inactive" ;;
    esac
}
journalctl() { :; }
"""
        with tempfile.TemporaryDirectory() as directory:
            for name, lines in (
                ("states", waits),
                ("failed", [f"{unit} loaded failed failed" for unit in failed]),
                ("inactive", inactive),
            ):
                Path(directory, name).write_text("".join(f"{line}\n" for line in lines))
            Path(directory, "jobs").write_text(jobs)
            script = Path(directory, "run.sh")
            script.write_text(
                stubs + self.section(1) + self.section(2) + self.section(4) + 'exit "$fail"\n'
            )
            proc = subprocess.run(
                ["bash", str(script)],
                env={**os.environ, "STUB": directory, "TMPDIR": directory},
                capture_output=True,
                text=True,
                check=False,
                timeout=60,
            )
            count = len(Path(directory, "waits").read_text().splitlines())
        return proc.returncode, proc.stdout + proc.stderr, count

    def test_a_slow_install_passes_and_the_wait_is_bounded(self):
        installing = f"10 {self.INSTALL} start running\n" + self.QUEUED
        for label, waits, inactive, warns in [
            ("it ends in the second wait", ["", "running"], [], False),
            ("it never ends", [""] * 9, ["graphical.target"], True),
        ]:
            with self.subTest(label):
                rc, out, count = self.run_boot_checks(waits, installing, inactive=inactive)
                self.assertEqual(rc, 0, out)
                self.assertNotIn("FAIL:", out)
                self.assertEqual("WARNING:" in out, warns, out)
                self.assertEqual(count, 2, out)

    def test_a_real_failure_is_still_reported(self):
        installing = f"10 {self.INSTALL} start running\n" + self.QUEUED
        slow = ["graphical.target"]
        for label, kwargs, expected in [
            (
                "the install fails",
                {"waits": ["", "degraded"], "jobs": installing, "failed": [self.INSTALL]},
                self.INSTALL,
            ),
            (
                "another unit fails during the install",
                {"waits": ["", ""], "jobs": installing, "failed": ["a.service"], "inactive": slow},
                "a.service",
            ),
            (
                "another unit is stuck too",
                {"waits": ["", ""], "jobs": installing + "13 a.service start running\n"},
                "is-system-running",
            ),
            (
                "only another unit is stuck",
                {"waits": ["", ""], "jobs": "13 a.service start running\n"},
                "is-system-running",
            ),
            (
                "the display manager is down during the install",
                {
                    "waits": ["", ""],
                    "jobs": installing,
                    "inactive": [*slow, "display-manager.service"],
                },
                "gdm.service",
            ),
            (
                "graphical.target does not wait for the install",
                {
                    "waits": ["", ""],
                    "jobs": f"10 {self.INSTALL} start running\n",
                    "inactive": slow,
                },
                "graphical.target",
            ),
        ]:
            with self.subTest(label):
                rc, out, _ = self.run_boot_checks(**kwargs)
                self.assertEqual(rc, 1, out)
                fails = [line for line in out.splitlines() if line.startswith("FAIL:")]
                self.assertTrue(any(expected in line for line in fails), out)

    def run_commit_dry_run(self, rc, stdout="", stderr="", stdout_after=""):
        # The real dry-run block, with ssh replaced by a stub that writes the
        # guest's two streams and exits with the given code. The streams are
        # not ordered, so stdout_after is what arrives behind stderr.
        start = HARNESS.index("    COMMIT_DRY_RC=0\n")
        end = HARNESS.index("    grep -q 'Dry run complete", start)
        stub = textwrap.dedent("""\
            set -euo pipefail
            SSH_OPTS=
            ssh() {
                printf '%s' "$OUT"
                printf '%s' "$ERR" >&2
                printf '%s' "$OUT_AFTER"
                return "$RC"
            }
            """)
        guest = {"OUT": stdout, "ERR": stderr, "OUT_AFTER": stdout_after, "RC": str(rc)}
        with tempfile.TemporaryDirectory() as directory:
            script = HARNESS[start:end].replace("/tmp/", f"{directory}/")
            result = subprocess.run(
                ["bash", "-c", stub + script],
                env={**os.environ, **guest},
                capture_output=True,
                text=True,
            )
        # The job's annotations carry only the lines that hold "FAIL:".
        fails = [line for line in result.stdout.splitlines() if line.startswith("FAIL:")]
        return result, fails

    def test_a_refused_commit_dry_run_names_its_reason_in_the_fail_lines(self):
        report = textwrap.dedent("""\
            === Preconditions ===
              [ok  ] booted from OSTree: sample-ok-detail
              [FAIL] sample check: sample-detail
            === /var verification (old stateroot vs live) ===
              2 path(s) missing from the live /var:
                lib/sample/first
                lib/sample/second
              1 path(s) different size (informational):
                lib/sample/resized
            """)
        error = "Error: commit refused, failed check(s): sample check.\n"
        # The error can arrive after the report or in the middle of it.
        for split in (len(report), report.index("    lib/sample/second")):
            with self.subTest(split=split):
                result, fails = self.run_commit_dry_run(
                    1,
                    stdout=report[:split],
                    stderr="Warning: sample notice\n" + error,
                    stdout_after=report[split:],
                )
                self.assertEqual(result.returncode, 1)
                self.assertEqual(
                    fails,
                    [
                        "FAIL: bootc-rebase commit (dry run) exited 1: " + error.strip(),
                        "FAIL: commit dry run check: sample check: sample-detail",
                        "FAIL: commit dry run, missing from /var:"
                        " lib/sample/first lib/sample/second",
                    ],
                )
                # The job log keeps both streams whole.
                for line in (report + error).splitlines():
                    self.assertIn(f"[commit-dry] {line}\n", result.stdout)

    def test_a_commit_dry_run_that_never_reported_an_error_shows_its_last_line(self):
        for streams in (
            {"stderr": "sample: command not found\n\n", "stdout_after": "sample-report\n"},
            {"stdout": "sample: command not found\n\n"},
        ):
            with self.subTest(streams=list(streams)):
                result, fails = self.run_commit_dry_run(127, **streams)
                self.assertEqual(result.returncode, 1)
                self.assertEqual(
                    fails,
                    ["FAIL: bootc-rebase commit (dry run) exited 127: sample: command not found"],
                )


class SideBySidePrototype(unittest.TestCase):
    """tests/side-by-side-proto.sh (#889): the parts that need no disk or VM."""

    SCRIPT = ROOT / "tests/side-by-side-proto.sh"

    def bash(self, body, **env):
        return subprocess.run(
            ["bash", "-c", f'source "{self.SCRIPT}"\n{body}'],
            env={**os.environ, **env},
            capture_output=True,
            text=True,
            check=False,
        )

    def test_the_shrink_plan_keeps_the_filesystem_inside_the_mapping_inside_the_partition(self):
        # 10 GiB minimum: 11 GiB with the 10% margin, plus the 2 GiB headroom.
        result = self.bash("sbs_shrink_plan $((10 * 1024 * 1024 * 1024))")
        self.assertEqual(result.stdout.split(), ["13312", str(13312 * 2048), str((13312 + 16) * 2048)], result.stderr)
        result = self.bash("sbs_shrink_plan 1", SBS_HEADROOM_MIB="0")
        self.assertEqual(result.stdout.split()[0], "1")

    def test_the_shrink_plan_refuses_a_size_it_cannot_read(self):
        for value in ("", "0", "abc", "-5"):
            with self.subTest(value):
                result = self.bash(f"sbs_shrink_plan '{value}'")
                self.assertEqual(result.returncode, 1)
                self.assertEqual(result.stdout, "")

    def test_the_move_needs_room_for_the_new_esp_and_root(self):
        need = (512 + 8192) * 2048
        for current, new, expected in (
            (100 * 2048 * 1024, 20 * 2048 * 1024, 0),
            (new_ := 20 * 2048 * 1024, new_, 1),
            (30 * 2048 * 1024, 30 * 2048 * 1024 - need + 1, 1),
            (30 * 2048 * 1024, 30 * 2048 * 1024 - need, 0),
        ):
            with self.subTest(current=current, new=new):
                self.assertEqual(self.bash(f"sbs_check_room {current} {new}").returncode, expected)

    def test_the_old_system_is_shrunk_inside_out_and_checked_after_each_step(self):
        # A stop between two steps must leave the old system whole: the
        # filesystem shrinks before the mapping, the mapping before the
        # partition, and nothing is added before the partition is smaller.
        steps = self.bash('echo "${SBS_STEPS[*]}"').stdout.split()
        self.assertEqual(
            steps,
            ["shrink-fs", "shrink-mapping", "shrink-partition", "add-partitions", "install-beside"],
        )
        body = (
            'LOOP=/dev/loop9 MAPPER_OLD=old MAPPER_NEW=new PASSPHRASE=p TARGET_IMAGE=t TARGET_INSTALL_IMAGE=t\n'
            "SBS_FS_MIB=100 SBS_MAPPING_SECTORS=204800 SBS_PARTITION_SECTORS=237568\n"
            'for n in "${SBS_STEPS[@]}"; do "sbs_${n//-/_}"; done'
        )
        result = self.bash(body, SBS_DRY_RUN="1")
        self.assertEqual(result.returncode, 0, result.stderr)
        commands = [line[2:] for line in result.stdout.splitlines() if line.startswith("+ ")]
        order = [
            "resize2fs /dev/mapper/old 100M",
            "cryptsetup resize --key-file - --size 204800 old",
            "sfdisk --no-reread -N 3 /dev/loop9",
            "sfdisk --no-reread --append /dev/loop9",
            "mkfs.btrfs -f /dev/mapper/new",
        ]
        positions = [next(i for i, c in enumerate(commands) if c.startswith(want)) for want in order]
        self.assertEqual(positions, sorted(positions), commands)
        # Nothing formats or re-encrypts the old root (partition 3 and its mapping).
        for command in commands:
            if command.startswith(("mkfs", "cryptsetup luksFormat")):
                self.assertNotRegex(command, r"/dev/mapper/old|loop9p3\b")

    def test_the_prototype_is_dispatched_through_the_single_cell_workflow_only(self):
        self.assertIn(
            'if [ "$E2E_MODE" = "side-by-side-prototype" ]; then\n    exec "$(dirname "${BASH_SOURCE[0]}")/side-by-side-proto.sh"',
            HARNESS,
        )
        workflows = ROOT.parent / ".github/workflows"
        single = (workflows / "bootc-migrate-e2e-single.yml").read_text()
        self.assertIn("image-swap, side-by-side-prototype]", single)
        self.assertNotIn("side-by-side-prototype", (workflows / "bootc-migrate-e2e-tests.yml").read_text())

    def test_sbs_build_old_installs_efi_only_bootloader_on_3_partition_gpt(self):
        text = self.SCRIPT.read_text()
        start = text.index("sbs_build_old() {")
        fn = text[start : text.index("\n}\n", start) + 3]
        with tempfile.TemporaryDirectory() as directory:
            mnt = f"{directory}/mnt"
            fn = fn.replace("/var/tmp/sbs-old-root", mnt)
            log = Path(directory) / "calls.log"
            body = f"""
cd "{directory}"
DISK_SIZE=40G PASSPHRASE=p MAPPER_OLD=old BASE_INSTALL_IMAGE=base-img:latest
losetup() {{ echo /dev/loop9; }}
sfdisk() {{ printf 'sfdisk %s\\n' "$*" >> "{log}"; cat >> "{log}"; }}
partx() {{ :; }}
udevadm() {{ :; }}
cryptsetup() {{ if [ "$1" = luksUUID ]; then echo 1111-2222; fi; }}
mkfs.ext4() {{ :; }}
mkfs.vfat() {{ :; }}
umount() {{ :; }}
mount() {{ printf 'mount %s\\n' "$*" >> "{log}"; }}
podman() {{ printf 'podman %s\\n' "$*" >> "{log}"; }}
{fn}
sbs_build_old
"""
            result = self.bash(body)
            self.assertEqual(result.returncode, 0, result.stderr)
            calls = log.read_text().splitlines()

        # Keep the 3-partition UEFI GPT layout (no BIOS boot partition).
        self.assertIn('size=512MiB, type=C12A7328-F81F-11D2-BA4B-00A0C93EC93B, name="EFI-SYSTEM"', calls)
        self.assertIn('size=1GiB, type=linux, name="boot"', calls)
        self.assertIn('type=linux, name="root"', calls)
        self.assertFalse(any("21686148" in line for line in calls), calls)

        podman_calls = [(i, c) for i, c in enumerate(calls) if c.startswith("podman ")]
        self.assertEqual(len(podman_calls), 2, calls)
        install_idx, install_cmd = podman_calls[0]
        bootupctl_idx, bootupctl_cmd = podman_calls[1]
        self.assertIn("bootc install to-filesystem", install_cmd)
        self.assertIn("--bootloader=none", install_cmd)

        remounts = calls[install_idx + 1 : bootupctl_idx]
        self.assertIn(f"mount -o remount,rw {mnt}/boot", remounts)
        self.assertIn(f"mount -o remount,rw {mnt}/boot/efi", remounts)
        self.assertIn(f"mount -o remount,rw {mnt}", remounts)

        self.assertIn(
            f"--mount type=bind,src={mnt},dst=/target,bind-propagation=rslave "
            "base-img:latest bootupctl backend install --write-uuid --component EFI --device /dev/loop9 /target",
            bootupctl_cmd,
        )

    def test_sbs_shrink_fs_tolerates_e2fsck_repaired_exit_code_1_and_aborts_on_error(self):
        with tempfile.TemporaryDirectory() as directory:
            log = Path(directory) / "calls.log"
            for e2fsck_rc, expect_rc, expect_resize in ((1, 0, True), (4, 1, False)):
                with self.subTest(e2fsck_rc=e2fsck_rc):
                    log.write_text("")
                    body = f"""
MAPPER_OLD=old SBS_FS_MIB=100
sbs_open_old() {{ :; }}
sbs_close_old() {{ :; }}
e2fsck() {{ printf 'e2fsck %s\\n' "$*" >> "{log}"; return {e2fsck_rc}; }}
resize2fs() {{ printf 'resize2fs %s\\n' "$*" >> "{log}"; }}
sbs_shrink_fs
"""
                    result = self.bash(body)
                    if expect_rc == 0:
                        self.assertEqual(result.returncode, 0, result.stderr)
                    else:
                        self.assertNotEqual(result.returncode, 0)
                    calls = log.read_text().splitlines()
                    self.assertEqual(any(c.startswith("resize2fs ") for c in calls), expect_resize, calls)

    def test_sbs_install_beside_passes_serial_console_and_plymouth_kargs(self):
        with tempfile.TemporaryDirectory() as directory:
            log = Path(directory) / "calls.log"
            body = f"""
LOOP=/dev/loop9 MAPPER_NEW=new PASSPHRASE=p TARGET_IMAGE=t TARGET_INSTALL_IMAGE=target-img:latest
cryptsetup() {{ if [ "$1" = luksUUID ]; then echo 1111-2222; fi; }}
mkfs.vfat() {{ :; }}
mkfs.btrfs() {{ :; }}
mkdir() {{ :; }}
mount() {{ :; }}
umount() {{ :; }}
podman() {{ printf 'podman %s\\n' "$*" >> "{log}"; }}
partx() {{ printf 'partx %s\\n' "$*" >> "{log}"; }}
udevadm() {{ printf 'udevadm %s\\n' "$*" >> "{log}"; }}
sbs_install_beside
"""
            result = self.bash(body)
            self.assertEqual(result.returncode, 0, result.stderr)
            calls = log.read_text()
            for expected in (
                "--karg rd.luks.name=1111-2222=root",
                "--karg rd.plymouth=0",
                "--karg plymouth.enable=0",
                "--karg console=ttyS0,115200n8",
                "--karg console=tty0",
            ):
                self.assertIn(expected, calls)
            # bootc installs to the first ESP of the disk, so the old one is
            # hidden from the kernel for the install and brought back after.
            lines = calls.splitlines()
            install = next(i for i, c in enumerate(lines) if c.startswith("podman "))
            self.assertEqual(lines[install - 1], "partx -d --nr 1 /dev/loop9", lines)
            self.assertEqual(lines[install + 1 : install + 3], ["partx -a --nr 1 /dev/loop9", "udevadm settle"], lines)

    def test_the_new_system_is_booted_with_the_old_esp_hidden_from_the_firmware(self):
        # A changed partition type does not stop OVMF from loading the fallback
        # loader of an ESP; the NoBlockIOProtocol GPT attribute does.
        text = self.SCRIPT.read_text()
        main = text[text.index("sbs_main() {") :]
        hide = main.index('sfdisk --part-attrs disk.raw "$OLD_ESP" NoBlockIOProtocol\n')
        boot = main.index('sbs_boot "new" ')
        restore = main.index('sfdisk --part-attrs disk.raw "$OLD_ESP" ""\n')
        self.assertLess(hide, boot)
        self.assertLess(boot, restore)
        self.assertNotIn("--part-type", main)

    def test_sbs_build_old_patches_bls_options_with_luks_and_serial_console(self):
        text = self.SCRIPT.read_text()
        start = text.index("sbs_build_old() {")
        fn = text[start : text.index("\n}\n", start) + 3]
        with tempfile.TemporaryDirectory() as directory:
            mnt = Path(directory) / "mnt"
            entries = mnt / "boot/loader/entries"
            entries.mkdir(parents=True)
            bls = entries / "ostree-1.conf"
            bls.write_text("title Test\noptions root=UUID=aaaa rw\n")
            fn = fn.replace("/var/tmp/sbs-old-root", str(mnt))
            body = f"""
cd "{directory}"
DISK_SIZE=40G PASSPHRASE=p MAPPER_OLD=old BASE_INSTALL_IMAGE=base-img:latest
losetup() {{ echo /dev/loop9; }}
sfdisk() {{ cat >/dev/null; }}
partx() {{ :; }}
udevadm() {{ :; }}
cryptsetup() {{ if [ "$1" = luksUUID ]; then echo 1111-2222; fi; }}
mkfs.ext4() {{ :; }}
mkfs.vfat() {{ :; }}
umount() {{ :; }}
mount() {{ :; }}
podman() {{ :; }}
{fn}
sbs_build_old
"""
            result = self.bash(body)
            self.assertEqual(result.returncode, 0, result.stderr)
            options_line = [line for line in bls.read_text().splitlines() if line.startswith("options ")][0]
            for expected in (
                "rd.luks.name=1111-2222=root",
                "rd.plymouth=0",
                "plymouth.enable=0",
                "console=ttyS0,115200n8",
                "console=tty0",
            ):
                self.assertIn(expected, options_line)

    def test_sbs_ssh_image_disables_firewalls_and_links_sshd_keygen_wants(self):
        with tempfile.TemporaryDirectory() as directory:
            cf = Path(directory) / "Containerfile"
            body = f"""
podman() {{ cat > "{cf}"; }}
sbs_ssh_image base:latest out:latest
"""
            result = self.bash(body)
            self.assertEqual(result.returncode, 0, result.stderr)
            containerfile = cf.read_text()
            self.assertIn("systemctl disable firewalld ufw SuSEfirewall2 2>/dev/null || true", containerfile)
            self.assertIn("/etc/systemd/system/sshd-keygen.target.wants", containerfile)
            self.assertIn("sshd-keygen@", containerfile)
            for key in ("rsa", "ecdsa", "ed25519"):
                self.assertIn(key, containerfile)

    def test_sbs_ssh_image_makes_host_keys_and_forwards_the_journal_to_serial(self):
        with tempfile.TemporaryDirectory() as directory:
            cf = Path(directory) / "Containerfile"
            result = self.bash(f'podman() {{ cat > "{cf}"; }}\nsbs_ssh_image base:latest out:latest')
            self.assertEqual(result.returncode, 0, result.stderr)
            containerfile = cf.read_text()
        self.assertIn("ssh-keygen -A", containerfile)
        self.assertIn("/etc/systemd/journald.conf.d/90-e2e-console.conf", containerfile)
        for setting in ("[Journal]", "ForwardToConsole=yes", "TTYPath=/dev/ttyS0", "MaxLevelConsole=info"):
            self.assertIn(f"'{setting}'", containerfile)

    def test_a_failed_boot_check_prints_the_ssh_answer_and_the_end_of_the_serial_log(self):
        with tempfile.TemporaryDirectory() as directory:
            Path(directory, "vars.fd").write_text("")
            body = f"""
cd "{directory}"
OVMF_CODE=code.fd OVMF_VARS_TEMPLATE=vars.fd SSH_PORT=2222 PASSPHRASE=p
seq() {{ echo 1; }}
sleep() {{ command sleep 0.05; }}
ssh() {{ echo "ssh: banner exchange timed out" >&2; return 255; }}
qemu-system-x86_64() {{ printf '\\033[0;32mserial line %s\\033[0m\\n' {{1..300}}; }}
sbs_boot new bluefin-dakota btrfs
"""
            result = self.bash(body)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        output = result.stdout.splitlines()
        self.assertIn("SSH answer: <none>", output)
        self.assertIn("ssh: banner exchange timed out", output)
        # The last 200 lines only, without the colour codes.
        self.assertIn("serial line 300", output)
        self.assertIn("serial line 101", output)
        self.assertNotIn("serial line 100", output)

    def test_the_install_lists_the_new_esp_before_unmounting_it(self):
        body = (
            "LOOP=/dev/loop9 MAPPER_NEW=new PASSPHRASE=p TARGET_IMAGE=t TARGET_INSTALL_IMAGE=t\n"
            "sbs_install_beside"
        )
        result = self.bash(body, SBS_DRY_RUN="1")
        self.assertEqual(result.returncode, 0, result.stderr)
        commands = [line[2:] for line in result.stdout.splitlines() if line.startswith("+ ")]
        listing = commands.index("find /var/tmp/sbs-new-root/boot -maxdepth 3 -printf %P\\n")
        install = next(i for i, c in enumerate(commands) if c.startswith("podman run"))
        unmount = next(i for i, c in enumerate(commands) if c.startswith("umount "))
        self.assertLess(install, listing)
        self.assertLess(listing, unmount)

    def test_sbs_shrink_mapping_feeds_passphrase_on_stdin_with_key_file_dash(self):
        with tempfile.TemporaryDirectory() as directory:
            args_log = Path(directory) / "args.log"
            stdin_log = Path(directory) / "stdin.log"
            body = f"""
MAPPER_OLD=old SBS_MAPPING_SECTORS=204800 PASSPHRASE=secret-pass
sbs_open_old() {{ :; }}
sbs_close_old() {{ :; }}
cryptsetup() {{
    printf '%s\\n' "$*" > "{args_log}"
    cat > "{stdin_log}"
}}
sbs_shrink_mapping </dev/null
"""
            result = self.bash(body)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(args_log.read_text().strip(), "resize --key-file - --size 204800 old")
            self.assertEqual(stdin_log.read_text(), "secret-pass")


if __name__ == "__main__":
    unittest.main()
