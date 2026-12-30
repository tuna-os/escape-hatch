#!/usr/bin/env python3
"""Bring a bootables.org listing into the Windows catalog, for the intake workflow.

    intake_entry.py select --bootables CATALOG.json --catalog catalog/catalog.json
                           --skip catalog/intake-skip.json [--open-issues ISSUES.json]
                           [--max 2] [--listing OWNER/ID] [--today YYYY-MM-DD]
    intake_entry.py check  --listing LISTING.json
    intake_entry.py apply  --repo DIR --listing LISTING.json --probe PROBE.json
                           [--max-compressed-gib 5]

`select` prints {"candidates": [listing, ...], "ineligible": [{"key", "code",
"reason"}], "inCatalog": N, "waiting": N}. A listing is a checked subset of one bootables.org entry:
key (OWNER/ID), owner, id, ref, name, variant, summary, base, desktop,
desktopName, hardware.

`check` checks a listing that came back through workflow inputs and prints it
again, cleaned. `apply` decides whether the probed image can go to an install run, and when it
can, writes the catalog entry into the checkout at --repo: catalog/catalog.json,
its Linux copy, the generated Windows catalogs, and the tests that pin the
Windows catalog. It prints {"verdict", "reason", "id", "brand", "bootloader"}.
`verdict` is "ready" or the class of the problem; only "ready" writes files.

The bootables.org catalog is input from other people. Every field this script
passes on is checked against a fixed pattern or cleaned and cut to length, and
nothing here hands a field to a shell.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import shutil
import subprocess
import sys
import unicodedata
from pathlib import Path

PLATFORM = "windows-x86_64"
GIB = 1 << 30
# The E2E disk budget. Since #280/#283 the E2E sizes the Linux and VM disks
# from the image's minDiskGiB, so the limit is what a hosted runner can hold:
# aurora-dx (minDiskGiB 55, 5.25 GiB compressed) passed in run 50024260244.
# The compressed-size cap applies only when the probe could not work out
# minDiskGiB (aurora-dx at 5.25 GiB had failed on a fixed 30 GB disk).
MAX_MIN_DISK_GIB = 60
DEFAULT_MAX_COMPRESSED_GIB = 5.0
# A listing key, like the helper's (helper/internal/bootables).
OWNER = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}")
LISTING_ID = re.compile(r"[a-z0-9][a-z0-9-]{1,62}")
# The catalog schema's imageRef, with a tag, on ghcr.io: the Windows catalog
# offers only ghcr.io images (windows/app/catalog_sync.py valid_ref).
IMAGE_REF = re.compile(r"ghcr\.io(/[a-z0-9]+([._-][a-z0-9]+)*)+:[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}")
DESKTOP = re.compile(r"[a-z0-9][a-z0-9-]{0,29}")
# Hardware a Windows PC in the E2E (and most Windows PCs) does not have, or
# images with no desktop to move a person into.
EXCLUDED_HARDWARE = {"apple": "needs Apple T2 hardware", "server": "a server image, with no desktop"}
# Listings that need special hardware go after the others.
LATER_HARDWARE = {"nvidia", "handheld"}
DEFAULT_EMOJI = "\N{PENGUIN}"
FAMILIES = (
    (re.compile(r"almalinux|centos|rhel|red hat|rocky|el10", re.I), "el10"),
    (re.compile(r"fedora|universal blue|bazzite", re.I), "fedora"),
    (re.compile(r"\barch\b|cachyos", re.I), "arch"),
    (re.compile(r"debian|ubuntu", re.I), "debian"),
)
# A logo link the apps load: an SVG or PNG on raw.githubusercontent.com, pinned
# to a commit (the catalog schema's entry.logo). Anything else is left out.
LOGO = re.compile(r"https://raw\.githubusercontent\.com/[A-Za-z0-9-]+/[A-Za-z0-9._-]+/[0-9a-f]{40}/[A-Za-z0-9._/-]+\.(svg|png)")
COLOR = re.compile(r"#[0-9a-fA-F]{6}")
BRANDING_FIELDS = ("logo", "logoDark", "color")
ISSUE_MARKER = re.compile(r"<!-- catalog-intake: ([A-Za-z0-9-]+/[a-z0-9-]+) -->")


def clean(value, limit: int) -> str:
    """One line of printable text, at most `limit` characters."""
    if not isinstance(value, str):
        return ""
    text = "".join(c if unicodedata.category(c)[0] not in "CZ" or c == " " else " " for c in value)
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "\N{HORIZONTAL ELLIPSIS}"


# --- select ------------------------------------------------------------------

def catalog_refs(catalog: dict) -> set[str]:
    """The refs bootables.org matches a listing against (windows and linux)."""
    return {offer["imageRef"] for entry in catalog["entries"]
            for platform, offer in entry["platforms"].items() if platform in (PLATFORM, "linux")}


def listing(entry: dict) -> dict:
    """The checked subset of a bootables.org entry, or ValueError."""
    owner, ident = entry.get("owner"), entry.get("id")
    if not (isinstance(owner, str) and OWNER.fullmatch(owner) and isinstance(ident, str) and LISTING_ID.fullmatch(ident)):
        raise ValueError("the listing has no valid owner/id")
    hardware = [h for h in entry.get("hardware") or [] if isinstance(h, str) and DESKTOP.fullmatch(h)]
    desktop = entry.get("desktop") if isinstance(entry.get("desktop"), str) and DESKTOP.fullmatch(entry["desktop"]) else "other"
    return {
        "key": f"{owner}/{ident}",
        "owner": owner,
        "id": ident,
        "ref": entry.get("ref") if isinstance(entry.get("ref"), str) else "",
        "name": clean(entry.get("name"), 48),
        "variant": clean(entry.get("variant"), 32),
        "summary": clean(entry.get("summary") or entry.get("description"), 200),
        "base": clean(entry.get("base"), 48),
        "desktop": desktop,
        "desktopName": clean(entry.get("desktopName"), 32),
        "hardware": hardware,
        **listing_branding(entry),
    }


def listing_branding(entry: dict) -> dict:
    """The logo links and colour of a bootables.org entry that pass the
    catalog's patterns; the rest is left out, never guessed."""
    out = {}
    for field in ("logo", "logoDark"):
        value = entry.get(field)
        if isinstance(value, str) and len(value) <= 300 and LOGO.fullmatch(value) and ".." not in value:
            out[field] = value
    if "logo" not in out:
        out.pop("logoDark", None)
    if isinstance(entry.get("color"), str) and COLOR.fullmatch(entry["color"]):
        out["color"] = entry["color"].lower()
    return out


