#!/usr/bin/env python3
"""Live end-to-end check of the Bootables install links.

The Bootables site (https://bootables.org) renders each listing's
`escapeHatch.link` and `escapeHatch.migrateLink` from its signed catalog as
the "Install" buttons. This script follows the same hops a person does:

1. Read the catalog the site serves.
2. Parse each link with this app's own parser (launch.py), as the app does
   when the browser opens it.
3. For a `build?bootables=OWNER/ID` link, run the real helper:
   `check-image --bootables OWNER/ID`. The helper verifies the catalog's
   Sigstore bundle, finds the listing and checks the image signature. The
   signer and the digest it reports must be the ones the catalog names.
4. For a `build?target=ID` link, the helper's own catalog must offer ID.
5. For a `migrate?image=ID` link, the migrate catalog this app ships must
   offer ID, and the move must install the listing's own tag, so the moved
   computer keeps getting updates.

Not a pytest module: it needs the network and a built helper. CI runs it in
helper.yml (custom image signature job):

    python3 linux/tests/bootables_links_e2e.py --helper PATH [--max-checks N]

Exit 0 when every link passes, 1 when one fails. A registry or network
fault is a warning, not a pass: the summary counts it.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
REPO = os.path.dirname(os.path.dirname(HERE))

from tunaos_media_writer import launch, migrate  # noqa: E402

# The file the site renders its buttons from. bootables.org serves the same
# file through a cache; this is the address the helper reads, so the digests
# compared below come from one copy.
CATALOG_URL = "https://tuna-os.github.io/bootables/v1/catalog.json"
MIGRATE_CATALOG = os.path.join(REPO, "catalog", "catalog.json")

# Keyless signatures stored only in the classic cosign .sig tag (issue
# #254). The helper reads keyless signatures as Sigstore bundles only, so
# today it refuses these, although cosign and the Bootables check accept
# them. They are still followed below: while #254 is open they must be
# refused as unsigned; once #254 lands they must pass the normal checks.
CLASSIC_KEYLESS = {
    ("projectbluefin", "dakota"),
    ("projectbluefin", "dakota-nvidia"),
}


def fetch_json(url: str) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": "escape-hatch-ci (+https://github.com/tuna-os/escape-hatch)"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.load(r)


def events(helper: str, *args: str) -> tuple[int, list[dict]]:
    p = subprocess.run([helper, *args], capture_output=True, text=True, timeout=600)
    out = []
    for line in p.stdout.splitlines():
        try:
            out.append(json.loads(line))
        except ValueError:
            pass
    return p.returncode, out


def pick_bootables(entries: list[dict], limit: int) -> list[dict]:
    """A spread of `build?bootables=` listings: one per signer kind and
    registry first (key, keyless on main, keyless on another branch, quay),
    then the rest in catalog order, up to limit."""
    linked = [e for e in entries if "bootables=" in (e["escapeHatch"].get("link") or "")]

    def kind(e: dict) -> tuple:
        s = e["escapeHatch"].get("signer") or {}
        return ("key" if "key" in s else "keyless@" if "@" in s.get("keyless", "") else "keyless",
                e["image"].split("/")[0])

    seen, first, rest = set(), [], []
    for e in linked:
        (rest if kind(e) in seen else first).append(e)
        seen.add(kind(e))
    return (first + rest)[:limit]


def check_bootables(helper: str, e: dict) -> str | None:
    """None when the helper accepts the listing as the catalog names it,
    "network" for a fault that says nothing, else the failure."""
    link = launch.link_from_uri(e["escapeHatch"]["link"])
    listing = f"{e['owner']}/{e['id']}"
    if link.bootables != listing or link.target:
        return f"link opens {link!r}, not the listing {listing}"
    rc, evs = events(helper, "check-image", "--bootables", link.bootables)
    last = evs[-1] if evs else {}
    if rc != 0:
        if last.get("event") == "error" and last.get("kind") == "network":
            return "network"
        return f"helper refused it: {last}"
    boot = next((ev for ev in evs if ev.get("event") == "bootables"), None)
    sig = next((ev for ev in evs if ev.get("event") == "signature"), None)
    if boot is None or sig is None:
        return f"helper sent no bootables or signature event: {evs}"
    want_digest = e["escapeHatch"]["imageRef"].split("@", 1)[1]
    if boot.get("digest") != want_digest or boot.get("listing") != listing:
        return f"helper resolved {boot}, catalog names {e['escapeHatch']['imageRef']}"
    signer = e["escapeHatch"]["signer"]
    name = signer.get("keyless") or signer.get("key", "")
    repo = name.split("@", 1)[0].split(":", 1)[0]
    if sig.get("signedBy") != repo:
        return f"signed by {sig.get('signedBy')}, catalog names {repo}"
    if sig.get("signedDigest") != want_digest:
        return f"helper checked {sig.get('signedDigest')}, catalog pinned {want_digest}"
    return None


def check_classic_keyless(helper: str, e: dict) -> str | None:
    """None while the helper handles the listing normally (#254 landed), or
    refuses it only because it does not read its classic keyless signature
    yet."""
    rc, evs = events(helper, "check-image", "--bootables", f"{e['owner']}/{e['id']}")
    last = evs[-1] if evs else {}
    if rc == 0:
        return check_bootables(helper, e)
    if last.get("event") == "error" and last.get("kind") == "network":
        return "network"
    if last.get("event") != "error" or last.get("kind") != "signature" or last.get("reason") != "unsigned":
        return f"helper refused it for another reason: {last}"
    return None


def check_target(targets: set[str], e: dict) -> str | None:
    link = launch.link_from_uri(e["escapeHatch"]["link"])
    if link.target not in targets:
        return f"the helper's catalog does not offer {link.target}"
    return None


def check_migrate(offers: list, windows: dict, e: dict) -> str | None:
    link = launch.migrate_from_uri(e["escapeHatch"]["migrateLink"])
    ref = f"{e['image']}:{e['tag']}"
    platforms = e["escapeHatch"].get("migratePlatforms") or []
    if not platforms:
        return "migrateLink without migratePlatforms"
    if "linux" in platforms:
        resolved = migrate.resolve_linked_image(offers, link.image)
        if resolved is None:
            return f"the Linux app offers no system {link.image!r}"
        offer, pulled = resolved
        if pulled != ref or pulled != offer.image_ref:
            return f"the move would install {pulled}, the listing is {ref}"
    if "windows" in platforms and windows.get(link.image) != ref:
        return f"the Windows catalog entry {link.image!r} is {windows.get(link.image)}, the listing is {ref}"
    return None


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--helper", required=True, help="path to tunaos-media-helper")
    ap.add_argument("--catalog-url", default=CATALOG_URL)
    ap.add_argument("--max-checks", type=int, default=8, help="bootables listings to check with the helper")
    ap.add_argument("--summary", default=os.environ.get("GITHUB_STEP_SUMMARY"))
    args = ap.parse_args()

    catalog = fetch_json(args.catalog_url)
    entries = [e for e in catalog["entries"] if not e.get("hidden")]
    offers = migrate.load_offers(MIGRATE_CATALOG)
    with open(MIGRATE_CATALOG, encoding="utf-8") as fh:
        windows = {x["id"]: ((x.get("platforms") or {}).get("windows-x86_64") or {}).get("imageRef")
                   for x in json.load(fh)["entries"] if "held" not in x}
    rc, evs = events(args.helper, "catalog")
    cat = next((ev for ev in evs if ev.get("event") == "catalog"), {})
    targets = {t.get("id") for t in cat.get("targets", [])}

    rows, failed, faults = [], 0, 0

    def record(kind: str, e: dict, link: str, why: str | None) -> None:
        nonlocal failed, faults
        verdict = "pass" if why is None else "network fault" if why == "network" else f"FAIL: {why}"
        failed += why not in (None, "network")
        faults += why == "network"
        rows.append(f"| {kind} | `{e['owner']}/{e['id']}` | `{link}` | {verdict} |")
        print(f"{kind:9} {e['owner']}/{e['id']}: {verdict}", flush=True)

    supported = [e for e in entries if (e["owner"], e["id"]) not in CLASSIC_KEYLESS]
    for e in pick_bootables(supported, args.max_checks):
        record("bootables", e, e["escapeHatch"]["link"], check_bootables(args.helper, e))
    for e in entries:
        if (e["owner"], e["id"]) in CLASSIC_KEYLESS and "bootables=" in (e["escapeHatch"].get("link") or ""):
            record("classic", e, e["escapeHatch"]["link"], check_classic_keyless(args.helper, e))
        link = e["escapeHatch"].get("link") or ""
        if "target=" in link:
            record("target", e, link, check_target(targets, e))
        if e["escapeHatch"].get("migrateLink"):
            record("migrate", e, e["escapeHatch"]["migrateLink"], check_migrate(offers, windows, e))

    counts = {k: sum(1 for r in rows if r.startswith(f"| {k} ")) for k in ("bootables", "classic", "target", "migrate")}
    print(f"{len(rows)} links: {counts}; {failed} failed, {faults} network faults")
    if args.summary:
        with open(args.summary, "a", encoding="utf-8") as fh:
            fh.write("### Bootables links: website, app, helper\n\n| link | listing | href | result |\n|---|---|---|---|\n")
            fh.write("\n".join(rows) + "\n")
    if not counts["bootables"] or not counts["migrate"]:
        print("::error::the Bootables catalog has no bootables= or migrate links to follow")
        return 1
    if faults and faults == counts["bootables"]:
        print("::error::every helper check hit a network fault: nothing was proven")
        return 1
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
