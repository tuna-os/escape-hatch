#!/usr/bin/env python3
"""Never miss the MokManager countdown; if it is missed, say so at once.

Run 38755153727 (bazzite:stable, GUI) deployed, queued the MOK enrollment and
rebooted into Phase 2. The harness sighted MokManager after its 10 s countdown
had already run out; MokManager booted GRUB, GRUB refused the Bazzite kernel
("bad shim signature", wrapped across two serial lines) and then sat at its
menu. The driver logged "catching the next cycle" and waited out its whole
budget for a cycle that never came. Run 38776066218 reset from GRUB instead:
MokManager never came back, because it deletes the request when the countdown
runs out. Both runs first looked at the serial ~24 s after the reboot, spent in
the QGA departure wait. The fixture is the first run's serial from the
MokManager marker to the end of the capture.
"""
import os
import re
import subprocess
import unittest
from pathlib import Path

E2E = Path(__file__).resolve().parents[1] / "e2e"
RUNNER = (E2E / "run-e2e.sh").read_text()
MODULE = E2E / "lib" / "mok.sh"
FIXTURE = Path(__file__).resolve().parent / "fixtures" / "mok-missed-countdown-38755153727.serial"


def refused(span):
    with open(os.devnull, "w") as null:
        return subprocess.run(
            ["bash", "-c", f"source '{MODULE}'; mok_missed_boot_refused \"$SPAN\""],
            env=dict(os.environ, SPAN=span), stdout=null, stderr=null).returncode == 0


class MissedCountdownPredicateTests(unittest.TestCase):
    def test_the_real_missed_countdown_is_recognised(self):
        span = FIXTURE.read_bytes().decode("utf-8", "replace")
        self.assertIn("Booting in 1 second", span)
        self.assertTrue(refused(span))

    def test_no_refusal_no_reset(self):
        self.assertFalse(refused("Press any key to perform MOK management Booting in 3 seconds"))
        self.assertFalse(refused(""))

    def test_a_kernel_started_after_the_refusal_blocks_the_reset(self):
        span = FIXTURE.read_bytes().decode("utf-8", "replace")
        self.assertFalse(refused(span + "\n[    0.000000] Linux version 6.16.4-bazzite\n"))

    def test_windows_started_after_the_refusal_blocks_the_reset(self):
        span = FIXTURE.read_bytes().decode("utf-8", "replace")
        self.assertFalse(refused(span + '\nBdsDxe: starting Boot0003 "Windows Boot Manager" from HD(1,GPT)\n'))


def windows_seen(span):
    return subprocess.run(
        ["bash", "-c", f"set -o pipefail; source '{MODULE}'; mok_windows_return_seen \"$SPAN\""],
        env=dict(os.environ, SPAN=span), capture_output=True).returncode == 0


class WindowsReturnPredicateTests(unittest.TestCase):
    LOAD = 'BdsDxe: loading Boot0003 "Windows Boot Manager" from HD(1,GPT)\n'
    START = 'BdsDxe: starting Boot0003 "Windows Boot Manager" from HD(1,GPT)\n'

    def test_either_bdsdxe_line_counts(self):
        self.assertTrue(windows_seen(self.LOAD))
        self.assertTrue(windows_seen(self.START))

    def test_a_starting_line_cut_in_half_still_leaves_the_loading_line(self):
        self.assertTrue(windows_seen("menu" + self.LOAD + self.START[:12]))

    def test_a_large_span_with_an_early_match_is_not_a_false_negative(self):
        self.assertTrue(windows_seen(self.LOAD + "x" * 100000))

    def test_the_wootc_entry_is_not_windows(self):
        self.assertFalse(windows_seen('BdsDxe: starting Boot0004 "wootc" from HD(1,GPT)\n'))
        self.assertFalse(windows_seen(""))


