#!/usr/bin/env python3
"""A stand-in for tunaos-media-helper that speaks protocol v1 (helper/PROTOCOL.md).

Used by the unit tests and by `tunaos-media-writer --fake-helper PATH` for the
UI smoke run. It never touches a real disk: its drives are regular files in
$FAKE_HELPER_DIR, and `write --fd N` writes to whatever file the caller opened.

Environment:
  FAKE_HELPER_DIR        where fake drive images live (default: $TMPDIR/tunaos-fake-helper-<uid>)
  FAKE_HELPER_DRIVES     JSON file with a `drives` list replacing the default one stick
  FAKE_HELPER_FAIL       "<subcommand>:<error kind>", e.g. "build:network" or "check-image:signature"
  FAKE_HELPER_DELAY      seconds between progress events (default 0.02)
  FAKE_HELPER_ISO_BYTES  size of the fake ISO (default 2 MiB)
  FAKE_HELPER_BUILD_SIGNER  the repository that build --bootables/--image reports as the signer
                            ("none": build --image reports no signature)
  FAKE_HELPER_DIGEST     the platform digest that --image finds (a moved tag)
  FAKE_HELPER_MOVES      JSON file with the `moves` list replacing the default one
  FAKE_HELPER_MOVES_GATE  `moves` answers only once this file exists
"""

import argparse
import hashlib
import json
import os
import signal
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
CHUNK = 256 * 1024

_events_path = None


def write(obj):
    line = json.dumps(obj) + "\n"
    if _events_path:
        with open(_events_path, "a", encoding="utf-8") as fh:
            fh.write(line)
    else:
        sys.stdout.write(line)
        sys.stdout.flush()


def emit(event, **fields):
    write({"event": event, **fields})


def log(message):
    print(f"fake-helper: {message}", file=sys.stderr, flush=True)


def fail(kind, message, code=1):
    emit("error", kind=kind, message=message)
    sys.exit(code)


class Cancelled(BaseException):
    """The app asked to stop."""


def on_term(_signum, _frame):
    # Not emit(): the signal can arrive inside a write to the same stream,
    # and Python refuses a second one there. main() reports it instead.
    raise Cancelled


def delay():
    time.sleep(float(os.environ.get("FAKE_HELPER_DELAY", "0.02")))


def maybe_fail(subcommand, at):
    """Fail as FAKE_HELPER_FAIL says once `at` is true; an image mismatch
    fails at the first call, before anything is downloaded."""
    spec = os.environ.get("FAKE_HELPER_FAIL", "")
    kind = spec.split(":", 1)[1] if spec.startswith(subcommand + ":") else ""
    if not kind or not (at or kind == "image-mismatch"):
        return
    messages = {
        "network": "Could not reach ghcr.io. Check your internet connection.",
        "storage": "This needs about 26 GB free in ~/.cache/tunaos-media-writer; there is 14 GB.",
        "verify-mismatch": "What was read back from the USB stick does not match the ISO.",
        "device-changed": "The USB stick changed since it was selected.",
        "image-mismatch": "The published installer does not fit this system yet.",
        "signature": "someone/else did not sign this image on its main branch. The app does not build it.",
    }
    extra = {}
    if kind == "storage":
        extra = {"requiredBytes": 26_000_000_000, "availableBytes": 14_200_000_000,
                 "path": os.path.join(fake_dir(), "cache")}
    emit("error", kind=kind, message=messages.get(kind, "The engine failed."), **extra)
    sys.exit(1)


def fake_dir():
    path = os.environ.get("FAKE_HELPER_DIR") or os.path.join(tempfile.gettempdir(), f"tunaos-fake-helper-{os.getuid()}")
    os.makedirs(path, exist_ok=True)
    return path


def stick_mount():
    """A stand-in for the stick's mounted volume, with a user's files on it."""
    mount = os.path.join(fake_dir(), "media", "KINGSTON")
    os.makedirs(os.path.join(mount, "Photos 2019"), exist_ok=True)
    os.makedirs(os.path.join(mount, "System Volume Information"), exist_ok=True)
    with open(os.path.join(mount, "Resume-final.docx"), "a", encoding="utf-8"):
        pass
    return mount


