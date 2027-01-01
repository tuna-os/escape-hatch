#!/usr/bin/env python3
"""Report the arrival check (wootc-first-boot-check --json) of an installed VM (#1133).

Prints one line per check, then the mismatches with what the harness knows.
Report-only: the exit status is 0 whatever the result. Wi-Fi and sound are
reported as observed, because a VM can lack both. After "Remove Windows" the
tool reports neither windows-entry nor go-back, and that is not a mismatch.

usage: first_boot_check_report.py RESULT.json [--bitlocker on|off]
"""
import json
import sys


def load(path):
    """(result, None), or (None, why it is not run)."""
    try:
        with open(path, encoding="utf-8") as stream:
            data = json.load(stream)
    except (OSError, ValueError) as error:
        return None, f"the result is unreadable: {error}"
    if not isinstance(data, dict) or not isinstance(data.get("checks"), list):
        return None, "the result has no list of checks"
    return data, None


def judge(result, bitlocker=False):
    """(one line per check, the mismatches)."""
    lines, mismatches = [], []
    recovery = result.get("recovery")
    if not isinstance(recovery, dict):
        recovery = {}
    by_id = {}
    for item in result["checks"]:
        if not isinstance(item, dict):
            mismatches.append("a check is not an object")
            continue
        identifier, status, rid = item.get("id"), item.get("status"), item.get("recovery")
        by_id[identifier] = status
        lines.append(f"{identifier}\t{status}\t{rid or '-'}")
        if status in ("problem", "unknown"):
            entry = recovery.get(rid) if rid else None
            if not isinstance(entry, dict) or not entry.get("steps"):
                mismatches.append(f"{identifier} is {status} without a recovery step (recovery id: {rid or 'none'})")
    if not bitlocker and by_id.get("files") != "ok":
        mismatches.append(f"files is {by_id.get('files', 'absent')}, expected ok with BitLocker off")
    always = result.get("always")
    if not isinstance(always, list):
        always = []
    # Once Windows is removed, the tool drops the windows-entry check and the
    # go-back entry point together. One without the other is a mismatch.
    removed = "windows-entry" not in by_id and "go-back" not in always
    if not removed:
        if by_id.get("windows-entry") != "ok":
            mismatches.append(f"windows-entry is {by_id.get('windows-entry', 'absent')}, expected ok beside Windows")
        if "go-back" not in always:
            mismatches.append("always lacks go-back")
    if "linux-does-not-start" not in always:
        mismatches.append("always lacks linux-does-not-start")
    return lines, mismatches


def main(argv):
    if len(argv) < 2:
        print("not run: no result file given")
        return 0
    bitlocker = "--bitlocker" in argv and argv[argv.index("--bitlocker") + 1:][:1] == ["on"]
    result, why = load(argv[1])
    if result is None:
        print(f"not run: {why}")
        return 0
    lines, mismatches = judge(result, bitlocker)
    for line in lines:
        print(line)
    for mismatch in mismatches:
        print(f"mismatch: {mismatch}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
