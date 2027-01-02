"""Behavioral controls for the offline catalog checker and the snapshot pin updater.

Run from windows/:
    python3 -m unittest discover -s app -p catalog_sync_test.py
"""
import copy
from contextlib import redirect_stdout
import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import catalog_sync as catalog

RUN = "https://github.com/tuna-os/wootc/actions/runs/"


def entry(identifier, ref, backend="ostree", bootloader="grub2", status="experimental", evidence=None, **extra):
    offer = {"imageRef": ref, "status": status, "bootloader": bootloader, **extra}
    if evidence:
        offer["evidence"] = {"ref": evidence}
    return {"id": identifier, "name": identifier.title(), "description": f"{identifier} desktop",
            "desktop": "gnome", "family": "el10", "backend": backend,
            "platforms": {catalog.PLATFORM: offer}}


BLUEFIN = entry("bluefin", "ghcr.io/projectbluefin/bluefin:stable", mokEnroll="universalblue")
PROVEN = entry("yellowfin-xfce", "ghcr.io/tuna-os/yellowfin:xfce", status="green", evidence=RUN + "123")
MAC_ONLY = {"id": "grouper-asahi", "name": "Grouper", "description": "Asahi", "desktop": "gnome",
            "family": "debian", "backend": "ostree",
            "platforms": {"macos-arm64": {"imageRef": "ghcr.io/tuna-os/grouper:gnome-asahi", "verified": False,
                                          "stream": "stable", "cosign": {"identity": "x", "issuer": "https://y"}}}}


def shared(*entries):
    return {"schemaVersion": 1, "trustedSigners": [], "entries": list(entries)}


def target(variant, flavor, platform="linux/amd64", available=True, scope="generic", facts=None, tag=None):
    tag = flavor if tag is None else tag
    return {"targetKey": f"{variant}:{flavor}:{platform}",
            "target": {"variant": variant, "flavor": flavor, "platform": platform, "hardwareScope": scope},
            "availability": {"available": available},
            "publication": {"ref": f"ghcr.io/tuna-os/{variant}:{tag}",
                            "repository": f"ghcr.io/tuna-os/{variant}", "tag": tag},
            "facts": {"hasSdBoot": False, "repoFamily": "fedora", **(facts or {})}}


SNAPSHOT = {"kind": "catalog-snapshot", "schemaVersion": 1, "generatedAt": "2026-11-20T00:00:00Z",
            "snapshotDigest": "sha256:" + "a" * 64,
            "targets": [target("yellowfin", "xfce"), target("yellowfin", "gnome")]}


class CatalogProjectionTests(unittest.TestCase):
    def test_windows_offers_become_wootc_images_in_catalog_order(self):
        images = catalog.resolve(shared(BLUEFIN, MAC_ONLY, PROVEN))
        self.assertEqual([image["id"] for image in images], ["bluefin", "yellowfin-xfce"])
        self.assertEqual(list(images[0]), ["id", "name", "desktop", "imageRef", "description", "bootloader",
                                           "composeFs", "family", "status", "mokEnroll"])
        self.assertEqual((images[0]["mokEnroll"], images[0]["composeFs"]), ("universalblue", False))
        self.assertNotIn("evidence", images[1])

    def test_min_disk_is_carried_only_when_the_offer_sets_it(self):
        big = entry("aurora-dx", "ghcr.io/ublue-os/aurora-dx:stable", minDiskGiB=45)
        images = catalog.resolve(shared(big, PROVEN))
        self.assertEqual(images[0]["minDiskGiB"], 45)
        self.assertEqual(list(images[0])[-1], "minDiskGiB")
        self.assertNotIn("minDiskGiB", images[1])

    def test_a_held_entry_is_not_offered(self):
        held = dict(entry("ohio-nvidia", "ghcr.io/tuna-os/ohio-nvidia:stable"), held="no :stable tag yet")
        self.assertEqual([image["id"] for image in catalog.resolve(shared(BLUEFIN, held))], ["bluefin"])

    def test_composefs_backend_maps_to_composefs_flag(self):
        dakota = entry("dakota", "ghcr.io/projectbluefin/dakota:stable", backend="composefs",
                       bootloader="systemd-boot")
        self.assertTrue(catalog.resolve(shared(dakota))[0]["composeFs"])

    def test_unsupported_boot_stack_is_rejected(self):
        for backend, bootloader in (("ostree", "systemd-boot"), ("composefs", "grub2"), ("ostree", "auto")):
            with self.subTest(backend=backend, bootloader=bootloader), \
                    self.assertRaisesRegex(ValueError, "conflicts with source backend"):
                catalog.resolve(shared(entry("x", "ghcr.io/a/b:c", backend=backend, bootloader=bootloader)))

    def test_identity_rules(self):
        for doc, message in (
                (shared(entry("x", "quay.io/a/b:c")), "only ghcr.io"),
                (shared(BLUEFIN, entry("bluefin", "ghcr.io/a/b:c")), "duplicate wootc catalog ID"),
                (shared(BLUEFIN, entry("other", BLUEFIN["platforms"][catalog.PLATFORM]["imageRef"])),
                 "duplicate wootc image reference"),
                (shared(entry("x", "ghcr.io/a/b:c", status="green")), "green without evidence"),
                (shared(MAC_ONLY), "no windows-x86_64 offers"),
                (dict(shared(BLUEFIN), schemaVersion=2), "unsupported shared catalog")):
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                catalog.resolve(doc)

    def test_only_installer_runs_count_as_install_proof(self):
        for ref, run in ((RUN + "7", 7), ("https://github.com/tuna-os/media-writer/actions/runs/8", 8),
                         ("https://github.com/tuna-os/tunaOS/actions/runs/9", None),
                         ("https://github.com/tuna-os/wootc/issues/9", None)):
            with self.subTest(ref=ref):
                self.assertEqual(catalog.install_run({"evidence": {"ref": ref}}), run)


