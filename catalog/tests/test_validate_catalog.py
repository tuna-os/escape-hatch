"""Each test breaks one safety rule in a known-good catalog and expects a failure.

A validator that never fails proves nothing, so the first test pins the real
catalog as valid and every other test mutates a copy of it.
"""
import copy
import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("validate_catalog", ROOT / "scripts" / "validate-catalog.py")
vc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(vc)

SCHEMA = json.loads((ROOT / "schema" / "catalog.schema.json").read_text())
CATALOG = json.loads((ROOT / "catalog.json").read_text())


def entry(doc, eid):
    return next(e for e in doc["entries"] if e["id"] == eid)


@pytest.fixture
def doc():
    return copy.deepcopy(CATALOG)


def errors(doc):
    return vc.validate(doc, SCHEMA)


def test_shipped_catalog_is_valid():
    assert errors(copy.deepcopy(CATALOG)) == []


def test_bluefin_names_follow_upstream():
    """Upstream calls the Dakota image Bluefin and the Fedora image Bluefin
    Classic. The ids stay: links and evidence use them."""
    names = {e["id"]: e["name"] for e in CATALOG["entries"]}
    assert {i: names[i] for i in ("bluefin", "bluefin-nvidia-open", "dakota", "dakota-nvidia")} == {
        "bluefin": "Bluefin Classic",
        "bluefin-nvidia-open": "Bluefin Classic (NVIDIA)",
        "dakota": "Bluefin",
        "dakota-nvidia": "Bluefin (NVIDIA)",
    }
    assert [e["id"] for e in CATALOG["entries"] if "Dakota" in e["name"] + e["description"]] == []


def test_dakota_images_do_not_claim_a_fedora_base():
    """Dakota is built on GNOME OS, as Ohio is. Every picker shows `base`."""
    bases = {e["id"]: e["base"] for e in CATALOG["entries"]}
    assert bases["dakota"] == bases["dakota-nvidia"] == bases["ohio"]
    assert "Fedora" not in bases["dakota"]


@pytest.mark.parametrize("path", [
    "bootc-migrate/README.md",
    "bootc-migrate/CONTRIBUTING.md",
    "bootc-migrate/docs/filesystem-support.md",
    "bootc-migrate/justfile",
    "docs/migrators.md",
    "macos/README.md",
    "macos/docs/gui-walkthrough.md",
    "windows/README.md",
    "windows/docs/user-guide.md",
    "windows/pages/mok/index.html",
    "macos/macos-app/Bootsahi/Sources/Bootsahi/Views/ModeChooserView.swift",
])
def test_user_docs_do_not_name_a_system_the_pickers_lack(path):
    """No picker shows "Dakota", so a guide that names it sends users to a
    row that does not exist. Image references (lower case) stay."""
    lines = (ROOT.parent / path).read_text(encoding="utf-8").splitlines()
    assert [n for n, line in enumerate(lines, 1) if "Dakota" in line] == []


def test_shipped_catalog_serves_every_platform_from_shared_entries():
    platforms = [set(e["platforms"]) for e in CATALOG["entries"]]
    assert any("windows-x86_64" in p for p in platforms)
    assert any("macos-arm64" in p for p in platforms)
    assert any("linux" in p for p in platforms)
    assert any(p == {"windows-x86_64", "macos-arm64", "linux"} for p in platforms)


def test_green_windows_entry_without_evidence_is_rejected(doc):
    del entry(doc, "bazzite")["platforms"]["windows-x86_64"]["evidence"]
    assert any("evidence" in e for e in errors(doc))


def test_verified_macos_entry_without_evidence_is_rejected(doc):
    del entry(doc, "grouper-gnome")["platforms"]["macos-arm64"]["evidence"]
    assert any("evidence" in e for e in errors(doc))


def test_verified_macos_entry_needs_a_pass_rate(doc):
    del entry(doc, "grouper-gnome")["platforms"]["macos-arm64"]["evidence"]["passRate"]
    assert any("passRate" in e for e in errors(doc))


@pytest.mark.parametrize("rate", ["36/37", "0/0", "37/36"])
def test_partial_pass_rate_is_not_a_clean_pass(doc, rate):
    entry(doc, "grouper-gnome")["platforms"]["macos-arm64"]["evidence"]["passRate"] = rate
    assert any("not a clean pass" in e for e in errors(doc))


def test_flipping_verified_alone_is_rejected(doc):
    # The #70 failure: an unverified entry flipped to true with nothing else changed.
    mac = entry(doc, "bonito-gnome")["platforms"]["macos-arm64"]
    mac["verified"] = False
    del mac["evidence"]
    assert errors(doc) == []  # unverified without evidence is legal...
    mac["verified"] = True
    assert errors(doc) != []  # ...flipping it alone is not