def drives():
    override = os.environ.get("FAKE_HELPER_DRIVES")
    if override:
        with open(override, encoding="utf-8") as fh:
            return json.load(fh)["drives"]
    return [
        {
            "id": "fake:usb-SanDisk_Ultra_4C530001",
            "path": os.path.join(fake_dir(), "sandisk-ultra.img"),
            "name": "SanDisk Ultra",
            "sizeBytes": 32015679488,
            "bus": "usb",
            "removable": True,
            "mounted": [stick_mount()],
            "systemDisk": False,
        }
    ]


def cmd_version(_args):
    emit("version", helper="0.0.0-fake", engine="fake", protocol=1)


# TunaOS images that the helper's catalog has and does not offer.
UNOFFERED = [{"image": "ghcr.io/tuna-os/wolffish:tuna", "platform": p} for p in ("linux/amd64", "linux/arm64")]


def read_catalog():
    path = os.environ.get("FAKE_HELPER_CATALOG") or os.path.join(HERE, "fixtures", "catalog.json")
    with open(path, encoding="utf-8") as fh:
        return {"unoffered": UNOFFERED, **json.load(fh)}


def tunaos_images():
    """What `build --bootables` and `build --image` refuse: an image of the catalog."""
    catalog = read_catalog()
    images = {t["image"] for t in catalog["targets"]} | {u["image"] for u in catalog["unoffered"]}
    for held in catalog.get("withheld", []):
        variant, flavor, _platform = held["id"].split(":")
        images.add(f"ghcr.io/tuna-os/{variant}:{flavor}")
    return images


def cmd_catalog(_args):
    catalog = read_catalog()
    maybe_fail("catalog", True)
    emit("log", level="warn", message="Using the catalog bundled with the helper (offline).")
    write(catalog)


FAKE_MOVES = [{"id": "aurora", "listed": {"displayName": "Aurora", "logo": "", "logoDark": "", "color": "#9141ac",
                                          "signer": "ublue-os/aurora", "architectures": ["amd64"], "preview": True}}]


def cmd_moves(_args):
    gate = os.environ.get("FAKE_HELPER_MOVES_GATE")
    while gate and not os.path.exists(gate):
        time.sleep(0.02)
    maybe_fail("moves", True)
    override = os.environ.get("FAKE_HELPER_MOVES")
    if not override:
        emit("moves", moves=FAKE_MOVES)
        return
    with open(override, encoding="utf-8") as fh:
        text = fh.read()
    try:
        emit("moves", **json.loads(text))
    except json.JSONDecodeError:
        sys.stdout.write(text + "\n")


def cmd_drives(_args):
    maybe_fail("drives", True)
    emit("drives", drives=drives())


def listing(listing_id, name, variant="", desktop="gnome", family="fake", **more):
    """An item of the `listings` event."""
    return {"listing": listing_id, "name": name, "variant": variant,
            "displayName": f"{name} {variant}".strip(), "summary": f"{name}, a desktop for tests.",
            "variantNote": "", "desktop": desktop, "desktopName": {"gnome": "GNOME", "kde": "KDE Plasma"}.get(desktop, ""),
            "base": "Fedora", "family": family, "familyName": f"{family.title()} Project",
            "familySummary": "Desktops of the fake catalog.", "experimental": False, "recommended": False,
            "logo": "", "logoDark": "", "color": "", "architectures": ["amd64", "arm64"], **more}


FAKE_CATALOG = [
    listing("fake/known-os", "Fake OS", recommended=True, color="#2f9e8f"),
    listing("fake/known-os-kde", "Fake OS", "KDE", "kde", variantNote="For people who know KDE."),
    listing("fake/other-os", "Other OS", desktop="kde", family="other", experimental=True, color="#8a2be2"),
    listing("fake/pc-os", "PC Only OS", family="other", architectures=["amd64"]),
    listing("fake/arm-os", "ARM Only OS", family="other", architectures=["arm64"]),
    listing("fake/server-os", "Server OS", desktop="none", family="other"),
    listing("tuna-os/yellowfin-gnome", "Yellowfin", family="tunaos", architectures=["amd64"]),
]

