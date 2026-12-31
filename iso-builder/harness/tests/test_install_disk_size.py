"""The live install disk must satisfy the installer's minimum (escape-hatch#1007)."""
import os
from pathlib import Path
import subprocess

SCRIPT = (Path(__file__).parents[1] / "scripts/iso-e2e.sh").read_text()


def test_live_install_disk_is_at_least_the_installer_minimum(tmp_path):
    start = SCRIPT.index("boot_live_iso() {")
    body = SCRIPT[start:SCRIPT.index("\n}\n", start) + 3] + """
candidate_require_no_injected_access() { :; }
# Record the install disk, then stop before the swap disk and QEMU.
qemu-img() { [[ "$4" == "$INSTALL_DISK" ]] || return 1; echo "$5" >"$SIZE"; }
boot_live_iso
"""
    subprocess.run(
        ["bash", "-c", body], capture_output=True, check=False, timeout=5,
        env={**os.environ, "INSTALL_DISK": str(tmp_path / "install.qcow2"),
             "SWAP_DISK": str(tmp_path / "swap.qcow2"), "SIZE": str(tmp_path / "size")},
    )
    size = (tmp_path / "size").read_text().strip()
    assert size.endswith("G")
    assert int(size[:-1]) * 1024**3 >= 53687091200  # fisherman's disk_too_small limit