class RunnerWiringTests(unittest.TestCase):
    def loop(self):
        start = RUNNER.index('step "Waiting for Phase 2 Linux system to boot..."')
        return RUNNER[start:RUNNER.index('[ "$BOOT_SUCCESS" = true ] ||', start)]

    def test_a_missed_sighting_is_remembered(self):
        miss = RUNNER.index("MokManager sighted but its menu was not confirmed")
        self.assertIn("MOK_MISS_BYTE=$CURRENT_BYTE", RUNNER[miss:miss + 300])

    def test_a_confirmed_miss_fails_fast_as_infrastructure(self):
        loop = self.loop()
        gate = loop.index('mok_missed_boot_refused "$(tail -c +"$((MOK_MISS_BYTE + 1))"')
        # Evaluated every pass, before the fresh-output branch: a machine
        # parked at the GRUB menu prints nothing more.
        self.assertLess(gate, loop.index('if [ "$CURRENT_BYTE" -gt "$LAST_BYTE" ]; then'))
        block = loop[loop.rindex("if ", 0, gate):loop.index("fi\n", gate)]
        self.assertIn("infra_fail", block)
        self.assertIn("PHASE2_DIAGNOSED=true", block)
        self.assertIn("break", block)
        # The request is gone after a miss: resetting cannot bring it back.
        self.assertNotIn("system_reset", loop)

    def test_pending_enrollment_is_known_before_the_reboot(self):
        reboot = RUNNER.index("""shutdown.exe /r /t 1 /f >NUL 2>&1"' >/dev/null 2>&1 || true\n# MokManager shows""")
        self.assertLess(RUNNER.index("if grep -aq 'MOK enrollment queued' \"$PTY\""), reboot)

    def test_a_pending_enrollment_skips_the_qga_departure_wait(self):
        after = RUNNER[RUNNER.index("# MokManager shows a 10-second countdown"):]
        branch = after[:after.index("\nfi\n") + 4]
        self.assertIn('if [ "$MOK_PENDING" = true ]; then', branch)
        then, other = branch.split("else", 1)
        self.assertNotIn("qga_wait_down", then)
        self.assertIn('qga_wait_down "Phase 2 Linux boot" 300', other)

    def test_the_loop_polls_every_second_until_mokmanager_is_driven(self):
        self.assertIn('if [ "$MOK_PENDING" = true ] && [ "$MOK_SIGHTINGS" -eq 0 ]; then sleep 1; else sleep 5; fi',
                      self.loop())

    def test_every_windows_return_rearm_follows_a_wanted_event(self):
        loop = self.loop()
        rearms = [m.start() for m in re.finditer(r"\n\s+mok_continue_phase2\n", loop)]
        # Serial marker in the consumed span, in later output, and Windows
        # positively answering QGA.
        self.assertEqual(len(rearms), 3)
        for at in rearms:
            self.assertIn('[ "$MOK_REARM_WANTED" = true ]', loop[loop.rindex("if ", 0, at):at])
        self.assertNotIn("MOK_REARMED", RUNNER)
        # Only a driven sequence, or the countdown --mok-miss-first lets run
        # out (#286), hands the firmware back and wants a re-arm.
        self.assertEqual(RUNNER.count("MOK_REARM_WANTED=true"), 2)

    def test_the_windows_return_is_read_from_the_whole_sequence_span(self):
        loop = self.loop()
        self.assertIn('mok_windows_return_seen "$(tail -c +"$((MOK_SEQ_BYTE0 + 1))"', loop)
        self.assertNotIn("grep -aq 'starting Boot.* \"Windows Boot Manager\"'", loop)

    def test_the_qga_fallback_needs_a_positive_windows_identity(self):
        loop = self.loop()
        at = loop.index("Windows answers QGA after the MokManager sequence")
        self.assertIn("qga_windows_probe", loop[loop.rindex("if ", 0, at):at])

    def test_the_windows_return_continues_through_the_product_not_bcdedit(self):
        # #270: after MokManager a real user is in Windows with nothing armed.
        # The harness does what that user does (the app's Continue, or the
        # documented recover --continue); it never re-arms with bcdedit.
        body = RUNNER[RUNNER.index("mok_continue_phase2() {"):]
        body = body[:body.index("\n}\n")]
        self.assertNotIn("bcdedit", body)
        self.assertNotIn("shutdown.exe", body)
        self.assertIn("native_continue_capture", body)
        self.assertIn("recover --continue", body)

    def test_a_driven_sequence_still_wants_its_rearm(self):
        loop = self.loop()
        driven = loop.index("if mok_sequence; then")
        self.assertIn("MOK_REARM_WANTED=true", loop[driven:loop.index("else", driven)])


