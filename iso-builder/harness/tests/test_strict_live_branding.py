"""The strict live boot's TUNAOS_BRANDING verdict is recorded, never gated."""

import json
import os
import re
import subprocess
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).parents[1] / "scripts"
SOURCE = (SCRIPTS / "iso-e2e.sh").read_text()


EARLIER_BOOT = (
    "TUNAOS_BRANDING_OK variant=bonito desktop=gnome checks=9 skipped=0\n"
    "You are in emergency mode.\n"
)


def function(name):
    start = SOURCE.index(name + "() {")
    following = re.compile(r"(?m)^[A-Za-z_][A-Za-z0-9_]*\(\) \{").search(SOURCE, start + len(name) + 4)
    return SOURCE[start:following.start()]


def run_live_leg(tmp_path, live_log, boot_rc=0):
    """Run the real live leg with a fake guest whose boot prints live_log."""
    body = "".join(function(name) for name in (
        "run_strict_gui_install", "strict_branding_mode", "strict_branding_live_report")) + """
strict_require_vm_stopped() { :; }
qemu-img() { :; }
df() { :; }
boot_live_iso() { [[ "$BOOT_RC" == 0 ]] || return "$BOOT_RC"; printf '%s' "$LIVE_LOG" >>"$SERIAL_LOG"; }
strict_offline_verify_netdev() { :; }
wait_for_ready() { :; }
strict_capture_live_inputs() { :; }
e2e_phase() { :; }
check_ssh() { return 1; }
poweroff_and_wait_vm() { :; }
strict_offline_evidence() { echo "$1" >>"$OUTPUT_DIR/evidence.log"; }
python3() { case "$1" in *branding_marker.py) command python3 "$@" ;; esac; }
INSTALL_DISK=original
run_strict_gui_install plain
"""
    serial = tmp_path / "serial.log"
    # Left over from an earlier installed boot: never the live verdict, and
    # possibly the only copy of that boot's serial, so it must survive.
    serial.write_text(EARLIER_BOOT)
    result = subprocess.run(
        ["bash", "-c", body], capture_output=True, text=True, check=False, timeout=20,
        env={**os.environ, "OUTPUT_DIR": str(tmp_path), "SERIAL_LOG": str(serial),
             "SCRIPT_DIR": str(SCRIPTS), "FLAVOR": "gnome", "E2E_INSTALL_USER": "e2e",
             "MONITOR_SOCK": str(tmp_path / "monitor.sock"), "LIVE_LOG": live_log,
             "BOOT_RC": str(boot_rc), "TUNAOS_STRICT_BRANDING": "block"},
    )
    verdict = json.loads((tmp_path / "strict-plain-live-branding.json").read_text())
    evidence = [line for line in (tmp_path / "evidence.log").read_text().splitlines()
                if line.startswith("live_plain_branding=")]
    kept = [path for path in tmp_path.rglob("*.log") if EARLIER_BOOT in path.read_text()]
    assert kept, "the earlier boot's serial was destroyed"
    return result, verdict, evidence


@pytest.mark.parametrize("live_log, outcome, failed", [
    ("TUNAOS_BRANDING_FAIL variant=bonito desktop=gnome failed=boot.bls\r\n", "fail", "boot.bls"),
    ("TUNAOS_BRANDING_OK variant=bonito desktop=gnome checks=9 skipped=1\r\n", "ok", "-"),
    ("login:\r\n", "absent", "-"),
])
def test_live_verdict_is_reported_and_never_changes_exit_status(tmp_path, live_log, outcome, failed):
    result, verdict, evidence = run_live_leg(tmp_path, live_log)

    assert result.returncode == 0, result.stderr
    assert verdict["result"] == outcome
    assert evidence == [f"live_plain_branding={outcome} failed={failed}"]
    assert ("WARNING" in result.stderr) == (outcome != "ok")


def test_failed_live_boot_keeps_its_status_and_reads_no_earlier_verdict(tmp_path):
    result, verdict, _ = run_live_leg(tmp_path, "", boot_rc=9)

    assert result.returncode == 9, result.stderr
    assert verdict == {"result": "absent"}