# Bootables listings the fake catalog has; any other listing is unknown.
FAKE_LISTINGS = {item["listing"]: item["displayName"] for item in FAKE_CATALOG}
FAKE_LISTINGS.update({"tuna-os/wahoo-gnome": "Wahoo", "tuna-os/wolffish-tuna": "Wolffish Tuna"})

# The image of a TunaOS listing; any other is ghcr.io/OWNER/ID:latest.
TUNAOS_LISTINGS = {"tuna-os/yellowfin-gnome": "ghcr.io/tuna-os/yellowfin:gnome",
                   "tuna-os/wahoo-gnome": "ghcr.io/tuna-os/wahoo:gnome",
                   "tuna-os/wolffish-tuna": "ghcr.io/tuna-os/wolffish:tuna"}


def listing_image(listing):
    return TUNAOS_LISTINGS.get(listing, f"ghcr.io/{listing}:latest")


def cmd_listings(_args):
    delay()
    maybe_fail("listings", True)
    emit("listings", listings=FAKE_CATALOG)


def adds_installer(platform):
    """The helper adds the TunaOS installer for Intel and AMD, not for ARM."""
    return platform != "linux/arm64"


def bootables(listing, signer="", platform=None):
    """The `bootables` and `signature` events of `--bootables`, or the
    refusal of an unknown listing."""
    if listing not in FAKE_LISTINGS:
        emit("error", kind="usage", message=f"Bootables has no listing {listing}.", reason="unknown", listing=listing)
        sys.exit(2)
    image = listing_image(listing)
    digest = "sha256:" + hashlib.sha256(listing.encode()).hexdigest()
    emit("bootables", listing=listing, name=FAKE_LISTINGS[listing], variant="", displayName=FAKE_LISTINGS[listing],
         image=image, digest=digest, installer=adds_installer(platform))
    maybe_fail("check-image", True)
    signer = signer or listing
    emit("signature", image=image, signedBy=signer, signedByUrl=f"https://github.com/{signer}", branch="main",
         method="keyless", signedDigest=digest, platformDigest=digest, installer=adds_installer(platform))


# Custom images and the repository that signed each one (None: unsigned).
FAKE_IMAGES = {"ghcr.io/fake/own-os": "fake/own-os", "quay.io/fake/own-os": "fake/own-os",
               "ghcr.io/fake/images/own-os": "fake/own-os", "ghcr.io/fake/unsigned-os": None}


def custom_image(image, spec, signer="", platform=None):
    """The `signature` event of `--image --signed-by`, or the refusal of an
    image that the named repository did not sign."""
    name, _, tag = image.partition(":")
    if name not in FAKE_IMAGES:
        fail("usage", "This image was not found. Check the name, and that the image is public.")
    named, _, branch = spec.partition("@")
    signed_by = FAKE_IMAGES[name]
    fields = {"signedBy": named, "signedByUrl": f"https://github.com/{named}", "branch": branch or "main",
              "method": "keyless"}
    if signed_by is None or signed_by.lower() != named.lower():
        reason = "unsigned" if signed_by is None else "other-signer"
        emit("error", kind="signature", message=f"{reason}: {named} did not sign this image.", reason=reason, **fields)
        sys.exit(1)
    if signer == "none":
        return
    digest = os.environ.get("FAKE_HELPER_DIGEST") or "sha256:" + hashlib.sha256(name.encode()).hexdigest()
    fields["signedBy"] = signer or named
    emit("signature", image=f"{name}:{tag or 'latest'}", signedDigest=digest, platformDigest=digest,
         installer=adds_installer(platform), **fields)


FAKE_SYSTEMS = [
    {"id": "fake-core", "name": "Fake Core Desktop", "summary": "A sealed desktop for tests.", "desktop": "gnome",
     "base": "Debian", "experimental": True, "note": "Its installer is plain text.",
     "from": "github.com/fake/core", "file": "fake-core.iso", "bytes": 2_200_000_000},
    {"id": "large-os", "name": "Large OS", "summary": "Too much for most sticks.", "desktop": "kde", "base": "Arch Linux",
     "experimental": False, "note": "", "from": "get.large.example", "file": "large.iso", "bytes": 64_000_000_000},
]


def cmd_systems(_args):
    delay()
    maybe_fail("systems", True)
    emit("systems", systems=FAKE_SYSTEMS)


