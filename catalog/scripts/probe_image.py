#!/usr/bin/env python3
"""Probe a bootc image for what the Windows migrate path needs to know.

    probe_image.py IMAGEREF [--arch amd64] [--all-layers]

Prints one JSON object on stdout:

    {"imageRef", "digest", "arch", "bootc", "backend", "backendEvidence",
     "bootloader", "kernelPath", "signers", "certs", "mokEnroll", "offerable",
     "reason", "compressedSize", "uncompressedSize", "minDiskGiB",
     "firstBootReboot", "migrationTools"}

- `backend` and `bootloader`: decided like the Windows deployer's own probe
  (deploy.sh, "backend probe"): a bootupd GRUB payload is ostree + grub2;
  composefs enabled in prepare-root.conf, or systemd-boot, is composefs +
  systemd-boot. `backendEvidence` says which file decided it.

- `signers`: subjects of the certificates in the kernel's Authenticode
  signature (empty when the kernel is unsigned).
- `certs`: the MOK certificates the Windows deployer can harvest
  (windows/payload/deployer/deploy.sh: /usr/share/ublue-os/sb_pubkey.der,
  /etc/pki/akmods/certs/*.der, /usr/share/ublue-os/certs/*.der), path -> subject.
- `mokEnroll`: the catalog value, "universalblue" or null.
- `offerable`: false when the deployer cannot boot the image under Secure Boot
  (unsigned kernel, unknown signer, or a key it cannot enroll). `reason` says
  why in one sentence.
- `compressedSize`: the sum of the layer sizes in the manifest, in bytes.
- `uncompressedSize`: the sum of the sizes of the regular files in every
  layer, in bytes, or null when the probe did not read every layer. Only
  `--all-layers` reads every layer of an annotated image. A file that a later
  layer replaces counts twice, so the number errs high.
- `minDiskGiB`: the catalog value derived from `uncompressedSize` by
  `min_disk_gib` (catalog/README.md, section "Disk size"), or null.
- `firstBootReboot`: enabled units, found in the layers that were read, that
  reboot on first boot to apply kernel arguments. After a move from Windows
  that reboot comes back in Windows (the Phase-2 one-shot boot is spent).
- `migrationTools`: {"flatpak", "cups"}, each true, false or null (unknown).
  The Windows E2E's migration checks need both (windows/tests/e2e/
  migration-check.py: apps-flatpak-install, printers). True: a layer's
  package annotation names it, or a layer that was read holds the command.
  False: the probe read every layer, or the layers carry package
  annotations, and neither shows it. Null: the probe cannot tell.

Exit 0 when the probe finished (offerable or not); exit 2, with
{"imageRef", "error"} on stdout, when the image could not be read. The probe
downloads only the layers that can hold the kernel or a MOK certificate when
the layers are annotated (chunkah `org.chunkah.component`, rpm-ostree
`ostree.components`); otherwise it streams every layer. Nothing is written to
disk. Needs `openssl`, and for zstd layers Python 3.14+ or the `zstd` command.

The CLI and the output keys are a contract: a nightly workflow calls this
script. Add keys; do not rename or remove them.
"""
from __future__ import annotations

import argparse
import fnmatch
import json
import math
import re
import shutil
import struct
import subprocess
import sys
import tarfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

USER_AGENT = "escape-hatch-catalog-probe"
MANIFEST_TYPES = ", ".join((
    "application/vnd.oci.image.index.v1+json",
    "application/vnd.docker.distribution.manifest.list.v2+json",
    "application/vnd.oci.image.manifest.v1+json",
    "application/vnd.docker.distribution.manifest.v2+json",
))

# The only password the Windows deployer uses (deploy.sh, queue_mok_enrollment).
UNIVERSALBLUE = "universalblue"
# Certificates the deployer harvests and queues for enrollment.
MOK_CERT_GLOBS = (
    "usr/share/ublue-os/sb_pubkey.der",
    "etc/pki/akmods/certs/*.der",
    "usr/share/ublue-os/certs/*.der",
)
KERNEL_GLOB = "usr/lib/modules/*/vmlinuz"

