#!/usr/bin/env python3
"""A qga_call budget above 60 s reaches qga.py's exec wait (run 47516625850).

The uninstall that gives the "Replace Windows" space back runs for minutes.
qga.py waited 60 s for the guest process however long the caller allowed, so
the harness read an empty answer while the uninstall went on in the guest.

The budget also reaches qga.py as --deadline (#223): `timeout` ends only the
host side of `podman exec`, so the client must end itself in the container.

Run: python3 tests/unit/test_qga_exec_timeout.py
"""

import importlib.util
import pathlib
import socket
import subprocess
import sys
import tempfile
import time

HERE = pathlib.Path(__file__).resolve().parent
QGA = HERE.parent / "e2e" / "qga.py"
spec = importlib.util.spec_from_file_location("qga", QGA)
qga = importlib.util.module_from_spec(spec)
spec.loader.exec_module(qga)

seen = []
timeouts = []


class FakeAgent:
    def __init__(self, *_args, timeout=60.0, **_kwargs):
        timeouts.append(timeout)

    def exec(self, path, args, exec_timeout=None):
        seen.append(exec_timeout)
        return 0, b"", b""

    def close(self):
        pass


def check_deadline():
    """A client whose agent never answers ends itself with 124, on time."""
    with tempfile.TemporaryDirectory() as folder:
        path = str(pathlib.Path(folder) / "deaf.sock")
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
            listener.bind(path)
            listener.listen(8)  # the kernel accepts; nothing ever answers
            for command in (["ping"], ["info"], ["powershell", "x"], ["reconnect"]):
                started = time.monotonic()
                # run() returns only after the process is gone and reaped.
                result = subprocess.run(
                    [sys.executable, str(QGA), "--socket", path, "--deadline", "1", *command],
                    capture_output=True, text=True, timeout=20)
                elapsed = time.monotonic() - started
                assert result.returncode == 124, (command, result)
                assert 0.9 <= elapsed < 2.5, (command, elapsed)
                assert result.stdout == "", (command, result)
                assert len(result.stderr.splitlines()) == 1, (command, result)
    # A limit that would switch the timer off is refused, not ignored.
    for bad in ("0", "-1", "nan", "inf", "x"):
        result = subprocess.run([sys.executable, str(QGA), f"--deadline={bad}", "ping"],
                                capture_output=True, text=True, timeout=20)
        assert result.returncode == 2, (bad, result)


def main():
    check_deadline()
    qga.GuestAgent = FakeAgent
    for argv, want in ((["qga.py", "powershell", "x"], None),
                       (["qga.py", "--exec-timeout", "895", "powershell", "x"], 895.0),
                       (["qga.py", "--exec-timeout", "300", "exec", "/bin/sh", "-c", "true"], 300.0)):
        seen.clear()
        timeouts.clear()
        sys.argv = argv
        code = qga.main()
        assert code == 0 and seen == [want], (argv, code, seen)
        # The socket wait follows a budget above 60 s (run 48862698637).
        assert timeouts == [max(60.0, want or 0)], (argv, timeouts)

    # qga_call passes the budget only when it is above 60 s.
    lib = HERE.parent / "e2e" / "lib" / "qga-transport.sh"
    fake = pathlib.Path(tempfile.mkdtemp()) / "fake-runtime"
    fake.write_text('#!/bin/sh\nshift 2\nprintf "%s\\n" "$@"\n')
    fake.chmod(0o755)
    script = f'''
        source "{lib}"
        WOOTC_QGA_RUNTIME="{fake}" WOOTC_QGA_CONTAINER=c WOOTC_QGA_CLIENT=qga.py
        WOOTC_QGA_CALL_TIMEOUT=900 qga_call powershell x | tr '\\n' ' '; echo
        WOOTC_QGA_CALL_TIMEOUT=60 qga_call powershell x | tr '\\n' ' '; echo
        WOOTC_QGA_CALL_TIMEOUT=900 qga_call_retry read x | tr '\\n' ' '; echo
        WOOTC_QGA_CALL_TIMEOUT=5 qga_call_retry ping | tr '\\n' ' '; echo
    '''
    out = subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=True).stdout.splitlines()
    assert out[0].strip() == "python3 qga.py --deadline 900 --exec-timeout 895 powershell x", out
    assert out[1].strip() == "python3 qga.py --deadline 60 powershell x", out
    assert out[2].strip() == "python3 qga.py --deadline 900 read x", out
    assert out[3].strip() == "python3 qga.py --deadline 5 ping", out
    print("ok")


if __name__ == "__main__":
    main()