class SnapshotCandidateTests(unittest.TestCase):
    def refs(self, *targets):
        snapshot = dict(SNAPSHOT, targets=list(targets))
        return [candidate["imageRef"] for candidate in catalog.snapshot_candidates(snapshot)]

    def test_only_generic_available_amd64_flavors_are_candidates(self):
        hardware = [target("bonito", flavor) for flavor in (
            "gnome-nvidia", "base-hwe", "kde-cachyos", "gnome-asahi", "gnome-x13s", "gnome-t2", "gnome-zfs",
            "kde-nvidia-hwe")]
        others = [target("bonito", "kde", platform="linux/arm64"), target("bonito", "niri", available=False),
                  target("bonito", "cosmic", scope="apple-t2")]
        self.assertEqual(self.refs(*hardware, *others, target("bonito", "gnome"),
                                   target("bonito-rawhide", "gnome", tag="gnome-rawhide")),
                         ["ghcr.io/tuna-os/bonito:gnome", "ghcr.io/tuna-os/bonito-rawhide:gnome-rawhide"])

    def test_publication_ref_is_the_image_identity(self):
        bad = target("bonito", "gnome")
        bad["publication"]["ref"] = "ghcr.io/tuna-os/bonito:kde"
        with self.assertRaisesRegex(ValueError, "invalid publication"):
            self.refs(bad)
        foreign = target("bonito", "gnome")
        foreign["publication"] = {"ref": "ghcr.io/other/bonito:gnome", "repository": "ghcr.io/other/bonito",
                                  "tag": "gnome"}
        with self.assertRaisesRegex(ValueError, "invalid publication"):
            self.refs(foreign)
        with self.assertRaisesRegex(ValueError, "duplicate"):
            self.refs(target("bonito", "gnome"), target("bonito", "gnome"))

    def test_backend_comes_only_from_the_observed_fact(self):
        self.assertIsNone(catalog.snapshot_backend({"hasSdBoot": True, "repoFamily": "arch"}))
        self.assertIsNone(catalog.snapshot_backend({"hasSdBoot": False, "repoFamily": "fedora"}))
        for value in ("ostree", "composefs"):
            self.assertEqual(catalog.snapshot_backend({"hasSdBoot": False, catalog.SNAPSHOT_BACKEND_FACT: value}),
                             value)
        for value in ("grub2", "", True):
            with self.assertRaisesRegex(ValueError, "unknown snapshot"):
                catalog.snapshot_backend({catalog.SNAPSHOT_BACKEND_FACT: value})

    def test_unsupported_snapshot_schema_fails_closed(self):
        for change in ({"schemaVersion": 2}, {"kind": "other"}, {"targets": []}):
            with self.assertRaises(ValueError):
                catalog.snapshot_candidates(dict(SNAPSHOT, **change))


