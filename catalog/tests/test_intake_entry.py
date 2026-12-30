"""intake_entry.py without the network: listing selection, the probe gate, the
catalog entry, and the files `apply` writes, on a copy of the repository files
it touches."""
import copy
import datetime as dt
import importlib.util
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
REPO = ROOT.parent


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


ie = load("intake_entry", ROOT / "scripts" / "intake_entry.py")
vc = load("validate_catalog", ROOT / "scripts" / "validate-catalog.py")

SCHEMA = json.loads((ROOT / "schema" / "catalog.schema.json").read_text())
CATALOG = json.loads((ROOT / "catalog.json").read_text())
TODAY = dt.date(2026, 12, 16)


def bootables_entry(owner="astrovm", ident="amyos", ref="ghcr.io/astrovm/amyos:fedora", **extra):
    entry = {
        "owner": owner, "id": ident, "ref": ref, "name": "Amy OS", "variant": None,
        "summary": "A KDE Plasma desktop on Fedora.", "base": "Fedora", "desktop": "kde",
        "desktopName": "KDE Plasma", "architectures": ["amd64", "arm64"], "hardware": ["arm"],
        "hidden": False, "stale": False, "check": {"ok": True}, "escapeHatch": {"available": True},
    }
    entry.update(extra)
    return entry


def run_select(entries, skip=None, issues=(), limit=2, only=None):
    return ie.select({"schemaVersion": 1, "entries": entries}, CATALOG, skip or {}, list(issues), limit, only, TODAY)


def keys(out):
    return [c["key"] for c in out["candidates"]]


def codes(out):
    return {r["key"]: r["code"] for r in out["ineligible"]}


# --- select ------------------------------------------------------------------

def test_select_takes_an_eligible_listing():
    out = run_select([bootables_entry()])
    assert keys(out) == ["astrovm/amyos"]
    assert out["candidates"][0]["ref"] == "ghcr.io/astrovm/amyos:fedora"


def test_select_leaves_out_images_the_catalog_has():
    out = run_select([bootables_entry("ublue-os", "bluefin", "ghcr.io/ublue-os/bluefin:stable")])
    assert (keys(out), out["inCatalog"], out["ineligible"]) == ([], 1, [])


@pytest.mark.parametrize("change, code", [
    ({"architectures": ["arm64"]}, "no-amd64"),
    ({"escapeHatch": {"available": False}}, "unavailable"),
    ({"stale": True}, "hidden"),
    ({"check": {"ok": False}}, "check-fails"),
    ({"ref": "quay.io/a/b:1"}, "not-ghcr"),
    ({"ref": "ghcr.io/a/b"}, "bad-ref"),
    ({"ref": "ghcr.io/A/b:1"}, "bad-ref"),
    ({"ref": "ghcr.io/a/b:1;reboot"}, "bad-ref"),
    ({"desktop": "none"}, "no-desktop"),
    ({"hardware": ["server"]}, "hardware-server"),
    ({"hardware": ["apple"]}, "hardware-apple"),
])
def test_select_rejects_with_a_reason(change, code):
    out = run_select([bootables_entry(**change)])
    assert keys(out) == []
    assert codes(out)["astrovm/amyos"] == code
    assert out["ineligible"][0]["reason"]


def test_select_ignores_a_listing_without_a_valid_key():
    out = run_select([bootables_entry(owner="bad owner"), bootables_entry(ident="../x")])
    assert (keys(out), out["ineligible"]) == ([], [])


def test_select_puts_special_hardware_last_and_caps():
    entries = [
        bootables_entry("o", "nv", "ghcr.io/o/nv:1", hardware=["nvidia"]),
        bootables_entry("o", "aa", "ghcr.io/o/aa:1"),
        bootables_entry("o", "bb", "ghcr.io/o/bb:1"),
    ]
    out = run_select(entries, limit=2)
    assert keys(out) == ["o/aa", "o/bb"]
    assert out["waiting"] == 1


def test_skip_list_holds_a_listing_until_its_recheck_date():
    skip = {"skip": {"astrovm/amyos": {"reason": "failed", "recheck": "2027-01-01"}}}
    assert codes(run_select([bootables_entry()], skip))["astrovm/amyos"] == "skip-list"
    skip["skip"]["astrovm/amyos"]["recheck"] = "2026-12-16"
    assert keys(run_select([bootables_entry()], skip)) == ["astrovm/amyos"]


