#!/usr/bin/env python3
"""A command's result is its own when Windows reuses a process ID.

The guest agent keeps each finished process until someone reads its status, and
looks it up by PID, oldest first. A probe that its caller gave up on stays in
that table. A later command that gets the same PID then read the probe's output:
`wootc.exe status` answered `Windows_NT` (the `$env:OS` probe), in run
53145715743.

Run: python3 tests/unit/test_qga_exec_pid_reuse.py
"""

import base64
import importlib.util
import pathlib

QGA = pathlib.Path(__file__).resolve().parent.parent / "e2e" / "qga.py"
spec = importlib.util.spec_from_file_location("qga", QGA)
qga = importlib.util.module_from_spec(spec)
spec.loader.exec_module(qga)


def exited(text, code=0):
    return {"exited": True, "exitcode": code, "out-data": base64.b64encode(text).decode()}


class TableAgent(qga.GuestAgent):
    """The agent's process table: status reads the oldest entry of a PID."""

    def __init__(self, table):
        self.table = list(table)

    def request(self, execute, arguments=None):
        if execute == "guest-exec":
            return {"pid": 7}
        if not self.table:
            raise qga.GuestError("GenericError: PID 7 does not exist")
        status = self.table[0]
        if isinstance(status, list):  # a process that is still running at first
            return status.pop(0) if len(status) > 1 else self.table.pop(0)[0]
        return self.table.pop(0)


def main():
    own = exited(b"own", 3)
    for stale in ([], [exited(b"Windows_NT")], [exited(b"one"), exited(b"two")]):
        for mine in (own, [{"exited": False}, own]):
            agent = TableAgent(stale + [list(mine) if isinstance(mine, list) else mine])
            result = agent.exec("x", [], exec_timeout=5)
            assert result == (3, b"own", b""), (stale, mine, result)
    print("ok")


if __name__ == "__main__":
    main()