def miss_sightings(times, flag="true"):
    """Runs mok_miss_sighting at each time; returns its answers and passes."""
    script = f"""
info() {{ :; }}
product_pass() {{ echo "PASS $1"; }}
source '{MODULE}'
MOK_MISS_FIRST={flag}
for t in {' '.join(str(t) for t in times)}; do
    if mok_miss_sighting "$t" 100; then echo skip; else echo drive; fi
done
"""
    out = subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=True).stdout
    return out.split()


class DeliberateMissTests(unittest.TestCase):
    """#286: --mok-miss-first lets the first countdown run out on purpose."""

    def test_without_the_option_every_sighting_is_driven(self):
        self.assertEqual(miss_sightings([0, 5], flag="false"), ["drive", "drive"])

    def test_the_first_countdown_and_its_redraws_are_left_alone(self):
        self.assertEqual(miss_sightings([0, 4, 9]), ["skip", "skip", "skip"])

    def test_the_screen_shown_again_after_continue_is_driven_and_counted(self):
        self.assertEqual(miss_sightings([0, 300, 600]),
                         ["skip", "PASS", "mok-miss-reshown", "drive", "drive"])

    def test_the_miss_is_skipped_before_the_driver_and_wants_the_app(self):
        loop = RunnerWiringTests().loop()
        miss = loop.index('if mok_miss_sighting "$(date +%s)" "$CURRENT_BYTE"; then')
        self.assertLess(miss, loop.index("if mok_sequence; then"))
        block = loop[miss:loop.index("fi\n", miss)]
        self.assertIn("MOK_REARM_WANTED=true", block)
        self.assertIn("continue", block)
        # Neither the accidental-miss gate nor a reset handles it.
        self.assertNotIn("MOK_MISS_BYTE", block)

    def test_the_continue_step_checks_the_miss_and_the_run_ends_with_a_verdict(self):
        body = RUNNER[RUNNER.index("mok_continue_phase2() {"):]
        body = body[:body.index("\n}\n")]
        self.assertIn('mok_miss_after_verdict "$_phase2_root" "$MOK_CONTINUES"', body)
        after = RUNNER[RUNNER.index('[ "$BOOT_SUCCESS" = true ] ||') - 200:RUNNER.index('[ "$BOOT_SUCCESS" = true ] ||')]
        self.assertIn("mok_miss_summary", after)

    def test_the_option_refuses_an_image_without_the_key(self):
        at = RUNNER.index('if [ "$MOK_MISS_FIRST" = true ] && [ -z "$E2E_MOK_ENROLL" ]; then')
        self.assertIn("exit 2", RUNNER[at:at + 300])


LEDGER = E2E / "phase-ledger.sh"
SCREEN = Path(__file__).resolve().parent / "fixtures" / "mok-manager-screen-50117952707.serial"


def observe_in_chunks(data, chunk):
    """Feeds data to wootc_phase_observe_output as the wait loop does."""
    script = f"""
export LC_ALL=C  # as wootc_phase_read_serial_chunk runs it: lengths are bytes
source '{LEDGER}'
WOOTC_DEPLOYER_PHASE_MARKERS='phase: [a-z-]+'
WOOTC_FIRSTBOOT_PHASE_MARKERS='firstboot: [a-z-]+'
wootc_phase_record() {{ :; }}
data=$(cat "$1"; printf x); data=${{data%x}}
for ((i = 0; i < ${{#data}}; i += $2)); do
    wootc_phase_observe_output "${{data:i:$2}}" || exit 1
done
"""
    with open(os.devnull, "w") as null:
        return subprocess.run(["bash", "-c", script, "_", str(data), str(chunk)],
                              stdout=null, stderr=null).returncode == 0