def skip_reason(skip: dict, key: str, today: dt.date) -> tuple[str, str] | None:
    item = (skip.get("skip") or {}).get(key)
    if not item:
        return None
    recheck = dt.date.fromisoformat(item["recheck"])
    if recheck <= today:
        return None
    return "skip-list", f"skip list until {item['recheck']}: {item['reason']}"


def open_issue_keys(issues: list[dict]) -> dict[str, int]:
    keys = {}
    for issue in issues:
        match = ISSUE_MARKER.search(issue.get("body") or "")
        if match:
            keys.setdefault(match[1], issue.get("number"))
    return keys


def ineligible(entry: dict, item: dict) -> tuple[str, str] | None:
    """(code, reason) when the listing cannot be an intake candidate as it is."""
    ref = item["ref"]
    rules = (
        ("no-amd64", "no amd64 image", "amd64" not in (entry.get("architectures") or [])),
        ("unavailable", "bootables.org marks it unavailable for a move (escapeHatch.available)",
         (entry.get("escapeHatch") or {}).get("available") is not True),
        ("hidden", "hidden or stale on bootables.org", bool(entry.get("hidden") or entry.get("stale"))),
        ("check-fails", "its bootables.org check fails", (entry.get("check") or {}).get("ok") is not True),
        ("not-ghcr", "the Windows catalog offers only ghcr.io images", not ref.startswith("ghcr.io/")),
        # An explicit tag is required (":latest" is one); a bare name is not in the form.
        ("bad-ref", "the image reference is not in the catalog's form", not IMAGE_REF.fullmatch(ref)),
        ("no-desktop", "no desktop", item["desktop"] == "none"),
    )
    for code, reason, hit in rules:
        if hit:
            return code, reason
    for hardware, reason in EXCLUDED_HARDWARE.items():
        if hardware in item["hardware"]:
            return f"hardware-{hardware}", reason
    return None


