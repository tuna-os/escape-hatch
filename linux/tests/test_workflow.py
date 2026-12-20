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


def test_apt_update_fails_on_index_errors():
    for line in _lines("apt-get"):
        if " update" in line:
            assert "APT::Update::Error-Mode=any" in line, line


def test_downloads_use_retry_wrapper():
    for needle in ("apt-get", "flatpak remote-add", "flatpak install"):
        for line in _lines(needle):
            assert line.strip().startswith("retry "), line