def test_untrusted_cosign_signer_is_rejected(doc):
    entry(doc, "grouper-gnome")["platforms"]["macos-arm64"]["cosign"]["identity"] = "https://example.com/other@refs/heads/main"
    assert any("trustedSigners" in e for e in errors(doc))


def test_explicit_latest_tag_is_accepted(doc):
    entry(doc, "bluefin")["platforms"]["windows-x86_64"]["imageRef"] = "ghcr.io/projectbluefin/bluefin:latest"
    assert errors(doc) == []


def test_bare_name_without_a_tag_is_rejected(doc):
    entry(doc, "bluefin")["platforms"]["windows-x86_64"]["imageRef"] = "ghcr.io/projectbluefin/bluefin"
    assert errors(doc)


def test_untagged_ref_is_rejected(doc):
    entry(doc, "bluefin")["platforms"]["windows-x86_64"]["imageRef"] = "ghcr.io/projectbluefin/bluefin"
    assert errors(doc) != []


def test_duplicate_id_is_rejected(doc):
    doc["entries"].append(copy.deepcopy(entry(doc, "bluefin")))
    assert any("duplicate id" in e for e in errors(doc))


def test_same_ref_under_two_ids_on_one_platform_is_rejected(doc):
    other = copy.deepcopy(entry(doc, "bluefin"))
    other["id"] = "bluefin-copy"
    doc["entries"].append(other)
    assert any("already offered" in e for e in errors(doc))


def test_unknown_status_is_rejected(doc):
    entry(doc, "bluefin")["platforms"]["windows-x86_64"]["status"] = "stable"
    assert errors(doc) != []


def test_entry_with_no_platform_is_rejected(doc):
    entry(doc, "bluefin")["platforms"] = {}
    assert errors(doc) != []


def test_shipped_catalog_lists_proven_entries_first():
    ranks = [vc.offer_rank(e) for e in CATALOG["entries"]]
    assert ranks == sorted(ranks)
    assert ranks[0] == 0 and ranks[-1] == 2


def test_experimental_entry_before_a_green_one_is_rejected(doc):
    ohio = entry(doc, "ohio")
    doc["entries"].remove(ohio)
    doc["entries"].insert(0, ohio)
    assert "bluefin: listed after a less proven entry (green after experimental)" in "\n".join(errors(doc))


def test_verified_macos_entry_sorts_between_green_and_experimental(doc):
    windows = entry(doc, "grouper-gnome")["platforms"]["windows-x86_64"]
    windows["status"] = "experimental"
    del windows["evidence"]
    assert "flounder-gnome-sid: listed after a less proven entry (green after verified)" in "\n".join(errors(doc))
    grouper = entry(doc, "grouper-gnome")
    doc["entries"].remove(grouper)
    doc["entries"].insert(next(i for i, e in enumerate(doc["entries"]) if vc.offer_rank(e) == 2), grouper)
    assert errors(doc) == []


def test_cli_exit_codes(tmp_path, doc):
    good = tmp_path / "good.json"
    good.write_text(json.dumps(doc))
    assert vc.main(["x", str(good)]) == 0
    entry(doc, "bluefin")["platforms"]["windows-x86_64"]["imageRef"] = "ghcr.io/a/b"
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps(doc))
    assert vc.main(["x", str(bad)]) == 1
    assert vc.main(["x", str(tmp_path / "missing.json")]) == 2


# One title per system (README.md "Display names").
def test_shared_desktop_without_distinguisher_is_rejected(doc):
    del entry(doc, "bonito-gnome")["distinguisher"]
    assert any(e.startswith("bonito-gnome:") and "distinguisher" in e for e in errors(doc))


def test_two_images_with_one_distinguisher_are_rejected(doc):
    entry(doc, "grouper-gnome")["distinguisher"] = entry(doc, "bonito-gnome")["distinguisher"]
    assert any("bonito-gnome" in e and "grouper-gnome" in e for e in errors(doc))


def test_distinguisher_on_a_unique_desktop_is_rejected(doc):
    entry(doc, "ohio")["distinguisher"] = "GNOME OS"
    assert any(e.startswith("ohio:") for e in errors(doc))


def test_distinguisher_on_another_product_is_rejected(doc):
    entry(doc, "bluefin")["distinguisher"] = "Fedora"
    assert any(e.startswith("bluefin:") for e in errors(doc))


def test_code_name_in_distinguisher_is_rejected(doc):
    entry(doc, "bonito-gnome")["distinguisher"] = "Bonito"
    assert any(e.startswith("bonito-gnome:") for e in errors(doc))


def test_shipped_titles_are_unique():
    titles = [(e.get("desktopName") or e["name"], e.get("distinguisher")) if vc.is_tunaos(e) else e["name"]
              for e in CATALOG["entries"]]
    assert len(titles) == len(set(titles))


def test_windows_min_disk_is_accepted(doc):
    entry(doc, "bazzite")["platforms"]["windows-x86_64"]["minDiskGiB"] = 45
    assert errors(doc) == []