def select(bootables: dict, catalog: dict, skip: dict, issues: list[dict], limit: int,
           only: str | None, today: dt.date) -> dict:
    if bootables.get("schemaVersion") != 1 or not isinstance(bootables.get("entries"), list):
        raise ValueError("unsupported bootables.org catalog")
    refs = catalog_refs(catalog)
    listed = {entry.get("listing") for entry in catalog["entries"]}
    open_keys = open_issue_keys(issues)
    eligible, rejected, in_catalog = [], [], 0
    for entry in bootables["entries"]:
        try:
            item = listing(entry)
        except ValueError:
            continue
        if only and item["key"] != only:
            continue
        if item["ref"] in refs or item["key"] in listed:
            in_catalog += 1
            continue
        why = ineligible(entry, item)
        # A named listing is an owner's request to look again: only the
        # fixed rules above apply to it, not the skip list or an open issue.
        if why is None and not only:
            why = skip_reason(skip, item["key"], today)
            if why is None and item["key"] in open_keys:
                why = "open-issue", f"open intake issue or pull request #{open_keys[item['key']]}"
        if why:
            rejected.append({"key": item["key"], "code": why[0], "reason": why[1]})
        else:
            eligible.append(item)
    eligible.sort(key=lambda item: bool(LATER_HARDWARE & set(item["hardware"])))
    return {"candidates": eligible[:limit], "ineligible": rejected, "inCatalog": in_catalog,
            "waiting": max(0, len(eligible) - limit)}


# --- apply -------------------------------------------------------------------

def gate(probe: dict, max_compressed_gib: float) -> tuple[str, str]:
    """(verdict, reason) from the probe alone."""
    if "error" in probe:
        return "probe-error", f"the probe could not read the image: {clean(probe['error'], 300)}"
    if not probe.get("offerable"):
        return "not-offerable", clean(probe.get("reason"), 300) or "the probe says it cannot be offered"
    size = probe.get("compressedSize")
    min_disk = probe.get("minDiskGiB")
    if isinstance(min_disk, int) and min_disk > 0:
        if min_disk > MAX_MIN_DISK_GIB:
            return "too-large", (f"it needs a {min_disk} GB Linux disk, over the {MAX_MIN_DISK_GIB} GB a hosted "
                                 "E2E runner can hold beside Windows")
    elif isinstance(size, int) and size > max_compressed_gib * GIB:
        return "too-large", (f"{size / GIB:.2f} GiB compressed, over the {max_compressed_gib:g} GiB E2E disk budget, "
                             "and the probe could not work out its minimum disk")
    # A first-boot reboot unit (bazzite-hardware-setup.service) no longer
    # gates: since #267 the first Linux boot holds it (phase2-boot-hold), and
    # bazzite:stable passes the E2E with it (run 49926373647). The E2E decides.
    missing = [tool for tool, there in (probe.get("migrationTools") or {}).items() if there is False]
    if missing:
        return "missing-migration-tools", (f"the image has no {' and no '.join(missing)}; the E2E migration checks "
                                           "need them (apps-flatpak-install, printers)")
    if probe.get("backend") not in ("ostree", "composefs"):
        return "not-offerable", "the probe found no supported backend"
    return "ready", "the probe found nothing that stops an install run"


def family(base: str) -> str:
    for pattern, name in FAMILIES:
        if pattern.search(base):
            return name
    return "custom"


def entry_id(item: dict, taken: set[str]) -> str:
    for candidate in (item["id"], f"{item['owner'].lower()}-{item['id']}"):
        ident = re.sub(r"-+", "-", candidate).strip("-")
        if ident not in taken:
            return ident
    raise ValueError(f"no free catalog id for {item['key']}")


def entry_name(item: dict, names: set[str]) -> str:
    name = item["name"] or item["id"]
    if item["variant"] and item["variant"].casefold() not in name.casefold():
        name = f"{name} ({item['variant']})"
    if name in names:
        name = f"{name} ({item['owner']})"
    return name


def make_entry(item: dict, probe: dict, catalog: dict) -> dict:
    entries = catalog["entries"]
    ident = entry_id(item, {e["id"] for e in entries})
    offer = {"imageRef": item["ref"], "status": "experimental", "bootloader": probe["bootloader"]}
    if probe.get("mokEnroll"):
        offer["mokEnroll"] = probe["mokEnroll"]
    # README.md "Disk size": only when the probe read every layer.
    if isinstance(probe.get("minDiskGiB"), int) and probe["minDiskGiB"] >= 20:
        offer["minDiskGiB"] = probe["minDiskGiB"]
    platforms = {PLATFORM: offer}
    # The Linux app moves a computer to the same image, and `bootc-rebase scan`
    # checks the host first. A composefs image also needs a signer that
    # image_signature.rs accepts, and a listing cannot add one.
    if probe["backend"] == "ostree":
        platforms["linux"] = {"imageRef": item["ref"]}
    entry = {
        "id": ident,
        "listing": item["key"],
        "name": entry_name(item, {e["name"] for e in entries}),
        "description": item["summary"] or f"{item['name'] or item['id']}, listed on bootables.org.",
        "emoji": DEFAULT_EMOJI,
        "base": item["base"] or "Linux",
        "desktop": item["desktop"],
        "desktopName": item["desktopName"] or item["desktop"],
        "family": family(item["base"]),
        "backend": probe["backend"],
        "platforms": platforms,
    }
    entry.update(listing_branding(item))
    return entry