# Kernel signers that shim trusts through the Microsoft UEFI CA: no MOK needed.
SHIM_TRUSTED_SIGNERS = (
    re.compile(r"Fedora Secure Boot Signer"),
    re.compile(r"Red Hat Secure Boot"),
    re.compile(r"CentOS Secure Boot"),
    re.compile(r"AlmaLinux"),
    re.compile(r"Rocky Linux Secure Boot"),
    re.compile(r"Debian Secure Boot"),
    re.compile(r"Canonical Ltd\. Secure Boot"),
    re.compile(r"SUSE Linux Enterprise Secure Boot|openSUSE Secure Boot"),
)
UBLUE_SIGNER = re.compile(r"O ?= ?Universal Blue\b")

# Units that reboot the computer on the first boot to apply kernel arguments.
# Bazzite and Razorfin enable bazzite-hardware-setup.service: after a move
# from Windows the reboot comes back in Windows, because the Phase-2 one-shot
# boot entry is spent. The unit's enable link is in a layer the probe reads
# anyway (chunkah "unclaimed").
REBOOT_UNITS = ("bazzite-hardware-setup.service",)
ENABLED_UNIT = re.compile(r"(?:etc|usr/lib)/systemd/system/[^/]+\.wants/([^/]+)")

# Commands the Windows E2E's migration checks run in the installed image, the
# package names (rpm-ostree or chunkah, last path part) that ship them, and
# the files that show them in a layer.
MIGRATION_TOOLS = {
    "flatpak": ({"flatpak"}, {"usr/bin/flatpak"}),
    "cups": ({"cups", "cups-client"}, {"usr/bin/lpstat"}),
}

# wootc's reviewed boot stacks (windows/app/catalog_sync.py SUPPORTED_STACKS).
STACKS = {"ostree": "grub2", "composefs": "systemd-boot"}


# --- PE / Authenticode -------------------------------------------------------

def pe_signature(data: bytes) -> bytes | None:
    """The PKCS#7 blob of a PE file's Authenticode signature, or None when the
    file is a PE without a signature. Raises ValueError when it is not a PE."""
    if len(data) < 0x40 or data[:2] != b"MZ":
        raise ValueError("the kernel is not a PE file (no MZ header)")
    pe = struct.unpack_from("<I", data, 0x3C)[0]
    if data[pe:pe + 4] != b"PE\0\0":
        raise ValueError("the kernel is not a PE file (no PE header)")
    opt = pe + 24
    magic = struct.unpack_from("<H", data, opt)[0]
    if magic not in (0x10B, 0x20B):
        raise ValueError(f"unknown PE optional header magic {magic:#x}")
    directories = opt + (96 if magic == 0x10B else 112)
    count = struct.unpack_from("<I", data, directories - 4)[0]
    if count <= 4:
        return None
    offset, size = struct.unpack_from("<II", data, directories + 4 * 8)
    if not offset or not size:
        return None
    if offset + 8 > len(data):
        raise ValueError("the PE security directory points past the end of the file")
    length, _revision, cert_type = struct.unpack_from("<IHH", data, offset)
    if cert_type != 0x0002:  # WIN_CERT_TYPE_PKCS_SIGNED_DATA
        raise ValueError(f"unsupported WIN_CERTIFICATE type {cert_type:#x}")
    return data[offset + 8:offset + length]


def pkcs7_subjects(blob: bytes) -> list[str]:
    """Subjects of the certificates a DER PKCS#7 blob carries (openssl)."""
    out = subprocess.run(["openssl", "pkcs7", "-inform", "DER", "-print_certs", "-noout"],
                         input=blob, capture_output=True, check=True).stdout.decode()
    return [line.split("=", 1)[1].strip() for line in out.splitlines() if line.startswith("subject=")]


def cert_subject(der: bytes) -> str:
    out = subprocess.run(["openssl", "x509", "-inform", "DER", "-noout", "-subject"],
                         input=der, capture_output=True, check=True).stdout.decode().strip()
    return out.split("=", 1)[1].strip() if out.startswith("subject=") else out


# --- the decision ------------------------------------------------------------

