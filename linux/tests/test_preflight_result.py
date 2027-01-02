"""The preflight result that the app writes before a move (docs/adr/0003),
checked against the shared schema. Ids, statuses and the verdict only."""

import json
import os
from pathlib import Path

import pytest

from tunaos_media_writer import migrate
from tunaos_media_writer.migrate import BackupState, HostReport, MigrateFlow, Offer, PlanResult, ScanResult

jsonschema = pytest.importorskip("jsonschema")

SCHEMA = json.loads((Path(__file__).parents[2] / "catalog" / "schema" / "preflight.v1.schema.json")
                    .read_text(encoding="utf-8"))
BLUEFIN = "ghcr.io/ublue-os/bluefin:stable"
OFFERS = [Offer("bluefin", "Bluefin", "", BLUEFIN), Offer("dakota", "Dakota", "", "ghcr.io/x/dakota:latest")]


def report(**fields):
    base = dict(host="ostree", distro="Bluefin", root_fs="btrfs", luks=False, lvm=False, esp="/boot/efi",
                decision="ready")
    return HostReport(**{**base, **fields})


def flow_at_confirm(host=None, state_path=None, scan=None):
    flow = MigrateFlow(state_path=state_path, boot_id="")
    flow.probed(BLUEFIN, OFFERS)
    flow.select(OFFERS[1])
    flow.preflight_started()
    flow.scanned(scan or ScanResult(True))
    flow.planned(PlanResult("Route: x (implemented)", True))
    flow.preflighted(host)
    flow.proceed()
    return flow


def statuses(result):
    return {check["id"]: check["status"] for check in result["checks"]}


def valid(result):
    jsonschema.Draft202012Validator(SCHEMA).validate(result)
    return result


def test_encrypted_host_warns_and_unread_checks_are_unknown():
    result = valid(flow_at_confirm(report(luks=True)).preflight_result())
    found = statuses(result)
    assert found["encryption"] == "warn"
    for unread in ("disk-space", "secure-boot", "architecture", "ram", "network", "esp-space"):
        assert found[unread] == "unknown"
    assert result["verdict"] == "blocked"


def test_a_refusal_blocks_with_a_safe_alternative():
    flow = MigrateFlow(boot_id="")
    flow.probed(BLUEFIN, OFFERS)
    flow.select(OFFERS[1])
    flow.preflight_started()
    flow.scanned(ScanResult(True))
    flow.planned(PlanResult("Route: x (implemented)", True))
    flow.preflighted(report(decision="refused", refusals=("no room",)))
    result = valid(flow.preflight_result())
    assert statuses(result)["esp-space"] == "unknown"
    assert statuses(result)["system-state"] == "block"
    assert result["verdict"] == "blocked"
    assert all("alternative" in check for check in result["checks"] if check["status"] == "block")


def test_missing_report_is_unknown_not_pass():
    result = valid(flow_at_confirm(None).preflight_result())
    found = statuses(result)
    assert {found[i] for i in ("esp-space", "encryption", "system-state")} == {"unknown"}
    assert result["verdict"] == "blocked"


@pytest.mark.parametrize("answer, state", [
    (None, "not-answered"),
    ((BackupState.CONFIRMED, "a drive", True), "confirmed"),
    ((BackupState.CONFIRMED, "a drive", False), "not-answered"),
    ((BackupState.WAIVED, "", False), "waived"),
])
def test_backup_answer_is_in_the_result(answer, state):
    flow = flow_at_confirm(report())
    if answer:
        flow.set_backup(*answer)
    result = valid(flow.preflight_result())
    assert result["backup"]["state"] == state
    assert result["verdict"] == "blocked"  # the checks the app cannot read stay unknown


def test_hardware_gap_is_unknown_until_acknowledged():
    for accepted in (False, True):
        result = valid(migrate.preflight_result(
            report(), ScanResult(True, hardware=("Wi-Fi card",)), "", accepted,
            {"state": "waived", "consequence": "x"}, {"willChange": ["a"], "kept": ["b"], "goBack": ["c"],
                                                      "powerLoss": "d"}))
        for check_id in ("wifi", "gpu"):
            check = next(check for check in result["checks"] if check["id"] == check_id)
            assert check["status"] == "unknown" and check["acknowledged"] is accepted


@pytest.mark.parametrize("scan, warning, status", [
    (None, "", "unknown"),
    (ScanResult(None, error="x"), "", "unknown"),
    (ScanResult(True), "", "pass"),
    (ScanResult(True), "old card", "warn"),
])
def test_gpu_passes_only_after_a_scan(scan, warning, status):
    result = valid(migrate.preflight_result(
        report(), scan, warning, False, {"state": "waived", "consequence": "x"},
        {"willChange": ["a"], "kept": ["b"], "goBack": ["c"], "powerLoss": "d"}))
    assert statuses(result)["gpu"] == status


def test_start_writes_the_result_and_a_failed_write_does_not_stop_the_move(tmp_path):
    state = tmp_path / "state" / "move-unfinished"
    flow = flow_at_confirm(report(luks=True), state_path=str(state))
    flow.set_backup(BackupState.WAIVED)
    assert flow.start(migrate.CONFIRM_WORD)
    written = valid(json.loads((state.parent / migrate.PREFLIGHT_FILE).read_text(encoding="utf-8")))
    assert written["backup"]["state"] == "waived"

    blocked = tmp_path / "file"
    blocked.write_text("", encoding="utf-8")
    flow = flow_at_confirm(report(), state_path=str(blocked / "move-unfinished"))
    flow.set_backup(BackupState.WAIVED)
    assert flow.start(migrate.CONFIRM_WORD)
    assert flow.step is migrate.MigrateStep.RUNNING
    assert not os.path.exists(blocked / migrate.PREFLIGHT_FILE)