def test_an_open_intake_issue_holds_a_listing():
    issues = [{"number": 7, "body": "text\n<!-- catalog-intake: astrovm/amyos -->\n"}]
    assert codes(run_select([bootables_entry()], issues=issues))["astrovm/amyos"] == "open-issue"


def test_a_named_listing_skips_the_skip_list_but_not_the_rules():
    skip = {"skip": {"astrovm/amyos": {"reason": "failed", "recheck": "2027-01-01"}}}
    entries = [bootables_entry(), bootables_entry("o", "aa", "ghcr.io/o/aa")]
    assert keys(run_select(entries, skip, only="astrovm/amyos")) == ["astrovm/amyos"]
    assert keys(run_select(entries, skip, only="o/aa")) == []


def test_an_explicit_latest_tag_is_a_candidate():
    out = run_select([bootables_entry("o", "aa", "ghcr.io/o/aa:latest")])
    assert (keys(out), out["ineligible"]) == (["o/aa"], [])


def test_select_cleans_text_from_the_listing():
    out = run_select([bootables_entry(name="Amy\x1b[31m OS\n", summary="x" * 500)])
    item = out["candidates"][0]
    assert item["name"] == "Amy [31m OS"
    assert len(item["summary"]) == 200


def test_the_checked_in_skip_list_is_valid():
    skip = json.loads((ROOT / "intake-skip.json").read_text())
    for key, item in skip["skip"].items():
        assert ie.OWNER.fullmatch(key.split("/")[0]) and ie.LISTING_ID.fullmatch(key.split("/")[1])
        assert item["reason"] and dt.date.fromisoformat(item["recheck"])


def test_amyos_is_held_out_until_it_ships_flatpak_and_cups():
    skip = json.loads((ROOT / "intake-skip.json").read_text())
    assert skip["skip"]["astrovm/amyos"]["recheck"]
    out = run_select([bootables_entry()], skip)
    assert codes(out)["astrovm/amyos"] == "skip-list"
    assert keys(out) == []


def test_secureblue_cosmic_is_held_out_until_the_deployer_can_enroll_its_key():
    skip = json.loads((ROOT / "intake-skip.json").read_text())
    key = "secureblue/cosmic-main-hardened"
    assert skip["skip"][key]["recheck"]
    entry = bootables_entry("secureblue", "cosmic-main-hardened", "ghcr.io/secureblue/cosmic-main-hardened:latest")
    out = run_select([entry], skip)
    assert codes(out)[key] == "skip-list"
    assert keys(out) == []


def test_secureblue_sericea_is_held_out_until_the_deployer_can_enroll_its_key():
    skip = json.loads((ROOT / "intake-skip.json").read_text())
    key = "secureblue/sericea-main-hardened"
    item = skip["skip"][key]
    assert item["reason"]
    assert item["evidence"] == "https://github.com/tuna-os/escape-hatch/actions/runs/50462646982"
    assert item["recheck"] == "2027-03-19"
    entry = bootables_entry("secureblue", "sericea-main-hardened", "ghcr.io/secureblue/sericea-main-hardened:latest")
    out = run_select([entry], skip)
    assert codes(out)[key] == "skip-list"
    assert keys(out) == []


def test_secureblue_silverblue_is_held_out_until_the_deployer_can_enroll_its_key():
    skip = json.loads((ROOT / "intake-skip.json").read_text())
    key = "secureblue/silverblue-main-hardened"
    item = skip["skip"][key]
    assert item["reason"]
    assert item["evidence"] == "https://github.com/tuna-os/escape-hatch/actions/runs/50462646982"
    assert item["recheck"] == "2027-03-19"
    entry = bootables_entry("secureblue", "silverblue-main-hardened", "ghcr.io/secureblue/silverblue-main-hardened:latest")
    out = run_select([entry], skip)
    assert codes(out)[key] == "skip-list"
    assert keys(out) == []


def test_wolffish_gnome_is_held_out_while_its_kernel_is_unsigned():
    skip = json.loads((ROOT / "intake-skip.json").read_text())
    key = "tuna-os/wolffish-gnome"
    item = skip["skip"][key]
    assert "unsigned" in item["reason"].lower()
    assert "secure boot" in item["reason"].lower()
    assert item["evidence"] == "https://github.com/tuna-os/escape-hatch/actions/runs/50765553510"
    assert item["recheck"] == "2027-03-21"
    entry = bootables_entry("tuna-os", "wolffish-gnome", "ghcr.io/tuna-os/wolffish:gnome")
    out = run_select([entry], skip)
    assert codes(out)[key] == "skip-list"
    assert keys(out) == []


