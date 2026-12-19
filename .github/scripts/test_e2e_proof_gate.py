import sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).parent))
import e2e_proof_gate as g

REPO = "tuna-os/escape-hatch"
URL = f"https://github.com/{REPO}/actions/runs/123"
ok_run = lambda repo, r: "success"
bad_run = lambda repo, r: "failure"


def test_plain_pr_passes():
    assert g.check([], "fix typo", ["README.md"], REPO)[0]


def test_policy_file_without_proof_fails():
    assert not g.check([], "", ["windows/app/install_policy.go"], REPO)[0]


def test_label_without_proof_fails():
    assert not g.check(["needs-e2e"], "", [], REPO)[0]
    assert not g.check(["e2e-proof-required"], "", [], REPO)[0]


def test_not_proven_body_fails():
    assert not g.check([], "Status: not proven yet", [], REPO)[0]


def test_passed_run_unblocks():
    body = f"E2E proof: {URL}"
    assert g.check(["needs-e2e"], body, [], REPO, ok_run)[0]


def test_failed_run_blocks():
    assert not g.check(["needs-e2e"], f"E2E proof: {URL}", [], REPO, bad_run)[0]


def test_other_repo_run_ignored():
    body = "E2E proof: https://github.com/other/repo/actions/runs/1"
    assert not g.check(["needs-e2e"], body, [], REPO, ok_run)[0]