@pytest.mark.parametrize("value", [19, 0, -5, 4096, 45.5, "45", None, True])
def test_windows_min_disk_out_of_range_or_not_an_integer_is_rejected(doc, value):
    entry(doc, "bazzite")["platforms"]["windows-x86_64"]["minDiskGiB"] = value
    assert any("minDiskGiB" in e for e in errors(doc))


def test_min_disk_belongs_to_the_windows_offer_only(doc):
    entry(doc, "bazzite")["platforms"]["linux"]["minDiskGiB"] = 45
    assert any("minDiskGiB" in e for e in errors(doc))


def test_held_entry_needs_a_reason(doc):
    entry(doc, "ohio-nvidia")["held"] = ""
    assert any("held" in e for e in errors(doc))


def test_held_entry_cannot_claim_proof(doc):
    # A proven image is not one that waits for its first tag.
    entry(doc, "bluefin")["held"] = "waits for a tag"
    assert vc.rule_errors(doc)


def test_ohio_nvidia_is_an_experimental_twin_of_ohio():
    base, nvidia = entry(CATALOG, "ohio"), entry(CATALOG, "ohio-nvidia")
    assert "held" not in nvidia
    assert {o["imageRef"] for o in nvidia["platforms"].values()} == {"ghcr.io/tuna-os/ohio-nvidia:stable"}
    assert nvidia["platforms"]["windows-x86_64"]["status"] == "experimental"
    assert (nvidia["backend"], nvidia["desktop"]) == (base["backend"], base["desktop"])


# The ids that links (`migrate?image=ID`) and policies use. They never change.
SHIPPED_IDS = """
    bluefin yellowfin-gnome yellowfin-kde bonito-gnome bonito-kde yellowfin-xfce bonito-niri skipjack-gnome
    albacore-gnome aurora bazzite grouper-gnome flounder-gnome-sid dakota dakota-nvidia ohio ohio-nvidia bonito-xfce
    marlin-niri marlin-gnome bazzite-nvidia-open bazzite-nvidia bazzite-deck flounder-gnome bluefin-lts
    bluefin-nvidia-open aurora-dx razorfin razorfin-dx
""".split()


def test_shipped_ids_are_all_still_present():
    assert set(SHIPPED_IDS) - {e["id"] for e in CATALOG["entries"]} == set()


def test_entry_without_a_listing_or_a_reason_is_refused(doc):
    e = entry(doc, "bluefin")
    e.pop("listing", None)
    e.pop("noListing", None)
    assert errors(doc)


def test_entry_with_both_a_listing_and_a_reason_is_refused(doc):
    entry(doc, "bluefin").update(listing="ublue-os/bluefin", noListing="Not listed.")
    assert errors(doc)


@pytest.mark.parametrize("key", ["bluefin", "ublue-os/", "/bluefin", "ublue-os/Bluefin", "a/b/c", "ublue-os/bluefin\n"])
def test_malformed_listing_is_refused(doc, key):
    e = entry(doc, "bluefin")
    e.pop("noListing", None)
    e["listing"] = key
    assert errors(doc)


def test_empty_reason_is_refused(doc):
    e = entry(doc, "bluefin")
    e.pop("listing", None)
    e["noListing"] = ""
    assert errors(doc)


def test_two_entries_with_the_same_listing_are_refused(doc):
    for eid in ("bluefin", "aurora"):
        entry(doc, eid).pop("noListing", None)
        entry(doc, eid)["listing"] = "ublue-os/bluefin"
    assert any("listing ublue-os/bluefin" in e for e in errors(doc))


RUN = "https://github.com/tuna-os/escape-hatch/actions/runs/1"


def test_a_linux_result_names_its_kind_of_computer_and_its_run(doc):
    entry(doc, "bluefin")["platforms"]["linux"]["proven"] = [{"host": "bootc", "ref": RUN}]
    assert errors(doc) == []


@pytest.mark.parametrize("result", [
    {"host": "windows", "ref": RUN},
    {"host": "bootc"},
    {"ref": RUN},
    {"host": "bootc", "ref": RUN, "date": "2026-12-30"},
])
def test_an_incomplete_or_unknown_linux_result_is_rejected(doc, result):
    entry(doc, "bluefin")["platforms"]["linux"]["proven"] = [result]
    assert errors(doc)


def test_offered_systems_are_never_called_experimental():
    """An untested system reads "Not tested" (#941). The status value keeps the
    word; no name or description a person reads has it."""
    texts = {
        (e["id"], where, key): block.get(key, "")
        for e in CATALOG["entries"] if "held" not in e
        for where, block in [("entry", e), *e["platforms"].items()]
        for key in ("name", "description")
    }
    assert [k for k, v in texts.items() if "experimental" in v.lower()] == []
