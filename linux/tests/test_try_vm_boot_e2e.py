"""The download of try_vm_boot_e2e.py. Needs no KVM and no network."""

import io
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import try_vm_boot_e2e as e2e  # noqa: E402

class Response(io.BytesIO):
    def __init__(self, data, length):
        super().__init__(data)
        self.headers = {"Content-Length": str(length)}


def serve(monkeypatch, *answers):
    left = list(answers)

    def urlopen(url, timeout):
        answer = left.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(e2e.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(e2e.time, "sleep", lambda seconds: None)
    return left


def test_the_download_is_tried_again(tmp_path, monkeypatch):
    left = serve(monkeypatch, ConnectionResetError(), Response(b"half", 8), Response(b"complete", 8))
    e2e.fetch_image(str(tmp_path / "image"))
    assert (tmp_path / "image").read_bytes() == b"complete"
    assert left == []


def test_the_download_gives_up(tmp_path, monkeypatch):
    left = serve(monkeypatch, *(ConnectionResetError() for _ in range(e2e.DOWNLOAD_ATTEMPTS + 1)))
    with pytest.raises(ConnectionResetError):
        e2e.fetch_image(str(tmp_path / "image"))
    assert len(left) == 1