def test_wolffish_kde_is_held_out_while_its_kernel_is_unsigned():
    skip = json.loads((ROOT / "intake-skip.json").read_text())
    key = "tuna-os/wolffish-kde"
    item = skip["skip"][key]
    assert "unsigned" in item["reason"].lower()
    assert "secure boot" in item["reason"].lower()
    assert item["evidence"] == "https://github.com/tuna-os/escape-hatch/actions/runs/50765553510"
    assert item["recheck"] == "2027-03-19"
    entry = bootables_entry("tuna-os", "wolffish-kde", "ghcr.io/tuna-os/wolffish:kde")
    out = run_select([entry], skip)
    assert codes(out)[key] == "skip-list"
    assert keys(out) == []


def test_tromso_is_held_out_while_its_kernel_is_unsigned():
    skip = json.loads((ROOT / "intake-skip.json").read_text())
    key = "tuna-os/tromso"
    item = skip["skip"][key]
    assert "unsigned" in item["reason"].lower()
    assert "secure boot" in item["reason"].lower()
    assert item["evidence"] == "https://github.com/tuna-os/escape-hatch/actions/runs/50600836765"
    assert item["recheck"] == "2027-03-21"
    entry = bootables_entry("tuna-os", "tromso", "ghcr.io/tuna-os/tromso:latest")
    out = run_select([entry], skip)
    assert codes(out)[key] == "skip-list"
    assert keys(out) == []


def test_wolffish_cosmic_is_held_out_while_its_kernel_is_unsigned():
    skip = json.loads((ROOT / "intake-skip.json").read_text())
    key = "tuna-os/wolffish-cosmic"
    item = skip["skip"][key]
    assert "unsigned" in item["reason"].lower()
    assert "secure boot" in item["reason"].lower()
    assert item["evidence"] == "https://github.com/tuna-os/escape-hatch/actions/runs/50600836765"
    assert item["recheck"] == "2027-03-21"
    entry = bootables_entry("tuna-os", "wolffish-cosmic", "ghcr.io/tuna-os/wolffish:cosmic")
    out = run_select([entry], skip)
    assert codes(out)[key] == "skip-list"
    assert keys(out) == []


def test_wolffish_niri_is_held_out_while_its_kernel_is_unsigned():
    skip = json.loads((ROOT / "intake-skip.json").read_text())
    key = "tuna-os/wolffish-niri"
    item = skip["skip"][key]
    assert "unsigned" in item["reason"].lower()
    assert "secure boot" in item["reason"].lower()
    assert item["evidence"] == "https://github.com/tuna-os/escape-hatch/actions/runs/51016874268"
    assert item["recheck"] == "2027-03-21"
    entry = bootables_entry("tuna-os", "wolffish-niri", "ghcr.io/tuna-os/wolffish:niri")
    out = run_select([entry], skip)
    assert codes(out)[key] == "skip-list"
    assert keys(out) == []


def test_apollo_is_held_out_while_its_kernel_is_unsigned():
    skip = json.loads((ROOT / "intake-skip.json").read_text())
    key = "apollo-linux/apollo"
    item = skip["skip"][key]
    assert "unsigned" in item["reason"].lower()
    assert "secure boot" in item["reason"].lower()
    assert item["evidence"] == "https://github.com/tuna-os/escape-hatch/actions/runs/50010941563"
    assert item["recheck"] == "2027-03-21"
    entry = bootables_entry("apollo-linux", "apollo", "ghcr.io/apollo-linux/apollo:latest")
    out = run_select([entry], skip)
    assert codes(out)[key] == "skip-list"
    assert keys(out) == []


def test_wolffish_tuna_is_held_out_while_its_kernel_is_unsigned():
    skip = json.loads((ROOT / "intake-skip.json").read_text())
    key = "tuna-os/wolffish-tuna"
    item = skip["skip"][key]
    assert "unsigned" in item["reason"].lower()
    assert "secure boot" in item["reason"].lower()
    assert item["evidence"] == "https://github.com/tuna-os/escape-hatch/actions/runs/51016874268"
    assert item["recheck"] == "2027-03-22"
    entry = bootables_entry("tuna-os", "wolffish-tuna", "ghcr.io/tuna-os/wolffish:tuna")
    out = run_select([entry], skip)
    assert codes(out)[key] == "skip-list"
    assert keys(out) == []


