#!/usr/bin/env python3
"""The boot artifacts that one hosted job builds and signs for another.

native-engine runs build-boot-artifacts.sh, which signs and deletes the seed.
run-e2e.sh then has only the public half, and must refuse bytes that the seed
did not sign. podman is a stub here; the signer is the real one.
"""
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

PODMAN = '''#!/usr/bin/env bash
case "$1" in
    build) [ "${FAIL_BUILD:-}" != 1 ] ;;
    image) exit 0 ;;
    run) printf 'bytes of %s\\n' "${@: -1}" ;;
    create) echo cid ;;
    start) echo DONE ;;
    cp) printf 'bytes of %s\\n' "$2" > "$3" ;;
    rm) exit 0 ;;
    *) exit 64 ;;
esac
'''


@unittest.skipUnless(shutil.which('go'), 'needs go')
class BootArtifactTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / 'windows'
        self.e2e = self.root / 'tests/e2e'
        (self.e2e / 'lib').mkdir(parents=True)
        (self.root / 'app').symlink_to(ROOT / 'app')
        for name in ('build-boot-artifacts.sh', 'lib/boot-artifacts.sh'):
            shutil.copy(ROOT / 'tests/e2e' / name, self.e2e / name)
        (self.e2e / 'setup-wootc.ps1').write_text('fixture\n')
        self.files = self.e2e / 'wootc-files'
        podman = Path(tmp.name) / 'bin/podman'
        podman.parent.mkdir()
        podman.write_text(PODMAN)
        podman.chmod(0o755)
        self.seed, self.public = self.key(tmp.name, 'run')
        self.other = self.key(tmp.name, 'other')[1]
        self.env = dict(os.environ, PATH=f'{podman.parent}:{os.environ["PATH"]}',
                        WOOTC_E2E_MANIFEST_KEY=str(self.seed))

    def key(self, tmp, name):
        seed, public = Path(tmp) / f'{name}.seed', Path(tmp) / f'{name}.hex'
        subprocess.run(['go', 'run', './tools/signmanifest', 'generate', str(seed), str(public)],
                       cwd=ROOT / 'app', check=True)
        return seed, public

    def build(self, **env):
        return subprocess.run(['bash', str(self.e2e / 'build-boot-artifacts.sh')],
                              env=dict(self.env, **env), text=True, capture_output=True)

    def verify(self, public):
        # What run-e2e.sh does: hash the files it has, then check the signature.
        return subprocess.run(
            ['bash', '-euc', 'SCRIPT_DIR=$1; REPO_ROOT=$2; source "$1/lib/boot-artifacts.sh"; '
             'write_boot_manifest; verify_boot_manifest "$3"', '_', str(self.e2e), str(self.root), str(public)],
            text=True, capture_output=True).returncode

    def test_signed_artifacts_verify_and_the_seed_is_gone(self):
        result = self.build()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.seed.exists())
        self.assertEqual({line.split()[1] for line in (self.files / 'SHA256SUMS').read_text().splitlines()},
                         {'deployer-vmlinuz', 'deployer-initramfs.img', 'shimx64.efi', 'grubx64.efi',
                          'mmx64.efi', 'wubildr.efi'})
        self.assertTrue(list((self.files / 'grub').glob('*.cfg')))
        self.assertEqual(self.verify(self.public), 0)
        self.assertNotEqual(self.verify(self.other), 0)
        (self.files / 'deployer-vmlinuz').write_text('changed on the way\n')
        self.assertNotEqual(self.verify(self.public), 0)

    def test_a_failed_build_fails_and_still_deletes_the_seed(self):
        result = self.build(FAIL_BUILD='1')
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.files / 'SHA256SUMS.sig').exists())
        self.assertFalse(self.seed.exists())

    def test_the_runner_verifies_presigned_artifacts_instead_of_signing(self):
        runner = (ROOT / 'tests/e2e/run-e2e.sh').read_text()
        verify = runner.index('verify_boot_manifest "$WOOTC_E2E_PRESIGNED_PUBLIC"')
        self.assertLess(runner.index('\nwrite_boot_manifest'), verify)
        self.assertLess(verify, runner.index('sign_boot_manifest "$WOOTC_E2E_MANIFEST_KEY"'))


if __name__ == '__main__':
    unittest.main()