def decide(signers: list[str] | None, certs: dict[str, str]) -> tuple[str | None, bool, str]:
    """(mokEnroll, offerable, reason) from the kernel signers and the MOK certs
    the image ships. `signers` is None when no kernel was found."""
    ublue_cert = any(UBLUE_SIGNER.search(subject) for subject in certs.values())
    if signers is None:
        return None, False, "no kernel found at /usr/lib/modules/*/vmlinuz"
    if not signers:
        return None, False, "the kernel is not signed; Secure Boot refuses it"
    if any(UBLUE_SIGNER.search(s) for s in signers):
        if ublue_cert:
            return UNIVERSALBLUE, True, "the Universal Blue key signs the kernel, and the image ships that key for enrollment"
        return None, False, "the Universal Blue key signs the kernel, but the image ships no certificate the deployer can enroll"
    if any(p.search(s) for s in signers for p in SHIM_TRUSTED_SIGNERS):
        if ublue_cert:
            return UNIVERSALBLUE, True, "shim trusts the kernel; the image ships the Universal Blue akmods key for its modules"
        if certs:
            return None, False, "shim trusts the kernel, but the image ships a MOK certificate the deployer cannot enroll"
        return None, True, "shim trusts the kernel signer; no MOK needed"
    return None, False, f"unknown kernel signer {signers[0]!r}; the deployer cannot enroll its key"


# --- registry ----------------------------------------------------------------

# Registries rate-limit anonymous pulls (ghcr.io answers 429 to a burst of
# blob requests); wait and try again instead of failing the probe.
RETRY_CODES = (429, 500, 502, 503, 504)
RETRIES = 6


def retry_delay(retry_after: str | None, attempt: int) -> float:
    """Seconds to wait before retry `attempt` (0-based): the server's
    Retry-After when it gives seconds, else 5, 10, 20 ... capped at 120."""
    if retry_after and retry_after.strip().isdigit():
        return min(float(retry_after), 300.0)
    return min(5.0 * 2 ** attempt, 120.0)


REF = re.compile(r"([^/]+)/([a-z0-9._/-]+?)(?::([\w][\w.-]{0,127}))?(?:@(sha256:[0-9a-f]{64}))?")


class Registry:
    def __init__(self, ref: str):
        m = REF.fullmatch(ref)
        if not m or ("." not in m[1] and ":" not in m[1] and m[1] != "localhost"):
            raise ValueError(f"{ref}: name a registry host, for example ghcr.io/owner/image:tag")
        self.host, self.repo = m[1], m[2]
        self.reference = m[4] or m[3] or "latest"
        self.token: str | None = None

    def _open(self, path: str, accept: str | None = None):
        url = f"https://{self.host}/v2/{self.repo}/{path}"
        authed = False
        for attempt in range(RETRIES + 1):
            headers = {"User-Agent": USER_AGENT}
            if accept:
                headers["Accept"] = accept
            if self.token:
                headers["Authorization"] = f"Bearer {self.token}"
            try:
                return urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=120)
            except urllib.error.HTTPError as exc:
                if exc.code == 401 and not authed:
                    authed = True
                    self.token = self._anonymous_token(exc.headers.get("WWW-Authenticate", ""))
                    continue
                if exc.code not in RETRY_CODES or attempt == RETRIES:
                    raise
                time.sleep(retry_delay(exc.headers.get("Retry-After"), attempt))
        raise AssertionError("unreachable")

    def _anonymous_token(self, challenge: str) -> str:
        params = dict(re.findall(r'(\w+)="([^"]*)"', challenge))
        if "realm" not in params:
            raise RuntimeError(f"{self.host}: no bearer realm in {challenge!r}")
        query = {"scope": f"repository:{self.repo}:pull"}
        if "service" in params:
            query["service"] = params["service"]
        url = params["realm"] + "?" + urllib.parse.urlencode(query)
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": USER_AGENT}), timeout=60) as r:
            body = json.load(r)
        return body.get("token") or body["access_token"]

    def manifest(self, reference: str) -> tuple[dict, str]:
        with self._open(f"manifests/{reference}", MANIFEST_TYPES) as r:
            return json.load(r), r.headers.get("Docker-Content-Digest", "")

    def blob(self, digest: str):
        return self._open(f"blobs/{digest}")


def platform_manifest(reg: Registry, arch: str) -> tuple[dict, str]:
    doc, digest = reg.manifest(reg.reference)
    if "manifests" in doc:
        for m in doc["manifests"]:
            p = m.get("platform") or {}
            if p.get("os") == "linux" and p.get("architecture") == arch:
                doc, _ = reg.manifest(m["digest"])
                return doc, m["digest"]
        raise LookupError(f"no linux/{arch} image in the index")
    return doc, digest


# --- layers ------------------------------------------------------------------

