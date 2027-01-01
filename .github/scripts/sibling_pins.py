#!/usr/bin/env python3
"""Move the built-in installer pin of a sibling image to its newest image.

Usage: sibling_pins.py [--root DIR] [--out FILE]

helper/internal/catalog/siblings.go and iso-builder/app/public/siblings.js pin
one installer image by digest. This script reads the newest dated tag from
GHCR, checks the image and, when its digest is not the pinned one, rewrites
both files. Standard library and the cosign command only.

Checks, also on an image that is pinned already:
- cosign verifies the signature and the receipt attestation against the policy
  that the app enforces (helper/internal/engine/signers.go), and then again
  against the exact tunaOS commit that the receipt names.
- The attested receipt is the one the manifest names, is for this cell and
  repository, and every stage in it passed.
- The config blob has the digest that the manifest names, and its size and
  sha256 are those of the medium that the receipt qualified.
A failed check is an error, never "nothing to do".

--out gets {"changed": bool, ...} as JSON for the workflow sibling-pins.yml.
"""
from __future__ import annotations

import argparse
import base64
import datetime as dt
import hashlib
import json
import re
import subprocess
import sys
import urllib.request
from pathlib import Path

GO = "helper/internal/catalog/siblings.go"
JS = "iso-builder/app/public/siblings.js"
SIGNERS = "helper/internal/engine/signers.go"
# Sibling repository in tuna-os -> its cell.
SIBLINGS = {"ohio": "ohio:tuna"}
ISSUER = "https://token.actions.githubusercontent.com"
IDENTITY = r"https://github\.com/tuna-os/tunaOS/\.github/workflows/image-installer\.yml@[0-9a-f]{40}"
RECEIPT = "org.tunaos.installer.receipt-sha256"
PREDICATE = "https://tunaos.dev/installer/receipt/v1"
MANIFEST = "application/vnd.oci.image.manifest.v1+json"
# The pinned fields, by their Go names.
FIELDS = ("ManifestDigest", "SHA256", "SizeBytes", "ReceiptDigest", "CosignIdentity", "CompressedSize")


class PinError(Exception):
    pass


def need(ok, message):
    if not ok:
        raise PinError(message)