class MissedScreenSerialTests(unittest.TestCase):
    """Run 50117952707: the deliberate miss broke the serial reader."""

    def test_the_mokmanager_screen_overflows_the_phase_observer(self):
        # The root cause, on the real bytes: MokManager paints its screen as
        # one line of cursor moves longer than the observer's carry.
        raw = SCREEN.read_bytes()
        self.assertIn(b"Press any key to perform MOK management", raw)
        self.assertGreater(max(len(line) for line in raw.split(b"\n")), 4096)
        # Whether it fails depends on where a poll ends inside that line:
        # 1400-byte polls end one at byte 4200, past the 4096 limit, as a
        # poll in that run did. Consuming the span avoids the timing.
        self.assertFalse(observe_in_chunks(SCREEN, 1400))

    def test_ordinary_serial_still_observes(self):
        plain = Path(os.environ.get("TMPDIR", "/tmp")) / "plain-serial.txt"
        plain.write_text("line\n" * 2000)
        self.assertTrue(observe_in_chunks(plain, 2000))

    def consuming(self, missed, rearm, reshown):
        script = f"""
info() {{ :; }}
source '{MODULE}'
MOK_DELIBERATE_MISS={missed} MOK_REARM_WANTED={rearm} MOK_MISS_RESHOWN={reshown}
mok_miss_consuming
"""
        return subprocess.run(["bash", "-c", script], capture_output=True).returncode == 0

    def test_only_the_missed_screens_are_consumed(self):
        self.assertTrue(self.consuming("true", "true", "false"))
        # Windows answered (mok_continue_phase2 clears the re-arm), no miss,
        # or the screen already came back: read the serial again.
        self.assertFalse(self.consuming("true", "false", "false"))
        self.assertFalse(self.consuming("false", "true", "false"))
        self.assertFalse(self.consuming("true", "true", "true"))

    def test_the_loop_consumes_before_it_reads_and_after_the_windows_check(self):
        loop = RunnerWiringTests().loop()
        consume = loop.index('if [ "$CURRENT_BYTE" -gt "$LAST_BYTE" ] && mok_miss_consuming; then')
        self.assertLess(loop.index("Windows answers QGA after the MokManager sequence"), consume)
        self.assertLess(consume, loop.index('wootc_phase_read_serial_chunk "$PTY" "$LAST_BYTE" "$CURRENT_BYTE"'))
        block = loop[consume:loop.index("fi\n", consume)]
        self.assertIn("wootc_phase_boundary", block)
        self.assertIn("LAST_BYTE=$CURRENT_BYTE", block)
        miss = loop.index('if mok_miss_sighting "$(date +%s)" "$CURRENT_BYTE"; then')
        self.assertIn("wootc_phase_boundary", loop[miss:loop.index("continue", miss)])


PROMPT = "Press any key to perform MOK management"
# Run 50137263226's mok-observation.json as the harness read it: written by the
# startup task of the boot BEFORE the missed screen (sighted 20:35:15Z).
STALE_OBSERVATION = (
    '{"schemaVersion": 1, "observed": "2026-12-17T20:34:58Z", "kernelRefused": false,'
    ' "requestPending": true, "action": "none"}'
)
MISS_SIGHTED = "2026-12-17T20:35:15Z"


def marker_in_span(path, start, end):
    script = f"""
set -Eeuo pipefail  # as run-e2e.sh runs
source '{MODULE}'
mok_marker_in_span "$1" "$2" "$3" '{PROMPT}'
"""
    return subprocess.run(["bash", "-c", script, "_", str(path), str(start), str(end)],
                          capture_output=True).returncode == 0


def fresh(json_text, field, missed, sighted):
    script = f"""
source '{MODULE}'
MOK_DELIBERATE_MISS={missed}
MOK_SEQ_DONE_AT=$(date -u -d '{sighted}' +%s)
mok_miss_fresh "$1" "$2"
"""
    return subprocess.run(["bash", "-c", script, "_", json_text, field],
                          capture_output=True).returncode == 0


