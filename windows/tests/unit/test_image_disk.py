#!/usr/bin/env python3
"""The E2E disk sizes an image gets from its catalog minDiskGiB."""
import base64
import importlib.util
import json
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
HELPER = ROOT / 'tests/e2e/image_disk.py'
BUILDER = ROOT / 'tests/e2e/gui-drive-directive.py'
spec = importlib.util.spec_from_file_location('image_disk', HELPER)
disk = importlib.util.module_from_spec(spec)
spec.loader.exec_module(disk)
BIG = 'ghcr.io/example/big:stable'
SMALL = 'ghcr.io/example/small:stable'


class ImageDiskTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.catalog = Path(self.dir.name) / 'images.json'
        self.catalog.write_text(json.dumps([
            {'id': 'big', 'imageRef': BIG, 'minDiskGiB': 45},
            {'id': 'small', 'imageRef': SMALL},
            {'id': 'odd', 'imageRef': 'ghcr.io/example/odd:1', 'minDiskGiB': '45'},
        ]))

    def tearDown(self):
        self.dir.cleanup()

    def test_min_reads_the_catalog_and_ignores_what_is_not_a_size(self):
        self.assertEqual(disk.min_disk_gib(BIG, self.catalog), 45)
        self.assertEqual(disk.min_disk_gib(SMALL, self.catalog), 0)
        self.assertEqual(disk.min_disk_gib('ghcr.io/example/odd:1', self.catalog), 0)
        self.assertEqual(disk.min_disk_gib('ghcr.io/example/absent:1', self.catalog), 0)
        self.assertEqual(disk.min_disk_gib(BIG, Path(self.dir.name) / 'missing.json'), 0)

    def test_linux_disk_is_the_larger_of_default_and_minimum(self):
        self.assertEqual(disk.linux_disk_gib(BIG, 30, self.catalog), 45)
        self.assertEqual(disk.linux_disk_gib(BIG, 60, self.catalog), 60)
        self.assertEqual(disk.linux_disk_gib(SMALL, 30, self.catalog), 30)

    def test_guest_disk_holds_windows_the_linux_disk_and_the_working_space(self):
        self.assertEqual(disk.guest_disk_gib(SMALL, 35, self.catalog), 0)
        guest = disk.guest_disk_gib(BIG, 45, self.catalog)
        self.assertEqual(guest % 10, 0)
        self.assertGreaterEqual(guest, disk.WINDOWS_GIB + 45 + disk.WORKING_SPACE_GIB)
        # More than the 80G base image the default runs restore.
        self.assertGreater(guest, 80)

    def test_shipped_catalog_sizes_are_whole_and_at_least_the_floor(self):
        for entry in json.loads(disk.CATALOG.read_text()):
            if 'minDiskGiB' in entry:
                self.assertIsInstance(entry['minDiskGiB'], int)
                self.assertGreaterEqual(entry['minDiskGiB'], 20)

    def test_cli(self):
        result = subprocess.run(['python3', str(HELPER), 'linux', 'ghcr.io/example/absent:1', '35'],
                                text=True, capture_output=True)
        self.assertEqual((result.returncode, result.stdout.strip()), (0, '35'))
        self.assertEqual(subprocess.run(['python3', str(HELPER), 'bogus'], capture_output=True).returncode, 2)

    def test_directive_uses_the_image_minimum(self):
        shipped = [e for e in json.loads(disk.CATALOG.read_text()) if e.get('minDiskGiB', 0) > 30]
        if not shipped:
            self.skipTest('no shipped image needs more than the 30 GB directive disk')
        image = shipped[0]['imageRef']
        result = subprocess.run(['python3', str(BUILDER), 'native', 'run', '0123456789abcdef0123456789abcdef', image],
                                text=True, capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(base64.b64decode(result.stdout))['diskSizeGb'], shipped[0]['minDiskGiB'])
        result = subprocess.run(['python3', str(BUILDER), '--disk-gb', image], text=True, capture_output=True)
        self.assertEqual(result.stdout.strip(), str(shipped[0]['minDiskGiB']))


if __name__ == '__main__':
    unittest.main()