def test_kompassos_dx_hwe_is_held_out_while_its_disk_is_over_the_runner_limit():
    skip = json.loads((ROOT / "intake-skip.json").read_text())
    key = "l0g0ff/kompassos-dx-hwe"
    item = skip["skip"][key]
    assert "70 GB" in item["reason"]
    assert f"{ie.MAX_MIN_DISK_GIB} GB" in item["reason"]
    assert item["evidence"] == "https://github.com/tuna-os/escape-hatch/actions/runs/51371359534"
    assert item["recheck"] == "2027-03-23"
    entry = bootables_entry("l0g0ff", "kompassos-dx-hwe", "ghcr.io/l0g0ff/kompassos-dx-hwe:latest")
    out = run_select([entry], skip)
    assert codes(out)[key] == "skip-list"
    assert keys(out) == []


def test_nizho_is_held_out_while_it_replaces_the_hostname():
    skip = json.loads((ROOT / "intake-skip.json").read_text())
    key = "nizho-os/nizho"
    item = skip["skip"][key]
    assert "hostname" in item["reason"].lower()
    assert item["evidence"] == "https://github.com/tuna-os/escape-hatch/actions/runs/51615934848"
    assert item["recheck"] == "2027-03-24"
    entry = bootables_entry("nizho-os", "nizho", "ghcr.io/nizho-os/nizho:latest")
    out = run_select([entry], skip)
    assert codes(out)[key] == "skip-list"
    assert keys(out) == []


def test_wolffish_xfce_is_held_out_while_its_kernel_is_unsigned():
    skip = json.loads((ROOT / "intake-skip.json").read_text())
    key = "tuna-os/wolffish-xfce"
    item = skip["skip"][key]
    assert "unsigned" in item["reason"]
    assert item["evidence"] == "https://github.com/tuna-os/escape-hatch/actions/runs/52562614119"
    assert item["recheck"] == "2027-03-29"
    entry = bootables_entry("tuna-os", "wolffish-xfce", "ghcr.io/tuna-os/wolffish:xfce")
    out = run_select([entry], skip)
    assert codes(out)[key] == "skip-list"
    assert keys(out) == []
    later = ie.select({"schemaVersion": 1, "entries": [entry]}, CATALOG, skip, [], 2, None, dt.date(2027, 3, 29))
    assert keys(later) == [key]


def test_icefish_cosmic_is_held_out_while_the_probe_finds_no_kernel():
    skip = json.loads((ROOT / "intake-skip.json").read_text())
    key = "tuna-os/icefish-cosmic"
    item = skip["skip"][key]
    assert "/usr/lib/modules/*/vmlinuz" in item["reason"]
    assert item["evidence"] == "https://github.com/tuna-os/escape-hatch/actions/runs/51808108555"
    assert item["recheck"] == "2027-03-25"
    entry = bootables_entry("tuna-os", "icefish-cosmic", "ghcr.io/tuna-os/icefish:cosmic")
    out = run_select([entry], skip)
    assert codes(out)[key] == "skip-list"
    assert keys(out) == []


def test_icefish_gnome_is_held_out_while_the_probe_finds_no_kernel():
    skip = json.loads((ROOT / "intake-skip.json").read_text())
    key = "tuna-os/icefish-gnome"
    item = skip["skip"][key]
    assert "/usr/lib/modules/*/vmlinuz" in item["reason"]
    assert item["evidence"] == "https://github.com/tuna-os/escape-hatch/actions/runs/51963422913"
    assert item["recheck"] == "2027-03-26"
    entry = bootables_entry("tuna-os", "icefish-gnome", "ghcr.io/tuna-os/icefish:gnome")
    out = run_select([entry], skip)
    assert codes(out)[key] == "skip-list"
    assert keys(out) == []
    later = ie.select({"schemaVersion": 1, "entries": [entry]}, CATALOG, skip, [], 2, None, dt.date(2027, 3, 26))
    assert keys(later) == [key]