def render(value) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2) + "\n"


def insert_map_line(text: str, opener: str, line: str) -> str:
    """Add `line` as the last element of the Go map literal that `opener` starts."""
    start = text.index(opener)
    end = text.index("\n\t}\n", start)
    return text[:end] + "\n" + line + text[end:]


def insert_bats_want(text: str, ident: str) -> str:
    match = re.search(r'^want = \{(.*?)\}$', text, re.M | re.S)
    if match is None:
        raise ValueError("mok-enrollment.bats: no want set")
    return text[:match.end(1)] + f', "{ident}"' + text[match.end(1):]


def brand_for(repo: Path, ref: str) -> str:
    out = subprocess.run(["bash", str(repo / "windows/tests/e2e/e2e-brand.sh"), ref],
                         capture_output=True, text=True, check=True)
    return out.stdout.strip()


def brand_offers(repo: Path, brand: str, ident: str) -> bool:
    """True when the installer of `brand` lists the catalog id."""
    branding = repo / "windows/app/branding" / brand
    if (branding / "images.json").exists():
        return ident in {image["id"] for image in json.loads((branding / "images.json").read_text())}
    ids = json.loads((branding / "brand.json").read_text()).get("catalog")
    return ids is None or ident in ids


# The files write_entry can change, from the repository root.
WRITES = (
    "catalog/catalog.json",
    "linux/tunaos_media_writer/data/catalog.json",
    "windows/app/data/images.json",
    "windows/app/branding/tunaos/images.json",
    "windows/app/catalog_sources_test.go",
    "windows/app/catalog_mok_test.go",
    "windows/tests/unit/mok-enrollment.bats",
)


def write_entry(repo: Path, entry: dict) -> None:
    catalog_path = repo / "catalog/catalog.json"
    catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    catalog["entries"].append(entry)
    text = render(catalog)
    catalog_path.write_text(text, encoding="utf-8")
    (repo / "linux/tunaos_media_writer/data/catalog.json").write_text(text, encoding="utf-8")
    subprocess.run([sys.executable, str(repo / "windows/app/catalog_sync.py")], check=True)

    ident = entry["id"]
    mok = entry["platforms"][PLATFORM].get("mokEnroll") == "universalblue"
    go_tests = []
    path = repo / "windows/app/catalog_sources_test.go"
    path.write_text(insert_map_line(path.read_text(), "wantStatuses := map[string]string{",
                                    f'\t\t"{ident}": "experimental",'))
    go_tests.append(path)
    if mok:
        path = repo / "windows/app/catalog_mok_test.go"
        path.write_text(insert_map_line(path.read_text(), "needs := map[string]bool{", f'\t\t"{ident}": true,'))
        go_tests.append(path)
        path = repo / "windows/tests/unit/mok-enrollment.bats"
        path.write_text(insert_bats_want(path.read_text(), ident))
    gofmt = shutil.which("gofmt")
    if gofmt:
        subprocess.run([gofmt, "-w", *map(str, go_tests)], check=True)
    else:
        print("intake: gofmt not found; the Go test maps may need gofmt", file=sys.stderr)


def apply(repo: Path, item: dict, probe: dict, max_compressed_gib: float) -> dict:
    out = {"verdict": "", "reason": "", "id": None, "brand": None, "bootloader": probe.get("bootloader")}
    if probe.get("imageRef") != item["ref"]:
        out.update(verdict="probe-error", reason="the probe result is for another image")
        return out
    out["verdict"], out["reason"] = gate(probe, max_compressed_gib)
    if out["verdict"] != "ready":
        return out
    catalog = json.loads((repo / "catalog/catalog.json").read_text(encoding="utf-8"))
    entry = make_entry(item, probe, catalog)
    out["id"] = entry["id"]
    before = {path: path.read_bytes() for path in (repo / name for name in WRITES) if path.exists()}
    write_entry(repo, entry)
    # e2e-brand.sh finds the image's catalog id in the generated images.json,
    # so it runs after the write.
    out["brand"] = brand_for(repo, item["ref"])
    if not brand_offers(repo, out["brand"], entry["id"]):
        for path, data in before.items():
            path.write_bytes(data)
        out.update(verdict="brand-mismatch",
                   reason=(f"the E2E drives the {out['brand']} installer for this image, and that installer "
                           f"does not offer {entry['id']}"))
    return out