def digest_of(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


class _DropAuth(urllib.request.HTTPRedirectHandler):
    """GHCR redirects a blob to another host, which must not get the token."""

    def redirect_request(self, *args):
        request = super().redirect_request(*args)
        if request is not None:
            request.headers.pop("Authorization", None)
        return request


class Registry:
    def __init__(self, name: str):
        self.name = name  # such as tuna-os/ohio-installer
        self.opener = urllib.request.build_opener(_DropAuth)
        self.token = ""
        self.token = json.loads(self._get(f"https://ghcr.io/token?scope=repository:{name}:pull"))["token"]

    def _get(self, url: str) -> bytes:
        headers = {"Accept": MANIFEST}
        if self.token:
            headers["Authorization"] = "Bearer " + self.token
        with self.opener.open(urllib.request.Request(url, headers=headers), timeout=60) as response:
            return response.read()

    def tags(self) -> list[str]:
        # One page holds 1000 tags; retention keeps five images.
        return json.loads(self._get(f"https://ghcr.io/v2/{self.name}/tags/list?n=1000"))["tags"]

    def manifest(self, ref: str) -> bytes:
        return self._get(f"https://ghcr.io/v2/{self.name}/manifests/{ref}")

    def blob(self, digest: str) -> bytes:
        return self._get(f"https://ghcr.io/v2/{self.name}/blobs/{digest}")


def cosign(*args: str) -> str:
    done = subprocess.run(["cosign", *args], stdout=subprocess.PIPE, text=True, check=False)
    need(done.returncode == 0, f"cosign {args[0]} failed (exit {done.returncode})")
    return done.stdout


def source_ref(root: Path, sibling: str) -> str:
    """The branch whose runs may sign, from the policy the app enforces."""
    found = re.findall(rf'"ghcr\.io/tuna-os/{sibling}-installer":\s*siblingSigner\("{sibling}", "([^"]+)"\)',
                       (root / SIGNERS).read_text())
    need(len(found) == 1, f"{SIGNERS} has no single signer for {sibling}")
    return found[0]


def newest_tag(tags: list[str], cell: str) -> str:
    dated = [t for t in tags if re.fullmatch(re.escape(cell.replace(":", "-")) + r"-\d{8}", t)]
    need(dated, f"no dated tag for {cell}")
    return max(dated)


def pinned(go: str, sibling: str) -> dict:
    """Tag, run and pinned values of the sibling in siblings.go."""
    head = list(re.finditer(rf"// {sibling}-installer:([a-z0-9-]+-\d{{8}}), image-installer run (\d+)\.", go))
    need(len(head) == 1, f"{GO}: no single pin comment for {sibling}")
    rest = go[head[0].end():]
    values = {"tag": head[0][1], "run": head[0][2], "comment": head[0][0]}
    for field in FIELDS:
        match = re.search(rf'\b{field}:\s+"?([^",\n]+)"?,', rest)
        need(match, f"{GO}: no {field} for {sibling}")
        values[field] = match[1]
    return values


def attested_receipt(output: str, receipt_digest: str) -> dict:
    """The receipt with receipt_digest, from what cosign verified."""
    for line in output.splitlines():
        if not line.startswith("{"):
            continue
        payload = json.loads(line).get("payload")
        if not payload:
            continue
        statement = json.loads(base64.b64decode(payload))
        predicate = statement.get("predicate", {})
        if statement.get("predicateType") == PREDICATE and predicate.get("receiptDigest") == receipt_digest:
            return predicate["receipt"]
    raise PinError(f"no attested receipt {receipt_digest}")


def check_image(registry, run_cosign, sibling: str, cell: str, tag: str, raw: bytes, ref_branch: str) -> dict:
    """The pin values of the manifest raw, after every check."""
    digest = digest_of(raw)
    manifest = json.loads(raw)
    image = f"ghcr.io/{registry.name}@{digest}"
    receipt_digest = manifest.get("annotations", {}).get(RECEIPT, "")
    need(re.fullmatch(r"sha256:[0-9a-f]{64}", receipt_digest), f"{image} names no receipt")

    source = ["--certificate-oidc-issuer", ISSUER,
              "--certificate-github-workflow-repository", f"tuna-os/{sibling}",
              "--certificate-github-workflow-ref", ref_branch]
    policy = ["--certificate-identity-regexp", f"^{IDENTITY}$", *source]
    receipt = attested_receipt(run_cosign("verify-attestation", "--type", PREDICATE, *policy, image), receipt_digest)
    run = receipt["run"]
    identity = "https://github.com/" + run["workflow"]
    need(re.fullmatch(IDENTITY, identity), f"the receipt names the workflow {run['workflow']!r}")
    exact = ["--certificate-identity", identity, *source]
    run_cosign("verify", *exact, image)
    run_cosign("verify-attestation", "--type", PREDICATE, *exact, image)

    need(receipt["cell"] == cell, f"the receipt is for {receipt['cell']!r}, not {cell}")
    need(run["repository"] == f"tuna-os/{sibling}", f"the receipt is from {run['repository']!r}")
    need(re.fullmatch(r"\d+", run["id"]), "the receipt names no run")
    need(set(receipt["lanes"]) == {"cdrom", "usb"}, f"the receipt has the boot lanes {sorted(receipt['lanes'])}")
    for lane, stages in receipt["lanes"].items():
        bad = [s["id"] for s in stages if s["status"] != "pass"]
        need(stages and not bad, f"lane {lane} did not pass: {bad}")

    config_raw = registry.blob(manifest["config"]["digest"])
    need(digest_of(config_raw) == manifest["config"]["digest"], "the config blob has another digest")
    config = json.loads(config_raw)
    medium = receipt["medium"]
    need((config["sha256"], config["totalSize"]) == (medium["sha256"], medium["size"]),
         "the image is not the medium that the receipt qualified")
    return {
        "tag": tag, "run": run["id"],
        "ManifestDigest": digest, "SHA256": config["sha256"], "SizeBytes": str(config["totalSize"]),
        "ReceiptDigest": receipt_digest, "CosignIdentity": identity,
        "CompressedSize": str(sum({x["digest"]: x["size"] for x in manifest["layers"]}.values())),
    }


def rewrite(go: str, js: str, sibling: str, old: dict, new: dict) -> tuple[str, str]:
    day = dt.datetime.strptime(new["tag"][-8:], "%Y%m%d")
    at = go.index(old["comment"])
    before, block = go[:at], go[at:]
    # Up to the next sibling's pin comment.
    following = re.search(r"\n\t\t// [a-z0-9-]+-installer:", block[1:])
    after = ""
    if following:
        cut = following.start() + 1
        block, after = block[:cut], block[cut:]
    block = block.replace(old["comment"], f"// {sibling}-installer:{new['tag']}, image-installer run {new['run']}.")
    block, notes = re.subn(r"\b\d{1,2} [A-Z][a-z]+ \d{4}\b", f"{day.day} {day:%B %Y}", block)
    need(notes == 1, f"{GO}: {notes} dates for {sibling}, expected the one in its TestNote")
    for field in FIELDS:
        need(old[field] in block and old[field] in js, f"{field} {old[field]} is not in both files")
        block = block.replace(old[field], new[field])
        js = js.replace(old[field], new[field])
    return before + block + after, js


def update(root: Path, sibling: str, registry, run_cosign) -> dict:
    cell = SIBLINGS[sibling]
    go, js = (root / GO).read_text(), (root / JS).read_text()
    old = pinned(go, sibling)
    tag = newest_tag(registry.tags(), cell)
    raw = registry.manifest(tag)
    need(tag >= old["tag"], f"the newest tag {tag} is older than the pinned {old['tag']}")
    new = check_image(registry, run_cosign, sibling, cell, tag, raw, source_ref(root, sibling))
    if new["ManifestDigest"] == old["ManifestDigest"]:
        wrong = [f for f in FIELDS if new[f] != old[f]]
        need(not wrong, f"the pin of {tag} has wrong values: {wrong}")
        return {"changed": False, "sibling": sibling, **new}
    go, js = rewrite(go, js, sibling, old, new)
    (root / GO).write_text(go)
    (root / JS).write_text(js)
    return {"changed": True, "sibling": sibling, "old": old, **new}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    try:
        # One sibling has a pin. With a second one, return a list here.
        (sibling,) = SIBLINGS
        result = update(args.root, sibling, Registry(f"tuna-os/{sibling}-installer"), cosign)
    except PinError as error:
        print(f"::error::{error}")
        return 1
    text = json.dumps(result, indent=2)
    print(text)
    if args.out:
        args.out.write_text(text + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
