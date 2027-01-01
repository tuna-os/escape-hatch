import sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).parent))
import e2e_proof_gate as g

REPO = "tuna-os/escape-hatch"
URL = f"https://github.com/{REPO}/actions/runs/123"
NIGHTLY = ".github/workflows/windows-e2e-nightly.yml"


def run(path=NIGHTLY, event="schedule", status="completed", conclusion="success"):
    info = {"path": path, "event": event, "status": status, "conclusion": conclusion}
    return lambda repo, r: info


ok_run = run()
bad_run = run(conclusion="failure")


def test_plain_pr_passes():
    assert g.check([], "fix typo", ["README.md"], REPO)[0]


def test_policy_file_without_proof_fails():
    assert not g.check([], "", ["windows/app/install_policy.go"], REPO)[0]


def test_label_without_proof_fails():
    assert not g.check(["needs-e2e"], "", [], REPO)[0]
    assert not g.check(["e2e-proof-required"], "", [], REPO)[0]


def test_not_proven_body_fails():
    assert not g.check([], "Status: not proven yet", [], REPO)[0]


def test_quoted_mention_passes():
    assert g.check([], 'The gate matches "not proven" in a body.', [], REPO)[0]


def test_backticked_mention_passes():
    assert g.check([], "The gate matches `not proven` in a body.", [], REPO)[0]


def test_fenced_block_mention_passes():
    body = "Notes\n```\nStatus: not proven yet\n```\ndone"
    assert g.check([], body, [], REPO)[0]


def test_plain_prose_forms_still_fail():
    assert not g.check([], "This flow is not proven.", [], REPO)[0]
    assert not g.check([], 'Quoted "x" then Status: not proven yet', [], REPO)[0]


def test_passed_run_unblocks():
    body = f"E2E proof: {URL}"
    assert g.check(["needs-e2e"], body, [], REPO, ok_run)[0]


def test_failed_run_blocks():
    assert not g.check(["needs-e2e"], f"E2E proof: {URL}", [], REPO, bad_run)[0]


def test_other_repo_run_ignored():
    body = "E2E proof: https://github.com/other/repo/actions/runs/1"
    assert not g.check(["needs-e2e"], body, [], REPO, ok_run)[0]


def test_green_non_e2e_run_rejected():
    pr_ci = run(path=".github/workflows/pr.yml", event="pull_request")
    ok, msg = g.check(["needs-e2e"], f"E2E proof: {URL}", [], REPO, pr_ci)
    assert not ok and "not an E2E workflow" in msg


def test_ref_suffix_in_path_is_ignored():
    assert g.check(["needs-e2e"], f"E2E proof: {URL}", [], REPO, run(path=NIGHTLY + "@refs/heads/main"))[0]


def test_helper_run_needs_its_install_proof():
    def helper(jobs):
        info = {"path": ".github/workflows/helper.yml", "event": "workflow_dispatch",
                "status": "completed", "conclusion": "success", "passed_jobs": jobs}
        return g.check(["needs-e2e"], f"E2E proof: {URL}", [], REPO, lambda repo, r: info)[0]
    assert helper(["build (linux/amd64)", "install proof (ublue-os/silverblue-main)"])
    assert not helper(["build (linux/amd64)"])
    assert not helper([])


def test_wrong_event_rejected():
    assert not g.check(["needs-e2e"], f"E2E proof: {URL}", [], REPO, run(event="pull_request"))[0]


def test_unfinished_run_rejected():
    assert not g.check(["needs-e2e"], f"E2E proof: {URL}", [], REPO, run(status="in_progress", conclusion=None))[0]


def test_unreadable_run_rejected():
    assert not g.check(["needs-e2e"], f"E2E proof: {URL}", [], REPO, lambda repo, r: {})[0]


def test_lookup_once_per_run():
    calls = []
    def look(repo, r):
        calls.append(r)
        return run()(repo, r)
    g.check(["needs-e2e"], f"E2E proof: {URL}", [], REPO, look)
    assert calls == ["123"]


def test_duplicate_proof_url_deduped():
    calls = []
    def look(repo, r):
        calls.append(r)
        return run()(repo, r)
    ok, msg = g.check(["needs-e2e"], f"E2E proof: {URL}\nE2E proof: {URL}", [], REPO, look)
    assert ok and calls == ["123"] and msg.count("123") == 1


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for t in tests:
        t()
    print(f"{len(tests)} passed")