class ProvenOnlyBrandTests(unittest.TestCase):
    def brand(self, *entries, snapshot=SNAPSHOT):
        return catalog.tunaos_catalog(catalog.snapshot_candidates(snapshot),
                                      catalog.resolve_entries(shared(*entries)))

    def test_only_tunaos_images_with_a_passing_install_run_are_shown(self):
        tunaos_run = entry("yellowfin-gnome", "ghcr.io/tuna-os/yellowfin:gnome", status="green",
                           evidence="https://github.com/tuna-os/tunaOS/actions/runs/5")
        shown = self.brand(tunaos_run, PROVEN)
        self.assertEqual([image["id"] for image in shown], ["yellowfin-xfce"])
        self.assertNotIn("evidence", shown[0])
        with self.assertRaisesRegex(ValueError, "no TunaOS snapshot candidate"):
            self.brand(BLUEFIN, tunaos_run)

    def test_other_shared_offers_follow_the_tunaos_images_in_catalog_order(self):
        # The shared catalog is where the Bootables intake lands; the TunaOS
        # installer offers those systems after its own, with their own status.
        intake = entry("amyos", "ghcr.io/astrovm/amyos:fedora", status="green", evidence=RUN + "7")
        aurora = entry("aurora", "ghcr.io/ublue-os/aurora:stable", status="green", evidence=RUN + "8")
        shown = self.brand(intake, PROVEN, aurora)
        self.assertEqual([image["id"] for image in shown], ["yellowfin-xfce", "amyos", "aurora"])

    def test_experimental_offers_follow_the_green_ones_and_keep_their_status(self):
        # "Show untested systems" (#313) needs them in the brand catalog (#605). A
        # TunaOS one needs no install run and no snapshot target: it claims none.
        ohio = entry("ohio", "ghcr.io/tuna-os/ohio:stable", backend="composefs", bootloader="systemd-boot")
        aurora = entry("aurora", "ghcr.io/ublue-os/aurora:stable", status="green", evidence=RUN + "8")
        held = dict(entry("ohio-nvidia", "ghcr.io/tuna-os/ohio-nvidia:stable"), held="no :stable tag yet")
        shown = self.brand(BLUEFIN, ohio, held, PROVEN, aurora)
        self.assertEqual([(image["id"], image["status"]) for image in shown],
                         [("yellowfin-xfce", "green"), ("aurora", "green"),
                          ("bluefin", "experimental"), ("ohio", "experimental")])

    def test_proven_image_missing_from_the_snapshot_fails_closed(self):
        snapshot = dict(SNAPSHOT, targets=[target("yellowfin", "xfce", available=False), target("yellowfin", "gnome")])
        with self.assertRaisesRegex(ValueError, "not a generic amd64 target"):
            self.brand(PROVEN, snapshot=snapshot)

    def test_snapshot_backend_must_agree_with_reviewed_backend(self):
        for backend, ok in (("ostree", True), ("composefs", False)):
            snapshot = dict(SNAPSHOT, targets=[target("yellowfin", "xfce",
                                                      facts={catalog.SNAPSHOT_BACKEND_FACT: backend})])
            if ok:
                self.assertEqual(len(self.brand(PROVEN, snapshot=snapshot)), 1)
            else:
                with self.assertRaisesRegex(ValueError, "conflicts with reviewed backend"):
                    self.brand(PROVEN, snapshot=snapshot)


class CatalogCommandTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name) / "windows"
        self.data = self.root / "app/data"
        self.data.mkdir(parents=True)
        self.brand = self.root / catalog.TUNAOS_BRAND_CATALOG
        self.brand.parent.mkdir(parents=True)
        self.shared_path = self.root.parent / "catalog" / "catalog.json"
        self.shared_path.parent.mkdir()
        self.apps_path = self.root.parent / "bootc-migrate" / "catalog" / "apps.json"
        self.apps_path.parent.mkdir(parents=True)
        self.apps_path.write_bytes(b'{"version": 1, "applications": []}\n')
        self.macos_apps = self.root.parent / catalog.MACOS_APP_CATALOG
        self.macos_apps.parent.mkdir(parents=True)
        self.macos_apps.write_bytes(self.apps_path.read_bytes())
        self.doc = shared(BLUEFIN, MAC_ONLY, PROVEN)
        snapshot_raw = catalog.render(SNAPSHOT)
        self.shared_path.write_bytes(catalog.render(self.doc))
        for name, content in {
            "catalog-provenance.json": catalog.render({"tunaosSnapshot": catalog.snapshot_pin(snapshot_raw)}),
            "images.json": catalog.render(catalog.resolve(self.doc)),
            catalog.APP_CATALOG_FILE: self.apps_path.read_bytes(),
            catalog.SNAPSHOT_FILE: snapshot_raw,
        }.items():
            (self.data / name).write_bytes(content)
        self.brand.write_bytes(catalog.render(catalog.tunaos_catalog(
            catalog.snapshot_candidates(SNAPSHOT), catalog.resolve_entries(self.doc))))

    def snapshot(self):
        files = {path.name: path.read_bytes() for path in self.data.iterdir()}
        files["brand"] = self.brand.read_bytes()
        files["macos-apps"] = self.macos_apps.read_bytes()
        return files

    def command(self, *args):
        with redirect_stdout(io.StringIO()):
            return catalog.main(["--root", str(self.root), *args])

    def test_check_reads_the_sibling_shared_catalog_offline_and_read_only(self):
        before = self.snapshot()
        with patch.object(catalog, "urlopen", side_effect=AssertionError("offline check fetched network")):
            self.assertEqual(self.command("--check"), 0)
        self.assertEqual(self.snapshot(), before)

    def test_generated_drift_is_rejected_without_writing(self):
        (self.data / "images.json").write_bytes(b"[]\n")
        before = self.snapshot()
        with self.assertRaisesRegex(ValueError, "generated images.json drift"):
            self.command("--check")
        self.assertEqual(self.snapshot(), before)

    def test_brand_catalog_drift_is_rejected_without_writing(self):
        self.brand.write_bytes(b"[]\n")
        before = self.snapshot()
        with self.assertRaisesRegex(ValueError, "branding/tunaos/images.json drift"):
            self.command("--check")
        self.assertEqual(self.snapshot(), before)

    def test_unregenerated_shared_catalog_edit_fails_the_check(self):
        doc = copy.deepcopy(self.doc)
        doc["entries"][0]["name"] = "Renamed upstream"
        self.shared_path.write_bytes(catalog.render(doc))
        with self.assertRaisesRegex(ValueError, "generated images.json drift"):
            self.command("--check")

    def test_shared_catalog_edits_regenerate_only_the_derived_artifacts(self):
        doc = copy.deepcopy(self.doc)
        doc["entries"][0]["name"] = "Reviewed local name"
        self.shared_path.write_bytes(catalog.render(doc))
        before = self.snapshot()
        self.assertEqual(self.command(), 0)
        after = self.snapshot()
        self.assertEqual({key for key in before if before[key] != after[key]}, {"images.json", "brand"})
        doc["entries"][2]["name"] = "Proven local name"
        self.shared_path.write_bytes(catalog.render(doc))
        self.assertEqual(self.command(), 0)
        self.assertEqual(json.loads(self.brand.read_bytes())[0]["name"], "Proven local name")
        self.assertEqual(json.loads(after["images.json"])[0]["name"], "Reviewed local name")

    def test_app_catalog_drift_from_the_shared_apps_json_fails_the_check(self):
        self.apps_path.write_bytes(b'{"version": 1, "applications": [{"id": "gimp"}]}\n')
        before = self.snapshot()
        with self.assertRaisesRegex(ValueError, "app-catalog.json drift"):
            self.command("--check")
        self.assertEqual(self.snapshot(), before)
        (self.data / catalog.APP_CATALOG_FILE).write_bytes(b"{}\n")
        with self.assertRaisesRegex(ValueError, "app-catalog.json drift"):
            self.command("--check")

    def test_a_missing_app_catalog_copy_fails_the_check(self):
        (self.data / catalog.APP_CATALOG_FILE).unlink()
        with self.assertRaises(OSError):
            self.command("--check")

    def test_regenerating_copies_the_shared_apps_json_byte_for_byte(self):
        self.apps_path.write_bytes(b'{"version": 1,\n "applications": [{"id": "gimp"}]}\n')
        self.assertEqual(self.command(), 0)
        self.assertEqual((self.data / catalog.APP_CATALOG_FILE).read_bytes(), self.apps_path.read_bytes())
        self.assertEqual(self.command("--check"), 0)

    def test_macos_app_catalog_drift_fails_the_check_without_writing(self):
        self.macos_apps.write_bytes(b'{"version": 1, "applications": [{"id": "gimp"}]}\n')
        before = self.snapshot()
        with self.assertRaisesRegex(ValueError, "Bootsahi .*apps.json drift"):
            self.command("--check")
        self.assertEqual(self.snapshot(), before)

    def test_a_missing_macos_app_catalog_copy_fails_the_check(self):
        self.macos_apps.unlink()
        with self.assertRaises(OSError):
            self.command("--check")

    def test_regenerating_copies_the_shared_apps_json_to_the_macos_app(self):
        self.apps_path.write_bytes(b'{"version": 1,\n "applications": [{"id": "gimp"}]}\n')
        self.assertEqual(self.command(), 0)
        self.assertEqual(self.macos_apps.read_bytes(), self.apps_path.read_bytes())
        self.assertEqual(self.command("--check"), 0)

    def test_tunaos_snapshot_pin_drift_is_rejected(self):
        changed = dict(SNAPSHOT, generatedAt="2026-11-21T00:00:00Z")
        (self.data / catalog.SNAPSHOT_FILE).write_bytes(catalog.render(changed))
        with self.assertRaisesRegex(ValueError, "TunaOS snapshot drifted"):
            self.command("--check")

    def test_provenance_holds_only_the_snapshot_pin(self):
        pin = json.loads((self.data / "catalog-provenance.json").read_bytes())
        (self.data / "catalog-provenance.json").write_bytes(catalog.render(dict(pin, revision="1" * 40)))
        with self.assertRaisesRegex(ValueError, "exactly the tunaosSnapshot pin"):
            self.command("--check")

    def test_snapshot_update_pins_exact_bytes_and_regenerates_brand(self):
        snapshot = dict(SNAPSHOT, generatedAt="2026-11-21T00:00:00Z", snapshotDigest="sha256:" + "b" * 64,
                        targets=[target("yellowfin", "xfce"), target("skipjack", "gnome")])
        raw = json.dumps(snapshot).encode()
        with patch.object(catalog, "urlopen", return_value=io.BytesIO(raw)) as fetch:
            self.assertEqual(self.command("--snapshot"), 0)
        self.assertEqual(fetch.call_args.args[0].full_url, catalog.SNAPSHOT_URL)
        self.assertEqual((self.data / catalog.SNAPSHOT_FILE).read_bytes(), raw)
        pin = json.loads((self.data / "catalog-provenance.json").read_bytes())["tunaosSnapshot"]
        self.assertEqual((pin["generatedAt"], pin["snapshotDigest"], pin["sha256"]),
                         (snapshot["generatedAt"], snapshot["snapshotDigest"], hashlib.sha256(raw).hexdigest()))
        self.assertEqual(self.command("--check"), 0)

    def test_snapshot_update_that_drops_a_proven_image_writes_nothing(self):
        snapshot = dict(SNAPSHOT, targets=[target("yellowfin", "gnome")])
        before = self.snapshot()
        with patch.object(catalog, "urlopen", return_value=io.BytesIO(catalog.render(snapshot))):
            with self.assertRaisesRegex(ValueError, "not a generic amd64 target"):
                self.command("--snapshot")
        self.assertEqual(self.snapshot(), before)

    def test_candidates_list_proof_and_unknown_backend(self):
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(catalog.main(["--root", str(self.root), "--candidates"]), 0)
        self.assertEqual(output.getvalue().splitlines(), [
            "yellowfin:xfce:linux/amd64\tghcr.io/tuna-os/yellowfin:xfce\tunknown\tproven:123",
            "yellowfin:gnome:linux/amd64\tghcr.io/tuna-os/yellowfin:gnome\tunknown\tunproven",
        ])


if __name__ == "__main__":
    unittest.main()