class SecondScreenTests(unittest.TestCase):
    """Run 50137263226: Continue brought the blue screen back; the harness missed it."""

    def test_the_prompt_is_found_in_the_raw_bytes(self):
        raw = SCREEN.read_bytes()
        at = raw.index(PROMPT.encode())
        self.assertTrue(marker_in_span(SCREEN, 0, len(raw)))
        # A poll edge inside the prompt: the later poll still sees it.
        self.assertTrue(marker_in_span(SCREEN, at + 10, len(raw)))
        self.assertFalse(marker_in_span(SCREEN, 0, at + 10))
        # A prompt that ended before the poll was already read: not twice.
        self.assertFalse(marker_in_span(SCREEN, at + len(PROMPT), len(raw)))

    def test_the_prompt_is_found_before_the_observer_reads_the_screen(self):
        loop = RunnerWiringTests().loop()
        scan = loop.index("mok_marker_in_span \"$PTY\" \"$LAST_BYTE\" \"$CURRENT_BYTE\"")
        read = loop.index('wootc_phase_read_serial_chunk "$PTY" "$LAST_BYTE" "$CURRENT_BYTE"')
        self.assertLess(scan, read)
        self.assertIn('if [ "$MOK_MARKER_SEEN" = false ]; then', loop[scan:read])
        self.assertIn('if [ "$MOK_MARKER_SEEN" = true ]; then', loop[read:])
        self.assertNotIn("grep -aq 'Press any key to perform MOK management'", RUNNER)

    def test_the_wait_resumes_from_before_continue_was_pressed(self):
        start = RUNNER.index("mok_continue_phase2() {")
        body = RUNNER[start:RUNNER.index("\n}\n", start)]
        self.assertLess(body.index("MOK_CONTINUE_BYTE=$(stat -c%s"), body.index("native_continue_capture"))
        self.assertLess(body.index("MOK_CONTINUE_BYTE=$(stat -c%s"), body.index("recover --continue"))
        calls = re.findall(r"mok_continue_phase2\n( *)(.*)\n", RUNNER)
        self.assertEqual(len(calls), 3)
        for _, line in calls:
            self.assertEqual(line, "LAST_BYTE=$MOK_CONTINUE_BYTE")


class FreshObservationTests(unittest.TestCase):
    """Run 50137263226 judged the miss on the startup file of the boot before it."""

    def test_the_file_from_before_the_screen_is_stale(self):
        self.assertFalse(fresh(STALE_OBSERVATION, "observed", "true", MISS_SIGHTED))
        later = STALE_OBSERVATION.replace("20:34:58Z", "20:36:31Z")
        self.assertTrue(fresh(later, "observed", "true", MISS_SIGHTED))

    def test_a_file_without_a_time_is_not_fresh(self):
        self.assertFalse(fresh('{"action": "recreate"}', "observed", "true", MISS_SIGHTED))
        self.assertFalse(fresh("", "observed", "true", MISS_SIGHTED))

    def test_without_the_option_nothing_changes(self):
        self.assertTrue(fresh(STALE_OBSERVATION, "observed", "false", MISS_SIGHTED))

    def test_the_verdict_and_the_observation_wait_for_fresh_files(self):
        start = RUNNER.index("mok_continue_phase2() {")
        body = RUNNER[start:RUNNER.index("\n}\n", start)]
        self.assertIn('mok_miss_fresh "$_verdict" timestamp && break', body)
        module = MODULE.read_text()
        after = module[module.index("mok_miss_after_verdict() {"):]
        self.assertIn('mok_miss_fresh "$obs" observed && break', after)

DEPLOY = (Path(__file__).resolve().parents[2] / "payload" / "deployer" / "deploy.sh").read_text()


