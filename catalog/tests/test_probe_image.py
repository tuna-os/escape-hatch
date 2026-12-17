"""probe_image.py without the network: PE parsing, the signer -> mokEnroll
decision, layer choice and tar scanning, on fixtures built here."""
import importlib.util
import io
import shutil
import struct
import subprocess
import tarfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("probe_image", ROOT / "scripts" / "probe_image.py")
pi = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pi)

# Signer subjects as openssl prints them for real kernels.
FEDORA = ("C=US, ST=Massachusetts, L=Cambridge, O=Red Hat, Inc., OU=Fedora Secure Boot Signer, "
          "OU=bkernel01 kernel, CN=kernel-signer")
CENTOS = "CN=CentOS Secure Boot Signing 202, O=CentOS"
UBLUE = "O=Universal Blue, OU=kernel signing, CN=ublue kernel, emailAddress=security@universal-blue.org"
OTHER = "CN=secureblue kernel signing"
AKMODS = {"/etc/pki/akmods/certs/akmods-ublue.der": UBLUE}

needs_openssl = pytest.mark.skipif(shutil.which("openssl") is None, reason="openssl not installed")


def pe(signature: bytes | None, cert_type: int = 2, pe32plus: bool = True) -> bytes:
    """A minimal PE image whose security directory holds `signature`."""
    pe_off = 0x80
    opt = pe_off + 24
    dirs = opt + (112 if pe32plus else 96)
    body_end = dirs + 16 * 8
    data = bytearray(body_end)
    data[:2] = b"MZ"
    struct.pack_into("<I", data, 0x3C, pe_off)
    data[pe_off:pe_off + 4] = b"PE\0\0"
    struct.pack_into("<H", data, opt, 0x20B if pe32plus else 0x10B)
    struct.pack_into("<I", data, dirs - 4, 16)
    if signature is not None:
        cert = struct.pack("<IHH", 8 + len(signature), 0x0200, cert_type) + signature
        struct.pack_into("<II", data, dirs + 4 * 8, len(data), len(cert))
        data += cert
    return bytes(data)


# --- PE ----------------------------------------------------------------------

@pytest.mark.parametrize("pe32plus", [True, False])
def test_pe_signature_returns_the_pkcs7_blob(pe32plus):
    assert pi.pe_signature(pe(b"\x30\x82blob", pe32plus=pe32plus)) == b"\x30\x82blob"


def test_pe_signature_is_none_for_an_unsigned_pe():
    assert pi.pe_signature(pe(None)) is None


def test_pe_signature_rejects_a_file_that_is_not_pe():
    with pytest.raises(ValueError):
        pi.pe_signature(b"\x1f\x8b" + bytes(100))  # a gzip-compressed bzImage


def test_pe_signature_rejects_other_certificate_types():
    with pytest.raises(ValueError):
        pi.pe_signature(pe(b"x509", cert_type=1))


# --- the decision --------------------------------------------------------------

@pytest.mark.parametrize("signers, certs, mok, offerable", [
    # Bluefin, Aurora: Fedora kernel, ublue akmods modules.
    ([FEDORA], AKMODS, "universalblue", True),
    # Bazzite, Razorfin: the ublue key signs the kernel too.
    ([UBLUE], AKMODS, "universalblue", True),
    # A plain Fedora or CentOS derivative: nothing to enroll.
    ([FEDORA], {}, None, True),
    ([CENTOS], {}, None, True),
    # The ublue kernel without its cert in the image cannot boot under Secure Boot.
    ([UBLUE], {}, None, False),
    # A shim-trusted kernel with a key the deployer cannot import.
    ([FEDORA], {"/etc/pki/akmods/certs/other.der": OTHER}, None, False),
    ([OTHER], {}, None, False),
    ([], AKMODS, None, False),
    (None, {}, None, False),
])
def test_decide_maps_signers_to_mok_enroll(signers, certs, mok, offerable):
    got_mok, got_offerable, reason = pi.decide(signers, certs)
    assert (got_mok, got_offerable) == (mok, offerable)
    assert reason


# --- layers ----------------------------------------------------------------------

def layer(annotation=None, key="ostree.components"):
    return {"digest": "sha256:" + "0" * 64, "mediaType": "x", "annotations": {key: annotation} if annotation else None}


