"""The pinned musl and Rust archives need backup download servers.

No PyYAML here: the tests run in the Flatpak sandbox, where only pytest is
vendored. The manifest is read line by line.
"""

import re
from pathlib import Path
from urllib.parse import urlparse

MANIFEST = Path(__file__).resolve().parents[1] / "org.tunaos.MediaWriter.yml"
HOSTS = {"musl.libc.org", "static.rust-lang.org"}


def _archive_sources():
    """Yield dicts {url, sha256, mirrors} for each `type: archive` source."""
    sources, cur, in_mirrors = [], None, False
    for line in MANIFEST.read_text().splitlines():
        m = re.match(r"^(\s*)- type: archive\s*$", line)
        if m:
            cur = {"url": None, "sha256": None, "mirrors": []}
            sources.append(cur)
            in_mirrors = False
            continue
        if cur is None:
            continue
        if re.match(r"^\s*- type:", line) or re.match(r"^  - name:", line):
            cur = None
            continue
        m = re.match(r"^\s+(url|sha256):\s*(\S+)\s*$", line)
        if m:
            cur[m.group(1)] = m.group(2)
            in_mirrors = False
        elif re.match(r"^\s+mirror-urls:\s*$", line):
            in_mirrors = True
        elif in_mirrors and (m := re.match(r"^\s+-\s+(\S+)\s*$", line)):
            cur["mirrors"].append(m.group(1))
        else:
            in_mirrors = False
    return [
        s
        for s in sources
        if s["url"]
        and s["url"].startswith("https://")
        and urlparse(s["url"]).hostname in HOSTS
    ]


def test_pinned_archives_found():
    # musl plus eight Rust archives (4 per arch).
    assert len(_archive_sources()) == 9


def test_every_pinned_archive_has_mirrors():
    for s in _archive_sources():
        assert s["mirrors"], f"no mirror-urls for {s['url']}"


def test_mirrors_are_https_with_same_file_name():
    for s in _archive_sources():
        name = s["url"].rsplit("/", 1)[1]
        for mirror in s["mirrors"]:
            assert mirror.startswith("https://"), mirror
            assert mirror.rsplit("/", 1)[1] == name, mirror


def test_sha256_still_pinned():
    for s in _archive_sources():
        assert s["sha256"] and re.fullmatch(r"[0-9a-f]{64}", s["sha256"]), s["url"]


def test_the_app_ships_the_helper_and_both_engines():
    # The helper runs its engines from beside itself. Without the fetcher every
    # target with a pinned installer image fails (#527).
    commands = [l for l in MANIFEST.read_text().splitlines() if re.match(r"^\s+- cd helper && go ", l)]
    built = {m.group(1) for l in commands if (m := re.search(r" -o /app/bin/(\S+)", l))}
    assert built == {"tunaos-media-helper", "tunaos-media-engine", "tunaos-media-write-medium"}
    # Nothing may be built after the module cache is gone.
    assert "go clean -modcache" in commands[-1]


def test_the_helper_build_stages_every_module_it_replaces():
    # helper/go.mod replaces modules with directories of this repository. The
    # Flatpak build sees only the sources that the manifest stages.
    helper = MANIFEST.read_text().split("- name: tunaos-media-helper\n")[1].split("\n  - name:")[0]
    gomod = (MANIFEST.parents[1] / "helper" / "go.mod").read_text()
    replaced = re.findall(r"^replace \S+ => (\.\./\S+)$", gomod, re.M)
    assert "../catalog" in replaced
    for path in replaced:
        dest = path.removeprefix("../")
        if re.search(rf"- type: dir\n\s+path: {re.escape(path)}\n\s+dest: {dest}\n", helper):
            continue
        # Or file by file: every file that the module builds from.
        files = [MANIFEST.parents[1] / dest / "go.mod", *(MANIFEST.parents[1] / dest).glob("*.go")]
        files += [MANIFEST.parents[1] / dest / "catalog.json"] if dest == "catalog" else []
        for file in files:
            entry = rf"- type: file\n\s+path: {re.escape(f'{path}/{file.name}')}\n\s+dest: {dest}\n"
            assert re.search(entry, helper), f"{path}/{file.name} is not staged"