KERNEL_TOKEN = re.compile(r"kernel(-core|-cachyos.*|-ogc.*)?")
# Layers that can hold a MOK certificate: akmods packages, and the files no
# package owns (rpm-ostree "unpackaged", chunkah "chunkah/unclaimed").
CERT_TOKEN = re.compile(r"akmod|kmod-|ublue-os-signing|unpackaged|unclaimed|ublue-os-update|^ublue-os$")
# Layers that can hold the boot files the backend decision reads.
# Binary (rpm-ostree) and source (chunkah) package names both occur.
BOOT_TOKEN = re.compile(r"^((rust-)?bootupd|grub2(-efi.*)?|shim.*|ostree(-libs)?|systemd-boot.*)$")


def layer_tokens(layer: dict) -> list[str]:
    text = " ".join(str(v) for v in (layer.get("annotations") or {}).values())
    return [re.sub(r"^(dedi:|meta:|rpm/|xattr/)+", "", t) for t in re.split(r"[ ,]+", text) if t]


def plan_layers(layers: list[dict], all_layers: bool = False) -> tuple[list[int], list[int]]:
    """(first, rest): layer indexes to read first, and the ones to read only
    while no kernel is found. With no annotations every layer comes first."""
    annotated = any(layer.get("annotations") for layer in layers)
    if all_layers or not annotated:
        return list(range(len(layers))), []
    first, rest = [], []
    for i, layer in enumerate(layers):
        tokens = layer_tokens(layer)
        kernel = any(KERNEL_TOKEN.fullmatch(t) for t in tokens)
        cert = not tokens or any(CERT_TOKEN.search(t) for t in tokens)
        boot = any(BOOT_TOKEN.match(t) for t in tokens)
        (first if kernel or cert or boot else rest).append(i)
    return first, rest


def _pump(src, dst) -> threading.Thread:
    def run():
        try:
            shutil.copyfileobj(src, dst, 1 << 20)
        except (BrokenPipeError, ValueError):
            pass
        finally:
            try:
                dst.close()
            except BrokenPipeError:
                pass
    t = threading.Thread(target=run, daemon=True)
    t.start()
    return t