def test_icefish_kde_is_held_out_while_the_probe_finds_no_kernel():
    skip = json.loads((ROOT / "intake-skip.json").read_text())
    key = "tuna-os/icefish-kde"
    item = skip["skip"][key]
    assert "/usr/lib/modules/*/vmlinuz" in item["reason"]
    assert item["evidence"] == "https://github.com/tuna-os/escape-hatch/actions/runs/51963422913"
    assert item["recheck"] == "2027-03-26"
    entry = bootables_entry("tuna-os", "icefish-kde", "ghcr.io/tuna-os/icefish:kde")
    out = run_select([entry], skip)
    assert codes(out)[key] == "skip-list"
    assert keys(out) == []


def test_icefish_niri_is_held_out_while_the_probe_finds_no_kernel():
    skip = json.loads((ROOT / "intake-skip.json").read_text())
    key = "tuna-os/icefish-niri"
    item = skip["skip"][key]
    assert "/usr/lib/modules/*/vmlinuz" in item["reason"]
    assert item["evidence"] == "https://github.com/tuna-os/escape-hatch/actions/runs/52128351982"
    assert item["recheck"] == "2027-03-27"
    entry = bootables_entry("tuna-os", "icefish-niri", "ghcr.io/tuna-os/icefish:niri")
    out = run_select([entry], skip)
    assert codes(out)[key] == "skip-list"
    assert keys(out) == []
    later = ie.select({"schemaVersion": 1, "entries": [entry]}, CATALOG, skip, [], 2, None, dt.date(2027, 3, 27))
    assert keys(later) == [key]


def test_icefish_pantheon_is_held_out_while_the_probe_finds_no_kernel():
    skip = json.loads((ROOT / "intake-skip.json").read_text())
    key = "tuna-os/icefish-pantheon"
    item = skip["skip"][key]
    assert "/usr/lib/modules/*/vmlinuz" in item["reason"]
    assert item["evidence"] == "https://github.com/tuna-os/escape-hatch/actions/runs/52128351982"
    assert item["recheck"] == "2027-03-27"
    entry = bootables_entry("tuna-os", "icefish-pantheon", "ghcr.io/tuna-os/icefish:pantheon")
    out = run_select([entry], skip)
    assert codes(out)[key] == "skip-list"
    assert keys(out) == []
    later = ie.select({"schemaVersion": 1, "entries": [entry]}, CATALOG, skip, [], 2, None, dt.date(2027, 3, 27))
    assert keys(later) == [key]


def test_icefish_tuna_is_held_out_while_the_probe_finds_no_kernel():
    skip = json.loads((ROOT / "intake-skip.json").read_text())
    key = "tuna-os/icefish-tuna"
    item = skip["skip"][key]
    assert "/usr/lib/modules/*/vmlinuz" in item["reason"]
    assert item["evidence"] == "https://github.com/tuna-os/escape-hatch/actions/runs/52361880249"
    assert item["recheck"] == "2027-03-28"
    entry = bootables_entry("tuna-os", "icefish-tuna", "ghcr.io/tuna-os/icefish:tuna")
    out = run_select([entry], skip)
    assert codes(out)[key] == "skip-list"
    assert keys(out) == []
    later = ie.select({"schemaVersion": 1, "entries": [entry]}, CATALOG, skip, [], 2, None, dt.date(2027, 3, 28))
    assert keys(later) == [key]


def test_icefish_xfce_is_held_out_while_the_probe_finds_no_kernel():
    skip = json.loads((ROOT / "intake-skip.json").read_text())
    key = "tuna-os/icefish-xfce"
    item = skip["skip"][key]
    assert "/usr/lib/modules/*/vmlinuz" in item["reason"]
    assert item["evidence"] == "https://github.com/tuna-os/escape-hatch/actions/runs/52361880249"
    assert item["recheck"] == "2027-03-28"
    entry = bootables_entry("tuna-os", "icefish-xfce", "ghcr.io/tuna-os/icefish:xfce")
    out = run_select([entry], skip)
    assert codes(out)[key] == "skip-list"
    assert keys(out) == []
    later = ie.select({"schemaVersion": 1, "entries": [entry]}, CATALOG, skip, [], 2, None, dt.date(2027, 3, 28))
    assert keys(later) == [key]


