#!/usr/bin/env python3
"""Print which heavy lanes a queued change touches, for e2e-proof-gate.yml.

Reads the changed paths (one per line) on stdin and prints `<lane>=true|false`
lines for $GITHUB_OUTPUT. The path filters are the ones in pr.yml, so a lane
runs in the merge queue for the same files as on a pull request.
"""
import re
import sys
from pathlib import Path

import yaml

PR_YML = Path(__file__).resolve().parents[1] / "workflows/pr.yml"
# lane name in the gate -> filter name in pr.yml
LANES = {"linux": "linux", "macos-move": "macos-move", "winui": "windows-winui-preview"}


def glob_regex(pattern):
    """`**/` any directories, `**` anything, `*` anything but a slash."""
    parts = re.split(r"(\*\*/|\*\*|\*)", pattern)
    table = {"**/": "(?:.*/)?", "**": ".*", "*": "[^/]*"}
    return re.compile("".join(table.get(p, re.escape(p)) for p in parts))


def filters():
    workflow = yaml.safe_load(PR_YML.read_text(encoding="utf-8"))
    return yaml.safe_load(workflow["jobs"]["changes"]["with"]["filters"])


def lanes(paths):
    wanted = filters()
    return {
        lane: any(glob_regex(g).fullmatch(p) for g in wanted[name] for p in paths)
        for lane, name in LANES.items()
    }


if __name__ == "__main__":
    for lane, hit in lanes([l for l in sys.stdin.read().splitlines() if l]).items():
        print(f"{lane}={'true' if hit else 'false'}")
