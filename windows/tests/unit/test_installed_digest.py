"""A rewritten manifest is accepted only with the verified bundle's content (#797)."""
import hashlib, json, subprocess, tempfile, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HELPER = ROOT / 'payload/deployer/offline-bundle.sh'
DEPLOYMENT = 'a' * 128
SOURCE = 'sha256:' + '1' * 64
CONFIG = 'sha256:' + '2' * 64


class InstalledDigestTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.sysroot = Path(self.temp.name)
        self.deploy = self.sysroot / 'state/deploy' / DEPLOYMENT
        (self.deploy / 'etc/wootc').mkdir(parents=True)
        (self.sysroot / 'composefs/objects/ab').mkdir(parents=True)
        self.record = self.deploy / 'etc/wootc/verified-image-digest'

    def tearDown(self):
        self.temp.cleanup()

    def install(self, config, layer='3'):
        """The deployment as bootc leaves it: a manifest object and its .origin."""
        raw = json.dumps({'schemaVersion': 2, 'config': {'digest': config, 'size': 2},
                          'layers': [{'digest': 'sha256:' + layer * 64, 'size': 1}]}).encode()
        digest = 'sha256:' + hashlib.sha256(raw).hexdigest()
        (self.sysroot / 'composefs/objects/ab' / digest[9:]).write_bytes(raw)
        (self.deploy / (DEPLOYMENT + '.origin')).write_text(
            '[origin]\ncontainer-image-reference = ostree-unverified-image:docker://x\n'
            '[image]\nmanifest_digest = %s\n' % digest)
        return digest

    def run_record(self, source=SOURCE, config=CONFIG):
        script = ('set -euo pipefail; log() { printf "%s\\n" "$*"; }; '
                  'wootc-json-check() { cat >/dev/null; }; source "$1"; '
                  'wootc_record_installed_digest "$2" "$3" "$4" "$5"')
        result = subprocess.run(['bash', '-c', script, 'fixture', str(HELPER), str(self.sysroot),
                                 str(self.deploy), source, config], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def test_rewritten_manifest_with_the_same_config_is_recorded(self):
        installed = self.install(CONFIG)
        output = self.run_record()
        self.assertEqual(self.record.read_text(), '%s %s\n' % (SOURCE, installed))
        self.assertIn(SOURCE, output)
        self.assertIn(installed, output)

    def test_different_content_records_nothing(self):
        installed = self.install('sha256:' + '4' * 64)
        self.assertIn(installed, self.run_record())
        self.assertFalse(self.record.exists())

    def test_unproven_installs_record_nothing_and_drop_an_image_supplied_record(self):
        for mode in ('no origin', 'no manifest', 'altered manifest', 'config only in a layer', 'no bundle'):
            with self.subTest(mode):
                installed = self.install(CONFIG)
                manifest = self.sysroot / 'composefs/objects/ab' / installed[9:]
                if mode == 'no origin':
                    (self.deploy / (DEPLOYMENT + '.origin')).unlink()
                elif mode == 'no manifest':
                    manifest.unlink()
                elif mode == 'altered manifest':
                    manifest.write_bytes(manifest.read_bytes() + b' ')
                elif mode == 'config only in a layer':
                    manifest.unlink()
                    self.install('sha256:' + '4' * 64, layer='2')
                self.record.write_text('%s %s\n' % (SOURCE, installed))
                if mode == 'no bundle':
                    self.run_record(source='', config='')
                else:
                    self.run_record()
                self.assertFalse(self.record.exists())


if __name__ == '__main__':
    unittest.main()