class DeployerRecoveryTests(unittest.TestCase):
    """#286: the deployer keeps the request and GRUB falls back to Windows."""

    def classic_menu(self):
        start = DEPLOY.index("PHASE2_GRUB_CFG=$(cat <<GRUBEOF")
        return DEPLOY[start:DEPLOY.index("\nGRUBEOF\n", start)]

    def rendered_menu(self):
        """The classic Phase-2 grub.cfg as deploy.sh's heredoc writes it."""
        start = DEPLOY.index("PHASE2_GRUB_CFG=$(cat <<GRUBEOF")
        heredoc = DEPLOY[start:DEPLOY.index("\nGRUBEOF\n", start) + len("\nGRUBEOF\n")]
        script = ("DISTRO_NAME=Bazzite ROOT_OPTIONS=ostree=/x HOST_UUID=U PHASE2_CONSOLE_FULL= PHASE2_KARGS=\n"
                  + heredoc + ')\nprintf "%s\\n" "$PHASE2_GRUB_CFG"\n')
        return subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=True).stdout

    def test_a_refused_kernel_is_recorded_and_windows_starts(self):
        menu = self.rendered_menu()
        entry = menu[menu.index('menuentry "Bazzite"'):menu.index('menuentry "Windows"')]
        lines = [line.strip() for line in entry.splitlines()]
        linux = next(i for i, line in enumerate(lines) if line.startswith("linux "))
        # GRUB's $? of the linux command, read before anything else runs.
        self.assertEqual(lines[linux + 1], 'set wootc_linux_status="$?"')
        self.assertTrue(lines[linux + 2].startswith("initrd /EFI/wootc/phase2-initramfs.img"))
        refused = entry[entry.index('if [ "${wootc_linux_status}" != "0" ]; then'):entry.index("\n    fi\n")]
        self.assertIn("set wootc_kernel_refused=1", refused)
        self.assertIn("save_env -f /EFI/wootc/grubenv wootc_kernel_refused", refused)
        self.assertLess(refused.index("save_env"), refused.index("chainloader /EFI/Microsoft/Boot/bootmgfw.efi"))
        self.assertIn("${wootc_graduate_args}", lines[linux])

    def test_the_esp_controller_still_finds_the_kernel(self):
        # Proof run 50099162419: an "if linux ..." line hid the kernel path
        # from wootc-esp-control, and wootc-esp-sync failed in Phase 2. This is
        # the controller's own rule, applied to the rendered menu.
        control = (Path(__file__).resolve().parents[2] / "payload" / "migration" / "wootc-esp-control").read_text()
        rule = "if line.strip().startswith(('linux ','linuxefi '))"
        self.assertIn(rule, control)
        menu = self.rendered_menu()
        linux = [line.split()[1] for line in menu.splitlines() if line.strip().startswith(("linux ", "linuxefi "))]
        self.assertEqual(linux[0], "/EFI/wootc/phase2-vmlinuz")

    def test_the_engine_reads_the_name_grub_writes(self):
        go = (Path(__file__).resolve().parents[2] / "app" / "mok_request.go").read_text()
        self.assertIn('grubKernelRefusedVar = "wootc_kernel_refused"', go)

    def test_save_env_has_a_block_to_write_into(self):
        at = DEPLOY.index("/mnt/esp/EFI/wootc/grubenv ]]; then")
        block = DEPLOY[at:DEPLOY.index("fi\n", at)]
        self.assertIn("esp_claim_before_write /mnt/esp EFI/wootc/grubenv", block)
        header = len("# GRUB Environment Block\n")
        self.assertIn(f"head -c {1024 - header} /dev/zero", block)

    def test_the_request_is_kept_only_after_it_was_queued(self):
        fn = DEPLOY[DEPLOY.index("queue_mok_enrollment() {"):DEPLOY.index("\nqueue_mok_enrollment || true")]
        self.assertIn('[[ "$MOK_QUEUED" == 1 ]] && save_mok_request', fn)
        save = fn[fn.index("save_mok_request() {"):]
        for var in ("MokNew", "MokAuth"):
            self.assertIn(var, save)
        self.assertIn("605dab50-e046-4300-abb6-3dd810dd8b23", save)
        self.assertIn("/mnt/ntfs/wootc/install/mok-request", save)
        # A half copy is removed, never left for the engine to replay.
        self.assertIn('rm -rf "$dir"', save[save.index("for var in"):])


PROOF = E2E / "lib" / "native-proof.sh"
OBSERVER = (E2E / "native-proof-observer.ps1").read_text()


def opened_by_logon(seen, engine):
    with open(os.devnull, "w") as null:
        return subprocess.run(
            ["bash", "-c", f"source '{PROOF}'; native_continue_opened_by_logon \"$1\" \"$2\"", "_", seen, engine],
            stdout=null, stderr=null).returncode == 0


