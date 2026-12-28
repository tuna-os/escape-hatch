"""start-strict-runs.py: which targets get a strict run, and which must not."""
import importlib.util
from datetime import datetime, timezone
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT.parent / ".github/workflows"
spec = importlib.util.spec_from_file_location("start_strict_runs", ROOT / "scripts/start-strict-runs.py")
strict = importlib.util.module_from_spec(spec)
spec.loader.exec_module(strict)

OLD, NEW, COMMIT = ("sha256:" + char * 64 for char in "abc")


def target(slug="a-gnome", day=10, **changes):
    return {"slug": slug, "runner": "github", "tested": OLD, "installers": {NEW, COMMIT}, "pinned": True,
            "fits": True, "created": datetime(2026, 12, day, tzinfo=timezone.utc)} | changes


def run(title="strict both a-gnome", status="completed", conclusion="success", day=11, branch="main"):
    return {"display_title": title, "status": status, "created_at": f"2026-12-{day:02}T00:00:00Z",
            "conclusion": conclusion if status == "completed" else None, "head_branch": branch}


def started(targets, runs=()):
    return [t["slug"] for t in strict.choose(targets, list(runs))[0]]


def test_a_new_installer_starts_a_run():
    assert started([target()]) == ["a-gnome"]


@pytest.mark.parametrize("tested", [NEW, COMMIT])
def test_a_receipt_for_the_overlays_installer_needs_no_run(tested):
    """GNOME receipts name the bundle digest, the others the Flatpak commit."""
    assert started([target(tested=tested)]) == []


@pytest.mark.parametrize("changes", [{"fits": False}, {"pinned": False}])
def test_an_overlay_that_cannot_be_tested_waits(changes):
    assert started([target(**changes)]) == []


@pytest.mark.parametrize("status", ["queued", "in_progress", "waiting"])
def test_no_second_run_beside_an_active_one(status):
    assert started([target()], [run(status=status)]) == []


def test_a_pass_on_this_overlay_is_not_repeated():
    assert started([target()], [run()]) == []


def test_a_run_from_before_the_overlay_does_not_count():
    assert started([target()], [run(day=9)]) == ["a-gnome"]


def test_a_pass_off_main_has_no_receipt_and_does_not_count():
    assert started([target()], [run(branch="topic")]) == ["a-gnome"]


def test_failures_stop_after_the_limit_and_say_so():
    failure = run(conclusion="failure")
    assert started([target()], [failure]) == ["a-gnome"]
    chosen, notes = strict.choose([target()], [failure] * strict.ATTEMPTS)
    assert chosen == []
    assert notes[0].startswith("::warning::a-gnome")


def test_a_cancelled_run_is_not_a_failure():
    assert started([target()], [run(conclusion="cancelled")] * 5) == ["a-gnome"]


def test_the_newest_overlays_go_first_and_the_cap_holds():
    targets = [target(f"t{day}", day) for day in range(1, 8)]
    assert started(targets) == ["t7", "t6", "t5"]
    assert started(targets, [run("strict both t7", "in_progress")]) == ["t6", "t5"]


def test_one_run_at_a_time_on_the_self_hosted_runner():
    gpu = {"runner": "karnataka-gpu"}
    targets = [target("k1", 9, **gpu), target("k2", 8, **gpu), target("g", 7)]
    assert started(targets) == ["k1", "g"]
    assert started(targets, [run("strict both k1", "queued")]) == ["g"]


def test_an_active_run_without_a_target_blocks_everything():
    assert started([target()], [run("CI", "in_progress")]) == []
    assert started([target()], [run("dispatch a-gnome", "in_progress")]) == ["a-gnome"]


def entry(variant="skipjack", flavor="gnome", inherited=None, receipt=OLD, available=True, platform="linux/amd64"):
    return {"target": {"variant": variant, "flavor": flavor, "platform": platform},
            "publication": {"ref": f"ghcr.io/tuna-os/{variant}:{flavor}"},
            "availability": {"available": available},
            "qualification": {"receiptDigest": receipt, "inheritedFrom": inherited, "status": "unqualified"}}


def considered(item, qualify=True):
    editions = [{"ref": "skipjack:gnome", "slug": "skipjack-gnome", "platform": "linux/amd64", "qualify": qualify}]
    receipts = [{"target": {"image": "ghcr.io/tuna-os/skipjack:gnome"}, "qualifiedAt": when,
                 "inputs": {"installer": installer}}
                for when, installer in (("2026-11-11T00:00:00Z", NEW), ("2026-11-05T00:00:00Z", OLD))]
    return strict.candidates({"targets": [item]}, editions, receipts)


def test_a_target_is_compared_with_its_newest_receipt_even_when_it_is_held():
    assert considered(entry()) == [{"slug": "skipjack-gnome", "image": "ghcr.io/tuna-os/skipjack:gnome",
                                    "tested": NEW, "runner": "github"}]


@pytest.mark.parametrize("item,qualify", [
    (entry(inherited="skipjack:gnome:linux/amd64"), True),
    (entry(receipt=None), True),
    (entry(available=False), True),
    (entry(platform="linux/arm64"), True),
    (entry(), False),
])
def test_other_targets_are_left_alone(item, qualify):
    assert considered(item, qualify) == []


def test_the_run_title_names_the_target():
    workflow = yaml.safe_load((WORKFLOWS / "iso-builder-ci.yml").read_text())
    assert "format('strict {0} {1}', inputs.strict_install_mode, inputs.only)" in workflow["run-name"]
    assert "format('dispatch {0}', inputs.only)" in workflow["run-name"]
    assert strict.TITLE == "strict {0} ".format("both")


def test_the_starter_listens_to_real_workflows():
    trigger = yaml.safe_load((WORKFLOWS / "iso-builder-strict-runs.yml").read_text())[True]["workflow_run"]
    names = {yaml.safe_load((WORKFLOWS / name).read_text())["name"]
             for name in ("iso-builder-catalog-refresh.yml", "iso-builder-ci.yml")}
    assert set(trigger["workflows"]) == names