def test_brussels_is_held_out_while_its_kernel_is_unsigned():
    skip = json.loads((ROOT / "intake-skip.json").read_text())
    key = "tuna-os/brussels"
    item = skip["skip"][key]
    assert "unsigned" in item["reason"].lower()
    assert "secure boot" in item["reason"].lower()
    assert item["evidence"] == "https://github.com/tuna-os/escape-hatch/actions/runs/51808108555"
    assert item["recheck"] == "2027-03-25"
    entry = bootables_entry("tuna-os", "brussels", "ghcr.io/tuna-os/brussels:latest")
    out = run_select([entry], skip)
    assert codes(out)[key] == "skip-list"
    assert keys(out) == []


# --- gate --------------------------------------------------------------------

PROBE = {"imageRef": "ghcr.io/astrovm/amyos:fedora", "offerable": True, "reason": "ok", "backend": "ostree",
         "bootloader": "grub2", "mokEnroll": None, "compressedSize": 2 * ie.GIB, "firstBootReboot": []}


@pytest.mark.parametrize("change, verdict", [
    ({}, "ready"),
    ({"error": "HTTPError: 404"}, "probe-error"),
    ({"offerable": False, "reason": "unsigned kernel"}, "not-offerable"),
    ({"compressedSize": int(5.25 * ie.GIB), "minDiskGiB": None}, "too-large"),
    ({"compressedSize": int(5.25 * ie.GIB), "minDiskGiB": 55}, "ready"),
    ({"compressedSize": int(2 * ie.GIB), "minDiskGiB": 65}, "too-large"),
    ({"firstBootReboot": ["bazzite-hardware-setup.service"]}, "ready"),
    ({"migrationTools": {"flatpak": False, "cups": True}}, "missing-migration-tools"),
    ({"migrationTools": {"flatpak": None, "cups": None}}, "ready"),
])
def test_gate(change, verdict):
    assert ie.gate({**PROBE, **change}, 5.0)[0] == verdict


# --- the entry ---------------------------------------------------------------

def item(**extra):
    out = run_select([bootables_entry(**extra)])["candidates"][0]
    return out


def test_make_entry_is_a_valid_experimental_catalog_entry():
    doc = copy.deepcopy(CATALOG)
    entry = ie.make_entry(item(), {**PROBE, "mokEnroll": "universalblue"}, doc)
    assert entry["id"] == "amyos"
    assert entry["platforms"] == {"windows-x86_64": {
        "imageRef": "ghcr.io/astrovm/amyos:fedora", "status": "experimental", "bootloader": "grub2",
        "mokEnroll": "universalblue"}, "linux": {"imageRef": "ghcr.io/astrovm/amyos:fedora"}}
    assert entry["family"] == "fedora"
    doc["entries"].append(entry)
    assert vc.validate(doc, SCHEMA) == []


def test_make_entry_records_the_listing():
    entry = ie.make_entry(item(), PROBE, copy.deepcopy(CATALOG))
    assert entry["listing"] == "astrovm/amyos"
    assert "noListing" not in entry


def test_select_leaves_out_a_listing_the_catalog_has_under_another_ref():
    """The catalog refuses two entries with one listing, so a listing that
    moved to a new tag is not a new system."""
    out = run_select([bootables_entry("ublue-os", "bluefin", "ghcr.io/ublue-os/bluefin:gts")])
    assert (keys(out), out["inCatalog"], out["ineligible"]) == ([], 1, [])


def test_make_entry_leaves_a_composefs_listing_off_linux():
    """The Linux engine refuses a composefs image with no accepted signer."""
    doc = copy.deepcopy(CATALOG)
    entry = ie.make_entry(item(), {**PROBE, "backend": "composefs", "bootloader": "systemd-boot"}, doc)
    assert set(entry["platforms"]) == {"windows-x86_64"}
    doc["entries"].append(entry)
    assert vc.validate(doc, SCHEMA) == []


def test_make_entry_carries_the_probes_min_disk():
    doc = copy.deepcopy(CATALOG)
    entry = ie.make_entry(item(), {**PROBE, "minDiskGiB": 55}, doc)
    assert entry["platforms"]["windows-x86_64"]["minDiskGiB"] == 55
    doc["entries"].append(entry)
    assert vc.validate(doc, SCHEMA) == []
    # Unknown (the probe did not read every layer): no field.
    assert "minDiskGiB" not in ie.make_entry(item(), {**PROBE, "minDiskGiB": None}, copy.deepcopy(CATALOG))["platforms"]["windows-x86_64"]