def test_plan_reads_kernel_and_cert_layers_first():
    layers = [layer("rpm/tailscale", "org.chunkah.component"), layer("rpm/kernel-core", "org.chunkah.component"),
              layer("dedi:meta:kernel"), layer("gpg-pubkey,kmod-v4l2loopback"), layer("unpackaged"),
              layer(None), layer("meta:glib2,gtk4"), layer("chunkah/unclaimed", "org.chunkah.component")]
    first, rest = pi.plan_layers(layers)
    assert first == [1, 2, 3, 4, 5, 7]
    assert rest == [0, 6]


def test_plan_reads_boot_file_layers_first():
    layers = [layer("rpm/grub2-efi-x64", "org.chunkah.component"), layer("rpm/shim-x64", "org.chunkah.component"),
              layer("rpm/bootupd", "org.chunkah.component"), layer("ostree,ostree-libs"), layer("rpm/gtk4", "org.chunkah.component"),
              layer("rpm/grub2", "org.chunkah.component"), layer("rpm/python-pefile rpm/rust-bootupd", "org.chunkah.component")]
    assert pi.plan_layers(layers) == ([0, 1, 2, 3, 5, 6], [4])


def test_plan_reads_every_layer_of_an_unannotated_image():
    assert pi.plan_layers([layer(None)] * 3) == ([0, 1, 2], [])


def tar_bytes(members):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for name, data, link in members:
            info = tarfile.TarInfo(name)
            if link:
                info.type, info.linkname = tarfile.LNKTYPE, link
                tar.addfile(info)
            else:
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
    buf.seek(0)
    return buf


def test_scan_tar_follows_ostree_hardlinks():
    kernel = pe(b"sig")
    cert = b"\x30\x82" + bytes(40)
    stream = tar_bytes([
        ("sysroot/ostree/repo/objects/aa/k.file", kernel, None),
        ("sysroot/ostree/repo/objects/bb/c.file", cert, None),
        ("sysroot/ostree/repo/objects/cc/big.file", b"\x7fELF" + bytes(10), None),
        ("usr/lib/modules/6.1.0/vmlinuz", b"", "sysroot/ostree/repo/objects/aa/k.file"),
        ("etc/pki/akmods/certs/akmods-ublue.der", b"", "sysroot/ostree/repo/objects/bb/c.file"),
    ])
    found = {}
    pi.scan_tar(stream, found)
    assert found["kernel"] == ("usr/lib/modules/6.1.0/vmlinuz", kernel)
    assert found["certs"] == {"etc/pki/akmods/certs/akmods-ublue.der": cert}


def test_scan_tar_reads_plain_files_and_late_link_targets():
    kernel = pe(None)
    stream = tar_bytes([
        ("./usr/share/ublue-os/sb_pubkey.der", b"\x30\x01", None),
        ("usr/lib/modules/6.1.0/vmlinuz", b"", "objects/k"),
        ("objects/k", kernel, None),
        ("usr/lib/modules/6.1.0/kernel/foo.ko", b"MZ", None),
    ])
    found = {}
    pi.scan_tar(stream, found)
    assert found["kernel"] == ("usr/lib/modules/6.1.0/vmlinuz", kernel)
    assert set(found["certs"]) == {"usr/share/ublue-os/sb_pubkey.der"}


COMPOSEFS_CONF = b"[composefs]\nenabled = yes\n[sysroot]\nreadonly = true\n"


@pytest.mark.parametrize("found, labels, backend", [
    # bluefin, bonito: bootupd ships GRUB, even with composefs enabled (sealed ostree).
    ({"boot": {"bootupd-grub", "systemd-boot"}, "prepare-root": COMPOSEFS_CONF}, {}, "ostree"),
    ({"boot": {"bootupd-json", "efi-grub", "efi-shim"}}, {}, "ostree"),
    # marlin, bootcrew: no bootupd payload, composefs enabled, ostree labels anyway.
    ({"prepare-root": COMPOSEFS_CONF}, {"ostree.bootable": "1"}, "composefs"),
    # dakota: systemd-boot and no bootupd payload.
    ({"boot": {"systemd-boot"}}, {"ostree.bootable": "1"}, "composefs"),
    # composefs only named outside its section does not count.
    ({"prepare-root": b"[sysroot]\nenabled = yes\n[composefs]\nenabled = no\n"}, {"ostree.bootable": "1"}, "ostree"),
    ({}, {}, "composefs"),
])
def test_detect_backend_follows_the_deployer(found, labels, backend):
    assert pi.detect_backend(found, labels, [])[0] == backend


