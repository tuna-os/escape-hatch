"""A rewritten manifest is accepted only with the verified bundle's content (#797)."""
import hashlib, json, shutil, subprocess, tempfile, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HELPER = ROOT / 'payload/deployer/offline-bundle.sh'
DEPLOY = ROOT / 'payload/deployer/deploy.sh'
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

    def run_record(self, source=SOURCE, config=CONFIG, stubs=':'):
        # deploy.sh's shell options and ERR trap: -E carries the trap into
        # substitutions, where an expected failure would report an abort.
        script = ('set -Eeuo pipefail; trap \'echo "ABORT: $BASH_COMMAND" >&2\' ERR; '
                  'log() { printf "%s\\n" "$*"; }; '
                  'wootc-json-check() { cat >/dev/null; }; source "$1"; ' + stubs + '; '
                  'wootc_record_installed_digest "$2" "$3" "$4" "$5"')
        result = subprocess.run(['bash', '-c', script, 'fixture', str(HELPER), str(self.sysroot),
                                 str(self.deploy), source, config], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn('ABORT', result.stderr)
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

    def test_a_failing_search_is_not_an_abort(self):
        # find exits 1 when any grep batch has no match, also after a match.
        installed = self.install(CONFIG)
        self.run_record(stubs='timeout() { shift; "$@"; return 1; }')
        self.assertEqual(self.record.read_text(), '%s %s\n' % (SOURCE, installed))
        (self.sysroot / 'composefs/objects/ab' / installed[9:]).unlink()
        self.run_record()  # no object matches
        shutil.rmtree(self.sysroot / 'composefs')
        self.run_record()  # no object store
        self.assertFalse(self.record.exists())

    def test_a_search_that_runs_out_of_time_is_told_apart_from_no_match(self):
        self.install('sha256:' + '4' * 64)
        no_match = self.run_record().count('[WARN]')
        timed_out = self.run_record(stubs='timeout() { return 124; }').count('[WARN]')
        self.assertEqual(timed_out, no_match + 1)
        self.assertFalse(self.record.exists())


class DeployWiringTests(unittest.TestCase):
    """Runs deploy.sh's own block, with the helper stubbed."""

    def run_block(self, offline):
        source = DEPLOY.read_text()
        start = source.index('    # Only a verified offline bundle has a digest')
        finish = source.index('    write_rtc_adjtime ', start)
        with tempfile.TemporaryDirectory() as temp:
            deploy = Path(temp)
            record = deploy / 'etc/wootc/verified-image-digest'
            record.parent.mkdir(parents=True)
            record.write_text('supplied by the image\n')
            script = ('set -Eeuo pipefail; '
                      'wootc_record_installed_digest() { printf "%s\\n" "$@"; }; '
                      'DEPLOY_ROOT=$1; WOOTC_OFFLINE=$2; '
                      'WOOTC_BUNDLE_DIGEST=$3; WOOTC_BUNDLE_CONFIG=$4\n' + source[start:finish])
            result = subprocess.run(['bash', '-c', script, 'fixture', temp, offline, SOURCE, CONFIG],
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            return temp, result.stdout.splitlines(), record.exists()

    def test_offline_install_passes_the_verified_identity(self):
        deploy, arguments, _ = self.run_block('1')
        self.assertEqual(arguments, ['/mnt/verify', deploy, SOURCE, CONFIG])

    def test_online_install_drops_an_image_supplied_record(self):
        _, arguments, record_exists = self.run_block('0')
        self.assertEqual(arguments, [])
        self.assertFalse(record_exists)


if __name__ == '__main__':
    unittest.main()