def test_make_entry_avoids_taken_ids_and_names():
    doc = copy.deepcopy(CATALOG)
    entry = ie.make_entry(item(owner="someone", ident="bluefin", ref="ghcr.io/someone/bluefin:gts", name="Bluefin"),
                          PROBE, doc)
    assert (entry["id"], entry["name"]) == ("someone-bluefin", "Bluefin (someone)")
    doc["entries"].append(entry)
    assert vc.validate(doc, SCHEMA) == []


@pytest.mark.parametrize("base, family", [
    ("Fedora", "fedora"), ("Universal Blue (Fedora)", "fedora"), ("AlmaLinux 10", "el10"),
    ("CentOS Stream 10", "el10"), ("Arch Linux", "arch"), ("Debian", "debian"), ("GNOME OS", "custom"),
])
def test_family(base, family):
    assert ie.family(base) == family


def test_name_takes_the_variant():
    assert ie.entry_name(item(name="Aurora", variant="Developer"), set()) == "Aurora (Developer)"


# --- the files apply writes --------------------------------------------------

PINNED = [
    "catalog/catalog.json",
    "catalog/schema/catalog.schema.json",
    "linux/tunaos_media_writer/data/catalog.json",
    "windows/app/catalog_sync.py",
    "windows/app/data",
    "windows/app/branding",
    "windows/app/catalog_sources_test.go",
    "windows/app/catalog_mok_test.go",
    "windows/tests/unit/mok-enrollment.bats",
    "windows/tests/e2e/e2e-brand.sh",
]


@pytest.fixture
def repo(tmp_path):
    for name in PINNED:
        src, dst = REPO / name, tmp_path / name
        dst.parent.mkdir(parents=True, exist_ok=True)
        (shutil.copytree if src.is_dir() else shutil.copy2)(src, dst)
    return tmp_path


def test_the_pinned_files_still_have_what_apply_edits():
    assert "wantStatuses := map[string]string{" in (REPO / "windows/app/catalog_sources_test.go").read_text()
    assert "needs := map[string]bool{" in (REPO / "windows/app/catalog_mok_test.go").read_text()
    ie.insert_bats_want((REPO / "windows/tests/unit/mok-enrollment.bats").read_text(), "x")


def test_apply_writes_the_entry_and_its_copies(repo):
    probe = {**PROBE, "mokEnroll": "universalblue"}
    out = ie.apply(repo, item(), probe, 5.0)
    assert (out["verdict"], out["id"], out["brand"]) == ("ready", "amyos", "wootc")
    catalog = json.loads((repo / "catalog/catalog.json").read_text())
    assert catalog["entries"][-1]["id"] == "amyos"
    assert vc.validate(catalog, SCHEMA) == []
    assert (repo / "linux/tunaos_media_writer/data/catalog.json").read_bytes() == \
        (repo / "catalog/catalog.json").read_bytes()
    images = json.loads((repo / "windows/app/data/images.json").read_text())
    assert images[-1]["id"] == "amyos" and images[-1]["mokEnroll"] == "universalblue"
    subprocess.run(["python3", str(repo / "windows/app/catalog_sync.py"), "--check"], check=True)
    assert re.search(r'"amyos": +"experimental",', (repo / "windows/app/catalog_sources_test.go").read_text())
    assert '"amyos":' in (repo / "windows/app/catalog_mok_test.go").read_text()
    # Appended last, after whatever entry ends the list today (every intake
    # adds one, so the previous last name is not fixed).
    assert re.search(r'"[a-z0-9-]+", "amyos"\}', (repo / "windows/tests/unit/mok-enrollment.bats").read_text())
    if shutil.which("gofmt"):
        unformatted = subprocess.run(["gofmt", "-l", str(repo / "windows/app")], capture_output=True, text=True)
        assert unformatted.stdout == ""


def test_apply_without_mok_leaves_the_mok_tests(repo):
    before = (repo / "windows/app/catalog_mok_test.go").read_bytes()
    assert ie.apply(repo, item(), PROBE, 5.0)["verdict"] == "ready"
    assert (repo / "windows/app/catalog_mok_test.go").read_bytes() == before


def test_apply_writes_nothing_for_a_gated_image(repo):
    before = (repo / "catalog/catalog.json").read_bytes()
    out = ie.apply(repo, item(), {**PROBE, "minDiskGiB": 65}, 5.0)
    assert out["verdict"] == "too-large"
    assert (repo / "catalog/catalog.json").read_bytes() == before