def test_scan_tar_records_boot_files_through_links():
    conf = b"[composefs]\nenabled = yes\n"
    stream = tar_bytes([
        ("sysroot/ostree/repo/objects/aa/c.file", conf, None),
        ("usr/lib/ostree/prepare-root.conf", b"", "sysroot/ostree/repo/objects/aa/c.file"),
        ("usr/lib/bootupd/updates/EFI/fedora/grubx64.efi", b"", "sysroot/ostree/repo/objects/zz/missing.file"),
    ])
    found = {}
    pi.scan_tar(stream, found)
    assert found["prepare-root"] == conf
    assert found["boot"] == {"bootupd-grub"}


@pytest.mark.parametrize("ref, host, repo, reference", [
    ("ghcr.io/ublue-os/bluefin:stable", "ghcr.io", "ublue-os/bluefin", "stable"),
    ("quay.io/almalinuxorg/atomic-desktop-gnome:10", "quay.io", "almalinuxorg/atomic-desktop-gnome", "10"),
    ("ghcr.io/a/b@sha256:" + "a" * 64, "ghcr.io", "a/b", "sha256:" + "a" * 64),
])
def test_registry_parses_refs(ref, host, repo, reference):
    reg = pi.Registry(ref)
    assert (reg.host, reg.repo, reg.reference) == (host, repo, reference)


@pytest.mark.parametrize("retry_after, attempt, delay", [
    ("30", 0, 30.0), ("9999", 0, 300.0), (None, 0, 5.0), (None, 2, 20.0), (None, 9, 120.0),
    ("Wed, 21 Oct 2026 07:28:00 GMT", 1, 10.0),
])
def test_retry_delay(retry_after, attempt, delay):
    assert pi.retry_delay(retry_after, attempt) == delay


def test_registry_needs_a_host():
    with pytest.raises(ValueError):
        pi.Registry("ublue-os/bluefin:stable")


# --- end to end on a signed fixture --------------------------------------------------

def openssl(*args, data=None):
    return subprocess.run(["openssl", *args], input=data, capture_output=True, check=True).stdout


@needs_openssl
def test_result_reads_a_signed_kernel_and_its_cert(tmp_path):
    key, crt = tmp_path / "k.pem", tmp_path / "c.pem"
    openssl("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1", "-keyout", str(key), "-out", str(crt),
            "-subj", "/O=Universal Blue/OU=kernel signing/CN=ublue kernel")
    pkcs7 = openssl("crl2pkcs7", "-nocrl", "-certfile", str(crt), "-outform", "DER")
    der = openssl("x509", "-in", str(crt), "-outform", "DER")
    found = {"kernel": ("usr/lib/modules/6.1.0/vmlinuz", pe(pkcs7)),
             "certs": {"etc/pki/akmods/certs/akmods-ublue.der": der}}
    out = pi.result("ghcr.io/x/y:stable", "sha256:d", "amd64", {"containers.bootc": "1"}, ("ostree", "test"), found)
    assert out["signers"] and "Universal Blue" in out["signers"][0]
    assert out["kernelPath"] == "/usr/lib/modules/6.1.0/vmlinuz"
    assert (out["mokEnroll"], out["offerable"], out["bootloader"]) == ("universalblue", True, "grub2")
    assert set(out) >= {"imageRef", "digest", "arch", "bootc", "backend", "bootloader", "kernelPath",
                        "signers", "certs", "mokEnroll", "offerable", "reason"}


@needs_openssl
def test_result_refuses_an_image_without_the_bootc_label():
    found = {"kernel": ("usr/lib/modules/6.1.0/vmlinuz", pe(None))}
    out = pi.result("ghcr.io/x/y:stable", "", "amd64", {}, ("composefs", "test"), found)
    assert (out["offerable"], out["bootloader"], out["signers"]) == (False, "systemd-boot", [])


