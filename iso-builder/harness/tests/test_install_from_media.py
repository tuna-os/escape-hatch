"""TUNAOS_E2E_INSTALL_SOURCE=media: the recipe path installs from the ISO's own
source (escape-hatch#1007). A browser-built ISO carries an OCI layout and
media-input.json: no containers-storage store, and the runner has no localhost/
image. These tests run the harness's own functions against a fake guest."""
import json
import os
from pathlib import Path
import re
import subprocess

import pytest

SCRIPT = (Path(__file__).parents[1] / "scripts/iso-e2e.sh").read_text(encoding="utf-8")
DIGEST = "sha256:" + "a" * 64
MEDIA = {"schemaVersion": 1, "kind": "tacklebox-live", "image": "ghcr.io/tuna-os/skipjack:gnome",
         "targetImgref": "ghcr.io/tuna-os/skipjack:gnome", "platformManifestDigest": DIGEST,
         "ociLayoutPath": "/run/initramfs/live/OCI"}


def function(start, end):
    return start + SCRIPT.split("\n" + start, 1)[1].split(end, 1)[0]


# The guest: its files live under $GUEST. Everything else succeeds silently.
GUEST_SSH = r"""#!/bin/bash
cmd="$*"
echo "$cmd" >>"$OUT/guest.log"
case "$cmd" in
*"sudo /usr/local/bin/fisherman "*) exit 1 ;;  # stop here: the recipe is written
*"podman image exists"*) exit 1 ;;  # no containers-storage store holds it
*"/var/lib/flatpak/"* | "command -v /usr/local/bin/fisherman" | *media-input.json* | *index.json*)
	cmd="${cmd//\/var\/lib\/flatpak/$GUEST/var/lib/flatpak}"
	cmd="${cmd//\/usr\/local\/bin/$GUEST/usr/local/bin}"
	cmd="${cmd//\/etc\/bootc-installer/$GUEST/etc/bootc-installer}"
	cmd="${cmd//\/run\/initramfs/$GUEST/run/initramfs}"
	cmd="${cmd//command -v /test -x }"
	cmd="${cmd//sudo /}"
	sh -c "$cmd"
	;;
*) exit 0 ;;
esac
"""


def install(tmp_path, media=MEDIA, fisherman="flatpak", composefs=False):
    guest, out = tmp_path / "guest", tmp_path / "out"
    out.mkdir(parents=True)
    (out / "record-timelapse.sh").write_text("")
    (out / "published-image-ref.sh").write_text("#!/bin/sh\necho ghcr.io/tuna-os/skipjack:gnome\n")
    (out / "published-image-ref.sh").chmod(0o755)
    if media is not None:
        (guest / "etc/bootc-installer").mkdir(parents=True)
        (guest / "etc/bootc-installer/media-input.json").write_text(json.dumps(media))
        (guest / "run/initramfs/live/OCI").mkdir(parents=True)
        (guest / "run/initramfs/live/OCI/index.json").write_text("{}")
    if fisherman:
        where = {"flatpak": "var/lib/flatpak/app/org.tunaos.Installer/current/active/files/bin",
                 "host": "usr/local/bin"}[fisherman]
        (guest / where).mkdir(parents=True)
        (guest / where / "fisherman").write_text("#!/bin/sh\n")
        (guest / where / "fisherman").chmod(0o755)
    ssh = tmp_path / "gssh"
    ssh.write_text(GUEST_SSH)
    ssh.chmod(0o755)
    backend = "composefs-native" if composefs else "ostree"
    prelude = f"""
set -euo pipefail
OUTPUT_DIR="$OUT" SCRIPT_DIR="$OUT" SERIAL_LOG="$OUT/serial.log" MONITOR_SOCK="$OUT/m"
LUKS=1 SSH_PORT=1 GUEST_HOME=/root GUEST_SCP_DEST=guest SWAP_DISK_BYID=/dev/none
GUEST_SSH=("{ssh}") GUEST_SCP=(gscp)
gscp() {{ case "$2" in *e2e-recipe.json) cp "$1" "$OUT/recipe.json" ;; esac; }}
check_ssh() {{ :; }}; run_smoke_checks() {{ :; }}; e2e_phase() {{ :; }}; start_guest_heartbeat() {{ :; }}
record_luks_evidence() {{ echo "$1" >>"$OUT/evidence.log"; }}
store_records_image() {{ return 1; }}
podman() {{ return 1; }}  # the runner holds no localhost/ image
probe_image_backend() {{ echo "$1" >"$OUT/probed"; printf 'BACKEND={backend}\\nSEALED=0\\n'; }}
"""
    body = function("run_install() {", "\n# ── Strict offline GUI qualification")
    result = subprocess.run(["bash", "-c", prelude + body + "\nrun_install"], text=True, capture_output=True,
                            env={**os.environ, "OUT": str(out), "GUEST": str(guest),
                                 "TUNAOS_E2E_INSTALL_SOURCE": "media", "VARIANT": "skipjack", "FLAVOR": "gnome"})
    recipe = out / "recipe.json"
    return result, json.loads(recipe.read_text()) if recipe.exists() else None, out, guest