def decompressed(stream, media_type: str):
    """(file object, cleanup or None) for a layer blob stream."""
    if "zstd" in media_type:
        try:
            from compression import zstd  # Python 3.14+
            return zstd.ZstdFile(stream), None
        except ImportError:
            if not shutil.which("zstd"):
                raise RuntimeError("zstd layers need Python 3.14+ or the zstd command") from None
            proc = subprocess.Popen(["zstd", "-dc"], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
            _pump(stream, proc.stdin)

            def cleanup():
                proc.stdout.close()
                proc.kill()
                proc.wait()
            return proc.stdout, cleanup
    if "gzip" in media_type:
        import gzip
        return gzip.GzipFile(fileobj=stream), None
    return stream, None


# Files the Windows deployer's backend probe looks at (deploy.sh, "backend
# probe"): a bootupd GRUB payload means ostree; otherwise composefs enabled in
# prepare-root.conf, or systemd-boot, means composefs-native.
BOOT_MARKERS = (
    ("bootupd-grub", "usr/lib/bootupd/updates/EFI/*/grubx64.efi"),
    ("bootupd-json", "usr/lib/bootupd/updates/EFI.json"),
    ("efi-grub", "usr/lib/efi/grub2/*grubx64.efi"),
    ("efi-shim", "usr/lib/efi/shim/*shimx64.efi"),
    ("systemd-boot", "usr/lib/systemd/boot/efi/systemd-bootx64.efi"),
)
PREPARE_ROOT = "usr/lib/ostree/prepare-root.conf"
COMPOSEFS_ENABLED = re.compile(r"^\s*enabled\s*=\s*(yes|true|1|signed)\s*$", re.I | re.M)


def wanted(name: str) -> str | None:
    if fnmatch.fnmatch(name, KERNEL_GLOB):
        return "kernel"
    if any(fnmatch.fnmatch(name, g) for g in MOK_CERT_GLOBS):
        return "cert"
    if name == PREPARE_ROOT:
        return "prepare-root"
    return None


def boot_marker(name: str) -> str | None:
    for marker, pattern in BOOT_MARKERS:
        if fnmatch.fnmatch(name, pattern):
            return marker
    return None


def composefs_enabled(conf: str) -> bool:
    """True when the [composefs] section of prepare-root.conf enables it."""
    section = re.search(r"^\[composefs\][^\[]*", conf, re.M)
    return bool(section and COMPOSEFS_ENABLED.search(section.group(0)))


def looks_kept(head: bytes, size: int) -> bool:
    """Objects worth keeping in case a later hardlink names them: PE files and
    small DER certificates and small config files (ostree layers link usr/
    paths to object files)."""
    return head[:2] == b"MZ" or (size < 16384 and head[:1] in (b"\x30", b"[", b"#"))


def _clean(name: str) -> str:
    return name[2:] if name.startswith("./") else name.lstrip("/")


def scan_tar(fileobj, found: dict) -> None:
    """Fill found["kernel"] = (path, bytes), found["certs"] = {path: bytes},
    found["prepare-root"] = bytes and found["boot"] = {marker} from one
    uncompressed tar stream. Hardlinks resolve against kept objects.
    found["bytes"] adds up the sizes of the regular files."""
    kept: dict[str, bytes] = {}
    pending: dict[str, list[tuple[str, str]]] = {}
    with tarfile.open(fileobj=fileobj, mode="r|") as tar:
        for member in tar:
            name = _clean(member.name)
            kind = wanted(name)
            marker = boot_marker(name)
            if marker:
                found.setdefault("boot", set()).add(marker)
            for tool, (_, files) in MIGRATION_TOOLS.items():
                if name in files:
                    found.setdefault("tools", set()).add(tool)
            unit = ENABLED_UNIT.fullmatch(name)
            if unit and unit[1] in REBOOT_UNITS:
                found.setdefault("reboot-units", set()).add(unit[1])
            if member.isfile():
                found["bytes"] = found.get("bytes", 0) + member.size
                f = tar.extractfile(member)
                if f is None:
                    continue
                head = f.read(2)
                if not (kind or name in pending or looks_kept(head, member.size)):
                    continue
                data = head + f.read()
                if kind:
                    _store(found, kind, name, data)
                for k, n in pending.pop(name, []):
                    _store(found, k, n, data)
                if looks_kept(head, member.size):
                    kept[name] = data
            elif member.islnk() and kind:
                target = _clean(member.linkname)
                if target in kept:
                    _store(found, kind, name, kept[target])
                else:
                    pending.setdefault(target, []).append((kind, name))


def _store(found: dict, kind: str, name: str, data: bytes) -> None:
    if kind == "kernel":
        found.setdefault("kernel", (name, data))
    elif kind == "prepare-root":
        found["prepare-root"] = data
    else:
        found.setdefault("certs", {})[name] = data


def read_layer(reg: Registry, layer: dict, found: dict) -> None:
    with reg.blob(layer["digest"]) as raw:
        stream, cleanup = decompressed(raw, layer.get("mediaType", ""))
        try:
            scan_tar(stream, found)
        finally:
            if cleanup:
                cleanup()


# --- probe -------------------------------------------------------------------

def detect_backend(found: dict, labels: dict, layers: list[dict]) -> tuple[str, str]:
    """(backend, evidence), in the order of the deployer's own probe. Labels
    decide only when the layers read showed no boot files."""
    boot = found.get("boot") or set()
    if "bootupd-grub" in boot or {"bootupd-json", "efi-grub", "efi-shim"} <= boot:
        return "ostree", "a bootupd GRUB payload"
    conf = found.get("prepare-root")
    if conf is not None and composefs_enabled(conf.decode("utf-8", "replace")):
        return "composefs", "composefs enabled in prepare-root.conf, and no bootupd payload"
    if "systemd-boot" in boot:
        return "composefs", "systemd-boot, and no bootupd payload"
    if labels.get("ostree.bootable") or labels.get("ostree.commit") or labels.get("ostree.linux"):
        return "ostree", "no boot files found; ostree image labels"
    if any("ostree.components" in (layer.get("annotations") or {}) for layer in layers):
        return "ostree", "no boot files found; rpm-ostree layer annotations"
    return "composefs", "no boot files found and no ostree labels"


def migration_tools(found: dict, layers: list[dict], read_all: bool) -> dict:
    """{tool: True | False | None}; see the module docstring."""
    names = {t.rsplit("/", 1)[-1] for layer in layers for t in layer_tokens(layer)}
    annotated = any(re.search(r"[a-z]", n) for n in names)
    out = {}
    for tool, (packages, _) in MIGRATION_TOOLS.items():
        if tool in (found.get("tools") or ()) or packages & names:
            out[tool] = True
        else:
            out[tool] = False if read_all or annotated else None
    return out


# catalog/README.md, section "Disk size". On root.disk, ostree keeps the files
# of every layer and a second, SELinux-labelled copy of the merged tree (the
# aurora-dx failure, E2E run 49731242313: "Writing merged filesystem to mtree:
# ... min-free-space-percent '3%' would be exceeded"), and the first update
# needs room for about one more copy.
DISK_COPIES = 3
# ext4 reserves 5% for root; ostree refuses to write past 3% free.
DISK_USABLE = 0.92
# fisherman puts a 2 GiB ESP and a 2 GiB /boot on root.disk before the root.
DISK_PARTITIONS_GIB = 4
DISK_FLOOR_GIB = 20
DISK_STEP_GIB = 5
GIB = 1 << 30


def min_disk_gib(uncompressed: int | None) -> int | None:
    """The smallest Linux disk, in GiB, for an image of `uncompressed` bytes."""
    if not uncompressed or uncompressed <= 0:
        return None
    need = DISK_PARTITIONS_GIB + DISK_COPIES * uncompressed / GIB / DISK_USABLE
    return max(DISK_FLOOR_GIB, DISK_STEP_GIB * math.ceil(need / DISK_STEP_GIB))


def result(ref: str, digest: str, arch: str, labels: dict, backend: tuple[str, str], found: dict,
           compressed_size: int | None = None, tools: dict | None = None,
           uncompressed_size: int | None = None) -> dict:
    """The output object from what the layers held (no network)."""
    kernel_path, signers, prefix = None, None, ""
    if "kernel" in found:
        kernel_path, data = found["kernel"]
        try:
            blob = pe_signature(data)
            signers = pkcs7_subjects(blob) if blob else []
        except ValueError as exc:
            signers, prefix = [], f"{exc}; "
    certs = {"/" + path: cert_subject(der) for path, der in sorted((found.get("certs") or {}).items())}
    mok, offerable, reason = decide(signers, certs)
    bootc = labels.get("containers.bootc") == "1"
    if offerable and not bootc:
        offerable, reason = False, "the image has no containers.bootc=1 label"
    return {
        "imageRef": ref,
        "digest": digest,
        "arch": arch,
        "bootc": bootc,
        "backend": backend[0],
        "backendEvidence": backend[1],
        "bootloader": STACKS[backend[0]],
        "kernelPath": "/" + kernel_path if kernel_path else None,
        "signers": signers or [],
        "certs": certs,
        "mokEnroll": mok,
        "offerable": offerable,
        "reason": prefix + reason,
        "compressedSize": compressed_size,
        "uncompressedSize": uncompressed_size,
        "minDiskGiB": min_disk_gib(uncompressed_size),
        "firstBootReboot": sorted(found.get("reboot-units") or ()),
        "migrationTools": tools or {tool: None for tool in MIGRATION_TOOLS},
    }


def probe(ref: str, arch: str = "amd64", all_layers: bool = False) -> dict:
    reg = Registry(ref)
    manifest, digest = platform_manifest(reg, arch)
    with reg.blob(manifest["config"]["digest"]) as r:
        config = json.load(r)
    labels = (config.get("config") or {}).get("Labels") or {}
    layers = manifest["layers"]
    found: dict = {}
    first, rest = plan_layers(layers, all_layers)
    for i in first:
        read_layer(reg, layers[i], found)
    read = len(first)
    for i in rest:
        if "kernel" in found:
            break
        read_layer(reg, layers[i], found)
        read += 1
    size = sum(int(layer.get("size") or 0) for layer in layers)
    read_all = read == len(layers)
    return result(ref, digest, config.get("architecture", arch), labels, detect_backend(found, labels, layers), found,
                  size, migration_tools(found, layers, read_all),
                  found.get("bytes", 0) if read_all else None)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Probe a bootc image's kernel signer and MOK needs.")
    parser.add_argument("image_ref", help="registry/owner/image:tag or registry/owner/image@sha256:digest")
    parser.add_argument("--arch", default="amd64")
    parser.add_argument("--all-layers", action="store_true",
                        help="read every layer, not only the annotated candidates")
    args = parser.parse_args(argv)
    try:
        out = probe(args.image_ref, args.arch, args.all_layers)
    except (OSError, ValueError, LookupError, RuntimeError, KeyError, tarfile.TarError,
            subprocess.CalledProcessError) as exc:
        print(json.dumps({"imageRef": args.image_ref, "error": f"{type(exc).__name__}: {exc}"}))
        return 2
    print(json.dumps(out, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