def test_scan_tar_records_enabled_reboot_units():
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for name in ("etc/systemd/system/multi-user.target.wants/bazzite-hardware-setup.service",
                     "etc/systemd/system/multi-user.target.wants/brew-setup.service",
                     "usr/lib/systemd/system/bazzite-hardware-setup.service.d/x.conf"):
            info = tarfile.TarInfo(name)
            info.type, info.linkname = tarfile.SYMTYPE, "/usr/lib/systemd/system/x.service"
            tar.addfile(info)
    buf.seek(0)
    found = {}
    pi.scan_tar(buf, found)
    assert found["reboot-units"] == {"bazzite-hardware-setup.service"}


def test_result_reports_size_and_reboot_units():
    found = {"reboot-units": {"bazzite-hardware-setup.service"}}
    out = pi.result("ghcr.io/x/y:stable", "", "amd64", {}, ("ostree", "test"), found, 123)
    assert out["compressedSize"] == 123
    assert out["firstBootReboot"] == ["bazzite-hardware-setup.service"]
    assert pi.result("ghcr.io/x/y:stable", "", "amd64", {}, ("ostree", "test"), {})["firstBootReboot"] == []


@pytest.mark.parametrize("annotations, found, read_all, want", [
    # bluefin: rpm-ostree annotations name both packages.
    ([{"ostree.components": "dedi:meta:flatpak cups"}], {}, False, {"flatpak": True, "cups": True}),
    # zirconium-hawaii: chunkah component paths.
    ([{"org.chunkah.component": "xattr/components/flatpak"}, {"org.chunkah.component": "components/cups"}],
     {}, False, {"flatpak": True, "cups": True}),
    # amyos: one empty annotation, every layer read, neither command found.
    ([{"ostree.components": ""}], {}, True, {"flatpak": False, "cups": False}),
    ([{"ostree.components": ""}], {"tools": {"flatpak"}}, True, {"flatpak": True, "cups": False}),
    # annotated with packages, but not these: absent.
    ([{"ostree.components": "kernel"}], {}, False, {"flatpak": False, "cups": False}),
    # no package names and not every layer read: unknown.
    ([{}], {}, False, {"flatpak": None, "cups": None}),
])
def test_migration_tools(annotations, found, read_all, want):
    assert pi.migration_tools(found, [{"annotations": a} for a in annotations], read_all) == want


def test_scan_tar_records_migration_commands():
    stream = tar_bytes([("usr/bin/flatpak", b"\x7fELF", None), ("usr/bin/lpstat", b"\x7fELF", None)])
    found = {}
    pi.scan_tar(stream, found)
    assert found["tools"] == {"flatpak", "cups"}


def test_scan_tar_adds_up_regular_file_sizes_once():
    # A hardlink adds no bytes: ostree layers link usr/ paths to objects.
    stream = tar_bytes([("sysroot/ostree/repo/objects/aa/x.file", b"a" * 1000, None),
                        ("usr/bin/x", b"", "sysroot/ostree/repo/objects/aa/x.file"),
                        ("usr/share/y", b"b" * 24, None)])
    found = {}
    pi.scan_tar(stream, found)
    assert found["bytes"] == 1024


def test_result_reports_uncompressed_size_only_when_given():
    out = pi.result("ghcr.io/x/y:stable", "", "amd64", {}, ("ostree", "test"), {}, 123, None, 4096)
    assert out["uncompressedSize"] == 4096
    assert pi.result("ghcr.io/x/y:stable", "", "amd64", {}, ("ostree", "test"), {})["uncompressedSize"] is None


@pytest.mark.parametrize("gib, want", [
    (None, None), (0, None),
    (1, 20),            # the floor
    (6.47, 30),         # bluefin:stable, 2026-12-17
    (14.38, 55),        # aurora-dx:stable: failed in a 30 GB disk (run 49731242313)
])
def test_min_disk_gib_rule(gib, want):
    size = None if gib is None else int(gib * (1 << 30))
    assert pi.min_disk_gib(size) == want


def test_min_disk_gib_is_in_the_output():
    out = pi.result("ghcr.io/x/y:stable", "", "amd64", {}, ("ostree", "test"), {}, 1, None, int(14.38 * (1 << 30)))
    assert out["minDiskGiB"] == 55