def test_apply_refuses_an_image_whose_e2e_installer_does_not_offer_it(repo, monkeypatch):
    before = {name: (repo / name).read_bytes() for name in ie.WRITES}
    monkeypatch.setattr(ie, "brand_for", lambda repo, ref: "bluefin")
    out = ie.apply(repo, item(), PROBE, 5.0)
    assert (out["verdict"], out["brand"]) == ("brand-mismatch", "bluefin")
    assert {name: (repo / name).read_bytes() for name in ie.WRITES} == before


def test_a_second_image_from_a_branded_repository_goes_to_the_generic_installer(repo):
    gts = item(owner="ublue-os", ident="bluefin-gts", ref="ghcr.io/ublue-os/bluefin:gts", name="Bluefin GTS")
    out = ie.apply(repo, gts, {**PROBE, "imageRef": "ghcr.io/ublue-os/bluefin:gts"}, 5.0)
    assert (out["verdict"], out["brand"]) == ("ready", "wootc")


def test_apply_refuses_a_probe_of_another_image(repo):
    assert ie.apply(repo, item(), {**PROBE, "imageRef": "ghcr.io/o/x:1"}, 5.0)["verdict"] == "probe-error"


# --- branding ----------------------------------------------------------------

LOGO = "https://raw.githubusercontent.com/astrovm/amyos/669953a4c7fec9ddeb623c816c26261241e8b31c/repo_files/amy-logo-black.png"
LOGO_DARK = "https://raw.githubusercontent.com/astrovm/amyos/669953a4c7fec9ddeb623c816c26261241e8b31c/repo_files/amy-logo-white.png"


def test_a_listing_carries_its_logo_links_and_colour():
    got = ie.listing(bootables_entry(logo=LOGO, logoDark=LOGO_DARK, color="#8F05E0"))
    assert (got["logo"], got["logoDark"], got["color"]) == (LOGO, LOGO_DARK, "#8f05e0")


@pytest.mark.parametrize("bad", [
    "http://raw.githubusercontent.com/a/b/669953a4c7fec9ddeb623c816c26261241e8b31c/l.svg",
    "https://example.com/logo.svg",
    "https://raw.githubusercontent.com/a/b/main/logo.svg",
    "https://raw.githubusercontent.com/a/b/669953a4c7fec9ddeb623c816c26261241e8b31c/logo.gif",
    "https://raw.githubusercontent.com/a/b/669953a4c7fec9ddeb623c816c26261241e8b31c/../x.svg",
    "https://raw.githubusercontent.com/a/b/669953a4c7fec9ddeb623c816c26261241e8b31c/l.svg?x=1",
    7,
])
def test_a_logo_link_outside_the_pattern_is_left_out(bad):
    got = ie.listing(bootables_entry(logo=bad, logoDark=LOGO_DARK, color="blue"))
    assert not {"logo", "logoDark", "color"} & got.keys(), "no dark logo without a logo, no colour that isn't #rrggbb"


def test_make_entry_carries_the_branding():
    doc = copy.deepcopy(CATALOG)
    entry = ie.make_entry(ie.listing(bootables_entry(logo=LOGO, color="#8f05e0")), PROBE, doc)
    assert (entry["logo"], entry["color"]) == (LOGO, "#8f05e0")
    doc["entries"].append(entry)
    assert vc.validate(doc, SCHEMA) == []


def test_refresh_follows_bootables_org():
    doc = copy.deepcopy(CATALOG)
    first = doc["entries"][0]
    ref = first["platforms"]["windows-x86_64"]["imageRef"]
    first["color"] = "#000000"
    changed = ie.refresh_branding({"entries": [bootables_entry(ref=ref, logo=LOGO, color="#112233")]}, doc)
    assert changed == [first["id"]]
    assert (first["logo"], first["color"]) == (LOGO, "#112233")
    keys_in_order = list(first)
    assert keys_in_order.index("logo") == keys_in_order.index("emoji") + 1
    assert ie.refresh_branding({"entries": [bootables_entry(ref=ref, logo=LOGO, color="#112233")]}, doc) == []
    # A listing with no logo takes the entry's away: bootables.org decides.
    assert ie.refresh_branding({"entries": [bootables_entry(ref=ref)]}, doc) == [first["id"]]
    assert "logo" not in first and "color" not in first