def cmd_system(args):
    system = next((s for s in FAKE_SYSTEMS if s["id"] == args.id), None)
    if system is None:
        emit("error", kind="usage", message=f"Bootables has no listing {args.id}.", reason="unknown", listing=args.id)
        sys.exit(2)
    emit("system", **system)
    if not args.out:
        return
    log(f"downloading {args.id} -> {args.out}")
    size = int(os.environ.get("FAKE_HELPER_ISO_BYTES", str(2 * 1024 * 1024)))
    total = 40 * CHUNK
    for current in range(0, total + 1, 4 * CHUNK):
        emit("progress", phase="download", current=current, total=total, unit="bytes", message="Downloading the installer")
        maybe_fail("system", current >= total // 2)
        delay()
    data = bytearray(size)
    data[510:512] = b"\x55\xaa"
    with open(args.out, "wb") as fh:
        fh.write(data)
    emit("done", path=os.path.abspath(args.out), bytes=size, sha256=hashlib.sha256(data).hexdigest(), verified=True)


def cmd_check_image(args):
    if bool(args.bootables) == bool(args.image) or bool(args.image) != bool(args.signed_by):
        fail("usage", "the fake check-image takes --bootables, or --image with --signed-by", 2)
    log(f"checking {args.bootables or args.image}")
    delay()
    if args.image:
        custom_image(args.image, args.signed_by, platform=args.platform)
    else:
        bootables(args.bootables, platform=args.platform)


def cmd_build(args):
    if sum(map(bool, (args.target, args.request, args.bootables, args.image))) != 1:
        fail("usage", "build needs --target, --request, --bootables or --image", 2)
    if bool(args.image) != bool(args.signed_by):
        fail("usage", "--image and --signed-by go together", 2)
    if args.image:
        custom_image(args.image, args.signed_by, os.environ.get("FAKE_HELPER_BUILD_SIGNER", ""), args.platform)
    if args.bootables:
        bootables(args.bootables, os.environ.get("FAKE_HELPER_BUILD_SIGNER", ""), args.platform)
        if listing_image(args.bootables) in tunaos_images():
            fail("usage", f"{listing_image(args.bootables)} is a TunaOS image. Choose it from the list of images instead.", 2)
    size = int(os.environ.get("FAKE_HELPER_ISO_BYTES", str(2 * 1024 * 1024)))
    log(f"building {args.target or args.request or args.bootables or args.image} -> {args.out}")
    # Forward compatibility: unknown events and stray lines must be ignored.
    emit("future-event", detail="ignored by protocol v1 GUIs")
    print("not json", flush=True)
    maybe_fail("build", False)  # an image mismatch is found before the download
    total = 40 * CHUNK
    for current in range(0, total + 1, 4 * CHUNK):
        emit("progress", phase="download", current=current, total=total, unit="bytes", message="Downloading")
        maybe_fail("build", current >= total // 2)
        delay()
    for phase, steps, unit in (("unpack", 6, "layers"), ("overlay", 3, "steps"), ("erofs", 5, "steps"),
                               ("esp", 2, "steps"), ("iso", 4, "steps")):
        for step in range(1, steps + 1):
            emit("progress", phase=phase, current=step, total=steps, unit=unit, message=f"{phase} {step}/{steps}")
            delay()
    data = bytearray(size)
    data[32769:32774] = b"CD001"
    with open(args.out, "wb") as fh:
        fh.write(data)
    emit("done", path=os.path.abspath(args.out), bytes=size, sha256=hashlib.sha256(data).hexdigest())

def cmd_medium(args):
    if not args.cell:
        fail("usage", "medium needs --cell and --out", 2)
    size = int(os.environ.get("FAKE_HELPER_ISO_BYTES", str(2 * 1024 * 1024)))
    log(f"fetching {args.cell} -> {args.out}")
    total = 4 * CHUNK
    for current in range(0, total + 1, 4 * CHUNK):
        emit("progress", phase="download", current=current, total=total, unit="bytes", message="Fetching")
        maybe_fail("medium", current >= total // 2)
        delay()
    data = bytearray(size)
    data[32769:32774] = b"CD001"
    with open(args.out, "wb") as fh:
        fh.write(data)
    manifest = "sha256:" + hashlib.sha256(b"MANIFEST" + data).hexdigest()
    emit("done", path=os.path.abspath(args.out), bytes=size, sha256=hashlib.sha256(data).hexdigest(),
         manifest=manifest, verified=True)


def cmd_write(args):
    drive = next((d for d in drives() if d["id"] == args.device or d["path"] == args.device), None)
    if drive is None:
        fail("device-changed", "The USB stick changed since it was selected.")
    with open(args.iso, "rb") as fh:
        iso = fh.read()
    if args.fd is not None:
        target = os.fdopen(args.fd, "r+b", buffering=0)
    else:
        target = open(drive["path"], "r+b" if os.path.exists(drive["path"]) else "w+b", buffering=0)
    log(f"writing {len(iso)} bytes to {'fd %d' % args.fd if args.fd is not None else drive['path']}")
    with target:
        for offset in range(0, len(iso), CHUNK):
            target.seek(offset)
            target.write(iso[offset:offset + CHUNK])
            emit("progress", phase="write", current=offset + CHUNK, total=len(iso), unit="bytes", message="Writing")
            maybe_fail("write", offset >= len(iso) // 2)
            delay()
        os.fsync(target.fileno())
        verified = False
        if not args.no_verify:
            digest = hashlib.sha256()
            for offset in range(0, len(iso), CHUNK):
                target.seek(offset)
                digest.update(target.read(min(CHUNK, len(iso) - offset)))
                emit("progress", phase="verify", current=offset + CHUNK, total=len(iso), unit="bytes", message="Verifying")
                delay()
            if digest.hexdigest() != hashlib.sha256(iso).hexdigest():
                fail("verify-mismatch", "What was read back from the USB stick does not match the ISO.")
            verified = True
    emit("done", device=drive["path"], bytes=len(iso), verified=verified)


def main():
    global _events_path
    signal.signal(signal.SIGTERM, on_term)
    signal.signal(signal.SIGINT, on_term)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--events")
    common.add_argument("--cancel-file")
    parser = argparse.ArgumentParser(prog="fake-helper", parents=[common])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("version", parents=[common])
    p = sub.add_parser("catalog", parents=[common])
    p.add_argument("--base-url")
    sub.add_parser("moves", parents=[common])
    p = sub.add_parser("drives", parents=[common])
    p.add_argument("--exclude")
    p = sub.add_parser("build", parents=[common])
    p.add_argument("--target")
    p.add_argument("--request")
    p.add_argument("--bootables")
    p.add_argument("--image")
    p.add_argument("--signed-by")
    p.add_argument("--out", required=True)
    p.add_argument("--workdir")
    p.add_argument("--flatpaks")
    p.add_argument("--platform")
    p = sub.add_parser("check-image", parents=[common])
    p.add_argument("--bootables")
    p.add_argument("--image")
    p.add_argument("--signed-by")
    p.add_argument("--platform")
    p = sub.add_parser("listings", parents=[common])
    p.add_argument("--all-platforms", action="store_true")
    sub.add_parser("systems", parents=[common])
    p = sub.add_parser("system", parents=[common])
    p.add_argument("--id")
    p.add_argument("--out")
    p = sub.add_parser("medium", parents=[common])
    p.add_argument("--cell")
    p.add_argument("--out", required=True)
    p.add_argument("--resume", action="store_true")
    p.add_argument("--layout-name")
    p = sub.add_parser("write", parents=[common])
    p.add_argument("--iso", required=True)
    p.add_argument("--device", required=True)
    p.add_argument("--fd", type=int)
    p.add_argument("--no-verify", action="store_true")
    try:
        args = parser.parse_args()
    except SystemExit:
        emit("error", kind="usage", message="Invalid arguments.")
        sys.exit(2)
    _events_path = args.events
    {"version": cmd_version, "catalog": cmd_catalog, "drives": cmd_drives, "build": cmd_build,
     "medium": cmd_medium, "write": cmd_write, "check-image": cmd_check_image,
     "systems": cmd_systems, "listings": cmd_listings, "system": cmd_system, "moves": cmd_moves}[args.command](args)


if __name__ == "__main__":
    try:
        main()
    except Cancelled:
        fail("cancelled", "Cancelled.", code=130)