def test_installs_from_the_media_layout_with_no_store_and_no_host_image(tmp_path):
    result, recipe, out, guest = install(tmp_path)
    assert recipe, result.stdout + result.stderr
    # Empty image: fisherman binds the media's own OCI layout.
    assert recipe["image"] == "" and recipe["targetImgref"] == MEDIA["targetImgref"]
    assert recipe["encryption"]["type"] == "tpm2-luks-passphrase"
    # The backend probe answers for the exact manifest on the medium.
    assert (out / "probed").read_text().strip() == "ghcr.io/tuna-os/skipjack@" + DIGEST
    assert DIGEST in (out / "evidence.log").read_text()
    assert os.access(guest / "usr/local/bin/fisherman", os.X_OK)


def test_composefs_names_the_media_image(tmp_path):
    result, recipe, *_ = install(tmp_path, composefs=True, fisherman="host")
    assert recipe, result.stdout + result.stderr
    assert recipe["image"] == MEDIA["image"] and recipe["composeFsBackend"] is True


@pytest.mark.parametrize("kwargs, message", [
    ({"media": None}, "media-input.json"),
    ({"media": {**MEDIA, "ociLayoutPath": "/run/initramfs/live/absent"}}, "no layout"),
    ({"fisherman": None}, "fisherman not found"),
])
def test_refuses_a_medium_without_its_own_source_or_installer(tmp_path, kwargs, message):
    result, recipe, *_ = install(tmp_path, **kwargs)
    assert result.returncode == 3 and recipe is None
    assert message in result.stderr


@pytest.mark.parametrize("source, ready", [("media", True), ("", False)])
def test_media_run_is_ready_over_vsock_without_the_serial_marker(tmp_path, source, ready):
    """Production media run no TCP sshd, so the TCP fallback never answers."""
    prelude = """
TIMEOUT=1 SERIAL_LOG=/dev/null LIVE_MARKER=NOPE SSH_PORT=1 TUNAOS_XFCE_CANDIDATE=0
VSOCK_ARGS=(armed) GUEST_SSH=(guest)
e2e_phase() { :; }; sleep() { command sleep 1; }; sshpass() { return 1; }
check_ssh_vsock() { :; }; guest() { echo degraded; return 1; }
"""
    body = function("wait_for_ready() {", "\n# Probe the vsock listener")
    result = subprocess.run(["bash", "-c", prelude + body + "\nwait_for_ready"], text=True, capture_output=True,
                            env={**os.environ, "TUNAOS_E2E_INSTALL_SOURCE": source})
    assert (result.returncode == 0) is ready, result.stdout + result.stderr