# --- branding -----------------------------------------------------------------

def refresh_branding(bootables: dict, catalog: dict) -> list[str]:
    """Copy each listing's logo links and colour onto the catalog entries that
    offer its image (matched by imageRef), so bootables.org stays the source of
    truth. An entry whose listing has none loses its own. Returns the ids of
    the entries that changed."""
    by_ref = {}
    for listed in bootables.get("entries") or []:
        if isinstance(listed, dict) and isinstance(listed.get("ref"), str):
            by_ref.setdefault(listed["ref"], listing_branding(listed))
    changed = []
    for entry in catalog["entries"]:
        refs = [offer.get("imageRef") for platform, offer in entry["platforms"].items() if platform in (PLATFORM, "linux")]
        found = next((by_ref[ref] for ref in refs if ref in by_ref), None)
        if found is None:
            continue
        before = {k: entry.get(k) for k in BRANDING_FIELDS}
        for k in BRANDING_FIELDS:
            entry.pop(k, None)
        # Keep the catalog's field order: branding after the emoji.
        items = list(entry.items())
        at = next((i + 1 for i, (k, _) in enumerate(items) if k == "emoji"), len(items))
        entry.clear()
        entry.update(items[:at] + [(k, found[k]) for k in BRANDING_FIELDS if k in found] + items[at:])
        if {k: entry.get(k) for k in BRANDING_FIELDS} != before:
            changed.append(entry["id"])
    return changed


def write_catalog(repo: Path, catalog: dict) -> None:
    text = render(catalog)
    (repo / "catalog/catalog.json").write_text(text, encoding="utf-8")
    (repo / "linux/tunaos_media_writer/data/catalog.json").write_text(text, encoding="utf-8")
    subprocess.run([sys.executable, str(repo / "windows/app/catalog_sync.py")], check=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="bootables.org intake for the Windows catalog")
    sub = parser.add_subparsers(dest="command", required=True)
    s = sub.add_parser("select")
    s.add_argument("--bootables", type=Path, required=True)
    s.add_argument("--catalog", type=Path, required=True)
    s.add_argument("--skip", type=Path, required=True)
    s.add_argument("--open-issues", type=Path)
    s.add_argument("--max", type=int, default=2)
    s.add_argument("--listing", default="")
    s.add_argument("--today", type=dt.date.fromisoformat, default=dt.date.today())
    c = sub.add_parser("check")
    c.add_argument("--listing", type=Path, required=True)
    a = sub.add_parser("apply")
    a.add_argument("--repo", type=Path, required=True)
    a.add_argument("--listing", type=Path, required=True)
    a.add_argument("--probe", type=Path, required=True)
    a.add_argument("--max-compressed-gib", type=float, default=DEFAULT_MAX_COMPRESSED_GIB)
    b = sub.add_parser("branding", help="copy logo links and colours from bootables.org onto the catalog")
    b.add_argument("--repo", type=Path, required=True)
    b.add_argument("--bootables", type=Path, required=True)
    args = parser.parse_args(argv)

    if args.command == "branding":
        repo = args.repo.resolve()
        catalog = json.loads((repo / "catalog/catalog.json").read_text(encoding="utf-8"))
        changed = refresh_branding(json.loads(args.bootables.read_text(encoding="utf-8")), catalog)
        if changed:
            write_catalog(repo, catalog)
        print(json.dumps({"changed": changed}, indent=2))
        return 0

    if args.command == "select":
        if args.listing and not re.fullmatch(r"[A-Za-z0-9-]+/[a-z0-9-]+", args.listing):
            parser.error("--listing is OWNER/ID")
        issues = json.loads(args.open_issues.read_text()) if args.open_issues else []
        out = select(json.loads(args.bootables.read_text(encoding="utf-8")),
                     json.loads(args.catalog.read_text(encoding="utf-8")),
                     json.loads(args.skip.read_text(encoding="utf-8")),
                     issues, max(0, args.max), args.listing or None, args.today)
    else:
        raw = json.loads(args.listing.read_text(encoding="utf-8"))
        # The listing came through workflow inputs: check it again.
        try:
            item = listing(raw)
        except ValueError as exc:
            parser.error(str(exc))
        if not IMAGE_REF.fullmatch(item["ref"]):
            parser.error("the listing has no valid ref")
        if args.command == "check":
            print(json.dumps(item, ensure_ascii=False, indent=2))
            return 0
        out = apply(args.repo.resolve(), item, json.loads(args.probe.read_text(encoding="utf-8")),
                    args.max_compressed_gib)
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