class AppOpensItselfTests(unittest.TestCase):
    """#276: after MokManager the logon task opens the app; the harness only watches."""

    SHELL = "C:\\Program Files\\wootc\\bundle\\Wootc.Shell.exe"

    def test_the_harness_starts_only_the_observer_for_continue(self):
        schedule = PROOF.read_text()
        schedule = schedule[schedule.index("native_proof_schedule() {"):]
        schedule = schedule[:schedule.index("\n}\n")]
        launch = schedule.index("$c.packagePath")
        guard = schedule.rindex("if (", 0, launch)
        self.assertIn('-eq "return"', schedule[guard:launch])
        self.assertNotIn("continue", schedule[guard:launch])

    def test_the_observer_records_the_app_before_it_touches_it(self):
        main = OBSERVER[OBSERVER.rindex("\ntry {"):]
        self.assertLess(main.index("Wait-OpenedApp"), main.index("Observe $journey"))
        wait = OBSERVER[OBSERVER.index("function Wait-OpenedApp"):OBSERVER.rindex("\ntry {")]
        self.assertNotIn("Start-Process", wait)
        self.assertNotIn("Invoke()", wait)
        self.assertIn("continue.go", wait)

    def test_the_app_counts_only_when_both_records_name_one_process(self):
        seen = '{"processId": 4242, "processPath": "%s"}' % self.SHELL.replace("\\", "\\\\")
        engine = '{"path": "%s", "processId": 4242}' % self.SHELL.lower().replace("\\", "\\\\")
        self.assertTrue(opened_by_logon(seen, engine))
        self.assertFalse(opened_by_logon(seen, engine.replace("4242", "4243")))
        self.assertFalse(opened_by_logon(seen, ""))
        self.assertFalse(opened_by_logon("", engine))
        self.assertFalse(opened_by_logon(seen.replace("Wootc.Shell", "Other"), engine))
        self.assertFalse(opened_by_logon('{"processId": 0, "processPath": ""}', '{"processId": 0, "path": ""}'))

    def test_the_gui_lane_passes_the_storage_root(self):
        body = RUNNER[RUNNER.index("mok_continue_phase2() {"):]
        body = body[:body.index("\n}\n")]
        self.assertIn('native_continue_capture "$MOK_CONTINUES" "$_phase2_root"', body)


def linux_offset(data, start=0):
    """mok_miss_linux_offset over a serial file holding <data>."""
    import tempfile
    with tempfile.NamedTemporaryFile(delete=False) as f:
        f.write(data)
    try:
        r = subprocess.run(
            ["bash", "-c", f"set -o pipefail; source '{MODULE}'; mok_miss_linux_offset \"$1\" \"$2\"", "_", f.name, str(start)],
            capture_output=True, text=True)
        return r.stdout.strip() if r.returncode == 0 else None
    finally:
        os.unlink(f.name)


class MissedCountdownOnLinuxTests(unittest.TestCase):
    """Bluefin and Aurora: a missed countdown starts Linux without the key."""
    KERNEL = b"[    0.000000] Linux version 7.3.4-300.fc45.x86_64 (mockbuild@koji)\n"

    def screen(self):
        return SCREEN.read_bytes()

    def test_the_kernel_start_after_the_real_screen_is_found_at_its_byte(self):
        head = self.screen() + b"\x00\x00GRUB 2.12\n"
        data = b"before the miss " + head + self.KERNEL
        at = linux_offset(data, len(b"before the miss "))
        self.assertEqual(int(at), len(head) + len(b"[    0.000000] "))

    def test_a_refused_kernel_before_it_is_the_bazzite_shape(self):
        span = FIXTURE.read_bytes()
        self.assertIsNone(linux_offset(span + self.KERNEL))

    def test_no_kernel_yet_is_no_verdict(self):
        self.assertIsNone(linux_offset(self.screen()))
        self.assertIsNone(linux_offset(b""))

    def test_a_kernel_before_the_miss_byte_does_not_count(self):
        data = self.KERNEL + self.screen()
        self.assertIsNone(linux_offset(data, len(self.KERNEL)))


