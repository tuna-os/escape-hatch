#!/usr/bin/env python3
"""Write app/public/downloads.json for the one-click download view.

Read at deploy time so the page never carries a hand-copied list. `prebuilt`
stays in the schema and is always empty: R2 holds no ISOs, and the page builds
each one from its GHCR image or hands it to Media Writer.
  - Escape Hatch: the newest non-draft, non-prerelease GitHub release
    tagged media-writer-v*, keyed by platform. tuna-os/escape-hatch is asked
    first; until it has published one, the releases tuna-os/iso-builder made
    before the move are used, so the page never loses its app route.
    `version`, `size`, `signed` and `checksumsUrl` describe `url`, which is
    pinned to that release. `latestUrl` and `latestChecksumsUrl` follow
    releases/latest, so a release published after this deploy reaches the
    page; never apply `version`, `size` or `signed` to them. They are left out
    unless GitHub's latest release is this release at deploy time, and only
    the files that release.yml requires get one. `latest` is shared by every
    release of the repository: when a release without the app files takes it
    after a deploy, the latest links are 404s until the next deploy.

A release list that cannot be read leaves the app out and prints a GitHub
Actions warning: the page then offers fewer routes, never a dead link.
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import sys
import urllib.request

RELEASES_URL = "https://api.github.com/repos/tuna-os/escape-hatch/releases?per_page=30"
RELEASE_HOST = "https://github.com/tuna-os/escape-hatch/releases/download/"
LATEST_RELEASE_URL = "https://api.github.com/repos/tuna-os/escape-hatch/releases/latest"
LATEST_HOST = "https://github.com/tuna-os/escape-hatch/releases/latest/download/"
# Searched in order; the first source with a usable release wins.
RELEASE_SOURCES = (
    (RELEASES_URL, RELEASE_HOST),
    ("https://api.github.com/repos/tuna-os/iso-builder/releases?per_page=30",
     "https://github.com/tuna-os/iso-builder/releases/download/"),
)
MEDIA_WRITER_ASSETS = {
    "TunaOS-Media-Writer-macOS.dmg": "macos",
    "TunaOS-Media-Writer-Windows-x64.msi": "windows-x64",
    "TunaOS-Media-Writer-Linux-x86_64.flatpak": "linux-x86_64",
    "TunaOS-Media-Writer-Linux-aarch64.flatpak": "linux-aarch64",
}
# release.yml publishes without these when their build is missing, so a latest
# link to one can become a 404 after the deploy: they keep only the pinned url.
OPTIONAL_ASSETS = {"TunaOS-Media-Writer-Linux-aarch64.flatpak"}
# signing.json, attached by the Media Writer release workflow, records what each
# platform job actually did. Only these values mean the OS will open the app
# without a warning; anything else (absent, adhoc, unsigned) shows the
# first-launch hint on the page.
SIGNING_ASSET = "signing.json"
CHECKSUMS_ASSET = "SHA256SUMS"
TRUSTED_SIGNING = {"developer-id-notarized", "authenticode"}


def fetch_json(url: str, token: str | None = None):
    headers = {"Accept": "application/json", "User-Agent": "tuna-os-iso-builder-deploy"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=30) as response:
        return json.load(response)


def media_writer_from_releases(releases: list, fetch=fetch_json, host: str = RELEASE_HOST) -> dict | None:
    for release in releases:
        tag = str(release.get("tag_name", ""))
        if release.get("draft") or release.get("prerelease") or not tag.startswith("media-writer-v"):
            continue
        assets, signing_url, checksums_url = {}, None, None
        for asset in release.get("assets", []):
            url = asset.get("browser_download_url")
            if not (isinstance(url, str) and url.startswith(host) and asset.get("state", "uploaded") == "uploaded"):
                continue
            if asset.get("name") == SIGNING_ASSET:
                signing_url = url
            elif asset.get("name") == CHECKSUMS_ASSET:
                checksums_url = url
            elif key := MEDIA_WRITER_ASSETS.get(asset.get("name")):
                assets[key] = {"url": url, "size": asset.get("size")}
        if not assets:
            continue
        signing = {}
        if signing_url:
            try:
                signing = fetch(signing_url) or {}
            except Exception as error:  # noqa: BLE001 - unknown signing shows the hint
                print(f"::warning::{SIGNING_ASSET} of {tag} unreadable ({error}); treating every app as unsigned")
        for key, asset in assets.items():
            asset["signed"] = signing.get(key) in TRUSTED_SIGNING
        return {
            "version": tag.removeprefix("media-writer-v"),
            "checksumsUrl": checksums_url,
            "assets": assets,
        }
    return None


def add_latest_urls(writer: dict, latest: dict) -> None:
    # The repository has one `latest`, and windows-winui-preview.yml gives it to
    # a full Windows release. Every latest link would then be a 404.
    tag = f"media-writer-v{writer['version']}"
    if latest.get("tag_name") != tag:
        print(f"::warning::releases/latest is {latest.get('tag_name')}, not {tag}; app links stay on {tag}")
        return
    for name, key in MEDIA_WRITER_ASSETS.items():
        if key in writer["assets"] and name not in OPTIONAL_ASSETS:
            writer["assets"][key]["latestUrl"] = LATEST_HOST + name
    if writer["checksumsUrl"]:
        writer["latestChecksumsUrl"] = LATEST_HOST + CHECKSUMS_ASSET


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", default="app/public/downloads.json")
    parser.add_argument("--releases-url", help="read only this release list (its download host must be RELEASE_HOST)")
    args = parser.parse_args()
    sources = ((args.releases_url, RELEASE_HOST),) if args.releases_url else RELEASE_SOURCES

    doc = {
        "schemaVersion": 1,
        "generatedAt": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "sources": {"mediaWriter": None},
        "prebuilt": {},
        "mediaWriter": None,
    }
    token = os.environ.get("GITHUB_TOKEN")
    for url, host in sources:
        try:
            writer = media_writer_from_releases(fetch_json(url, token), host=host)
        except Exception as error:  # noqa: BLE001
            print(f"::warning::release list {url} unavailable ({error})")
            continue
        if writer:
            doc["mediaWriter"], doc["sources"]["mediaWriter"] = writer, url
            # A release from before the move is not in releases/latest.
            if host == RELEASE_HOST:
                try:
                    add_latest_urls(writer, fetch_json(LATEST_RELEASE_URL, token))
                except Exception as error:  # noqa: BLE001 - the pinned links still work
                    print(f"::warning::latest release unreadable ({error}); app links stay on the pinned release")
            break
    if doc["mediaWriter"] is None:
        print("::warning::no Media Writer release found; the download page offers no Media Writer app")
    with open(args.out, "w", encoding="utf-8") as handle:
        json.dump(doc, handle, indent=1, sort_keys=True)
        handle.write("\n")
    writer = doc["mediaWriter"]
    print("downloads.json: " f"media writer "
          f"{writer['version'] + ' ' + ','.join(sorted(writer['assets'])) if writer else 'none'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
