"""The Linux CI workflow retries its test-tool downloads."""
from pathlib import Path

WORKFLOW = Path(__file__).resolve().parents[2] / ".github/workflows/linux.yml"


def _lines(needle):
    found = [l for l in WORKFLOW.read_text().splitlines() if needle in l]
    assert found, needle
    return found


def test_apt_retries():
    for line in _lines("apt-get"):
        assert "Acquire::Retries=" in line, line


def test_pip_retries():
    for line in _lines("pip install"):
        assert "--retries" in line, line