class LinuxRearmWiringTests(unittest.TestCase):
    def test_the_wait_loop_reads_on_from_the_kernel_before_consuming(self):
        loop = RunnerWiringTests().loop()
        hook = loop.index('_mok_linux_at=$(mok_miss_linux_offset "$PTY" "$MOK_DELIBERATE_MISS_BYTE")')
        self.assertLess(hook, loop.index("if [ \"$CURRENT_BYTE\" -gt \"$LAST_BYTE\" ] && mok_miss_consuming; then"))
        block = loop[hook:loop.index("fi\n", hook)]
        self.assertIn("mok_miss_linux_started", block)
        self.assertIn('LAST_BYTE=$((MOK_DELIBERATE_MISS_BYTE + _mok_linux_at))', block)

    def test_the_linux_step_follows_the_settled_first_boot(self):
        settle = RUNNER.index('step "Waiting for Phase 2\'s first boot to settle')
        call = RUNNER.index('mok_linux_rearm_check "$PHASE2_GUID" phase2_monitor_reset')
        self.assertLess(settle, call)
        self.assertLess(call, RUNNER.index("# ── Step 8b (rung 3)"))
        self.assertIn("mok_linux_enrolled_check", RUNNER[call:call + 300])

    def test_the_summary_leaves_a_linux_miss_to_the_linux_step(self):
        body = MODULE.read_text()
        body = body[body.index("mok_miss_summary() {"):]
        body = body[:body.index("\n}\n")]
        self.assertLess(body.index('"$MOK_MISS_LINUX" = true'), body.index('"$MOK_MISS_RESHOWN" != true'))

    def test_the_linux_step_hands_step_9_the_start_of_the_enrolled_boot(self):
        # Proof run 50194598595: the step left LAST_BYTE at the end of the
        # capture, past the boot's markers, and Step 9 found no proof of life.
        body = MODULE.read_text()
        body = body[body.index("mok_linux_rearm_check() {"):]
        body = body[:body.index("\n}\n")]
        self.assertIn("LAST_BYTE=$boot_byte", body)
        self.assertNotIn('LAST_BYTE=$(stat', body)
        reboot = body.index("shutdown.exe /r /t 1 /f")
        self.assertLess(body.rindex("boot_byte=$(stat", 0, reboot), reboot)

    def test_step9_accepts_the_enrolled_boots_journal_as_proof_of_life(self):
        # Proof run 50210703671: after the restart from Linux the serial
        # capture held only GRUB, so Step 9 found no proof of life although
        # every check had passed over QGA in the booted system.
        body = MODULE.read_text()
        body = body[body.index("mok_linux_rearm_check() {"):]
        body = body[:body.index("\n}\n")]
        self.assertIn("MOK_ENROLLED_BOOT_PROOF=$(", body)
        self.assertIn("journalctl -b", body)
        gate = RUNNER[RUNNER.index("# ── HARD GATE: prove Phase 2 actually ran"):]
        gate = gate[:gate.index('product_fail "Phase 2 produced NO proof of life')]
        self.assertIn('"$PHASE2_PROOF_RE"', gate)
        self.assertIn("$MOK_ENROLLED_BOOT_PROOF", gate)
        # The journal lines still have to match the same positive markers.
        script = f"""
source '{MODULE}'
printf '%s\\n' 'Reached target graphical.target - Graphical Interface.' 'GRUB version 2.12' \\
    | grep -aiE "$PHASE2_PROOF_RE"
printf '%s\\n' 'GRUB version 2.12' | grep -aiE "$PHASE2_PROOF_RE" || echo none
"""
        out = subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=True).stdout.split("\n")
        self.assertEqual(out[0], "Reached target graphical.target - Graphical Interface.")
        self.assertEqual(out[1], "none")

    def test_started_stops_the_windows_rearm_and_the_driver(self):
        script = f"""
product_pass() {{ echo "PASS $1"; }}
source '{MODULE}'
MOK_PENDING=true; MOK_REARM_WANTED=true
mok_miss_linux_started
echo "$MOK_MISS_LINUX $MOK_REARM_WANTED $MOK_PENDING"
"""
        out = subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=True).stdout.split("\n")
        self.assertEqual(out[0], "PASS mok-miss-linux")
        self.assertEqual(out[1], "true false false")


if __name__ == "__main__":
    unittest.main()
