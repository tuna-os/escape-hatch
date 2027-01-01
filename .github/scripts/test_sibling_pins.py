"""sibling_pins.py moves a pin only to an image that passes every check."""

import base64
import copy
import json
import re
import shutil
import tempfile
import unittest
from pathlib import Path

import sibling_pins as pins

ROOT = Path(__file__).resolve().parents[2]
TAG = "ohio-tuna-20991231"
SHA = "a" * 40
MEDIUM = {"size": 4321, "sha256": "sha256:" + "b" * 64}


class FakeRegistry:
    name = "tuna-os/ohio-installer"

    def __init__(self, receipt_digest="sha256:" + "c" * 64, tag=TAG):
        self.config = json.dumps({"sha256": MEDIUM["sha256"], "totalSize": MEDIUM["size"]}).encode()
        layer = {"digest": "sha256:1", "size": 10}
        self.raw = json.dumps({
            "config": {"digest": pins.digest_of(self.config)},
            "layers": [layer, layer, {"digest": "sha256:2", "size": 5}],
            "annotations": {pins.RECEIPT: receipt_digest},
        }).encode()
        self.receipt_digest = receipt_digest
        self.tag = tag

    def tags(self):
        return [self.tag, "ohio-tuna-20200101", "sha256-" + "f" * 64, "ohio-tuna-nvidia-20999999"]

    def manifest(self, ref):
        assert ref == self.tag
        return self.raw

    def blob(self, digest):
        return self.config


def receipt():
    stages = [{"id": "install", "status": "pass"}]
    return {
        "cell": "ohio:tuna", "medium": dict(MEDIUM),
        "lanes": {"cdrom": copy.deepcopy(stages), "usb": copy.deepcopy(stages)},
        "run": {"repository": "tuna-os/ohio", "id": "77",
                "workflow": f"tuna-os/tunaOS/.github/workflows/image-installer.yml@{SHA}"},
    }


class SiblingPins(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for name in (pins.GO, pins.JS, pins.SIGNERS):
            (self.root / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(ROOT / name, self.root / name)
        self.registry = FakeRegistry()
        self.receipt = receipt()
        self.calls = []

    def cosign(self, *args):
        self.calls.append(args)
        statement = {"predicateType": pins.PREDICATE, "predicate": {
            "receiptDigest": self.registry.receipt_digest, "receipt": self.receipt}}
        return json.dumps({"payload": base64.b64encode(json.dumps(statement).encode()).decode()}) + "\n"

    def files(self):
        return [(self.root / name).read_text() for name in (pins.GO, pins.JS)]

    def update(self):
        return pins.update(self.root, "ohio", self.registry, self.cosign)

    def refused(self, message):
        before = self.files()
        with self.assertRaisesRegex(pins.PinError, message):
            self.update()
        self.assertEqual(self.files(), before, "a refused image changed a file")

    def test_moves_every_value_in_both_files(self):
        old = pins.pinned(self.files()[0], "ohio")
        self.assertTrue(self.update()["changed"])
        go, js = self.files()
        new = pins.pinned(go, "ohio")
        self.assertEqual((new["tag"], new["run"]), (TAG, "77"))
        self.assertEqual(new["ManifestDigest"], pins.digest_of(self.registry.raw))
        self.assertEqual(new["SizeBytes"], "4321")
        self.assertEqual(new["CompressedSize"], "15", "a repeated layer is downloaded once")
        self.assertIn(f'"ghcr.io/tuna-os/ohio-installer@{new["ManifestDigest"]}"', go)
        self.assertIn("31 December 2099", go)
        for field in pins.FIELDS:
            self.assertIn(new[field], js)
            for text in (go, js):
                self.assertNotIn(old[field], text)
        self.assertFalse(self.update()["changed"], "a second run finds nothing to do")

    def test_checks_the_signer_policy_of_the_app(self):
        self.update()
        self.assertEqual([c[0] for c in self.calls], ["verify-attestation", "verify", "verify-attestation"])
        for call in self.calls:
            options = dict(zip(call[1:-1:1], call[2::1]))
            self.assertEqual(options["--certificate-github-workflow-repository"], "tuna-os/ohio")
            self.assertEqual(options["--certificate-github-workflow-ref"], "refs/heads/testing")
            self.assertEqual(call[-1], "ghcr.io/tuna-os/ohio-installer@" + pins.digest_of(self.registry.raw))
        self.assertIn(f"https://github.com/{self.receipt['run']['workflow']}", self.calls[1])
        # The same identity rule as siblingSigner.
        go = (ROOT / pins.SIGNERS).read_text()
        self.assertIn(f"`^{pins.IDENTITY}$`", go)

    def test_refuses_a_failed_signature(self):
        def fail(*args):
            raise pins.PinError("cosign failed")
        self.cosign = fail
        self.refused("cosign failed")

    def test_refuses_what_the_receipt_does_not_cover(self):
        for message, change in {
            "not ohio:tuna": lambda r: r.update(cell="ohio:gnome"),
            "the receipt is from": lambda r: r["run"].update(repository="tuna-os/tromso"),
            "names the workflow": lambda r: r["run"].update(workflow="evil/repo/.github/workflows/x.yml@" + SHA),
            "did not pass": lambda r: r["lanes"]["usb"][0].update(status="fail"),
            "boot lanes": lambda r: r["lanes"].pop("usb"),
            "not the medium": lambda r: r["medium"].update(size=1),
        }.items():
            with self.subTest(message):
                self.receipt = receipt()
                change(self.receipt)
                self.refused(message)

    def test_refuses_another_receipt_or_config(self):
        attested, self.registry.receipt_digest = self.registry.receipt_digest, "sha256:" + "d" * 64
        self.refused("no attested receipt")
        self.registry.receipt_digest = attested
        self.registry.config += b" "
        self.refused("another digest")

    def test_refuses_a_wrong_value_beside_the_right_digest(self):
        self.update()
        path = self.root / pins.GO
        path.write_text(path.read_text().replace("4321", "4322"))
        self.refused("wrong values.*SizeBytes")

    def test_never_moves_back(self):
        self.registry = FakeRegistry(tag="ohio-tuna-20200102")
        self.refused("older than the pinned")

    def test_the_committed_pin_is_readable(self):
        pin = pins.pinned((ROOT / pins.GO).read_text(), "ohio")
        self.assertTrue(re.fullmatch(r"ohio-tuna-\d{8}", pin["tag"]))


if __name__ == "__main__":
    unittest.main()
