"""The waits and the download of try_vm_boot_e2e.py. Needs no KVM and no network."""

import io
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import try_vm_boot_e2e as e2e  # noqa: E402

READY = "[INFO  virtiofsd] Waiting for vhost-user socket connection...\n"


class Daemon:
    """A child process whose poll() gives the next code, then repeats the last."""

    def __init__(self, *codes):
        self.codes = list(codes)
        self.returncode = None

    def poll(self):
        self.returncode = self.codes.pop(0) if len(self.codes) > 1 else self.codes[0]
        return self.returncode


def paths(tmp_path, log_text):
    socket, log = tmp_path / "share.sock", tmp_path / "share.log"
    socket.touch()
    log.write_text(log_text)
    return str(socket), str(log)


def test_a_ready_daemon_ends_the_wait(tmp_path):
    e2e.wait_until_ready(*paths(tmp_path, READY), Daemon(None))


@pytest.mark.parametrize("log_text", ["", "can't apply the child capabilities\n", READY])
def test_a_socket_of_a_daemon_that_exited_is_not_ready(tmp_path, log_text):
    with pytest.raises(AssertionError, match="virtiofsd exited with 1"):
        e2e.wait_until_ready(*paths(tmp_path, log_text), Daemon(1))


def test_a_socket_alone_is_not_ready(tmp_path):
    with pytest.raises(AssertionError, match="virtiofsd exited with 1"):
        e2e.wait_until_ready(*paths(tmp_path, ""), Daemon(None, None, 1))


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
