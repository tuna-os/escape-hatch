#!/usr/bin/env python3
"""The boot artifacts that one hosted job builds and signs for another.

native-engine runs build-boot-artifacts.sh, which signs and deletes the seed.
run-e2e.sh then has only the public half, and must refuse bytes that the seed
did not sign. podman is a stub here; the signer is the real one.
"""
import hashlib
import os
import re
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
    cp)
        case "$3" in
            cid:*) cmp -s "$2" "$SHIM_FIXTURE" && : > "$COPIED_IN" ;;
            *) printf 'bytes of %s\\n' "$2" > "$3" ;;
        esac ;;
    rm) exit 0 ;;
    *) exit 64 ;;
esac
'''


CURL = '''#!/usr/bin/env bash
while [ $# -gt 0 ]; do
    [ "$1" != --output ] || cp "$SHIM_FIXTURE" "$2"
    shift
done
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
        # The real shim is a download; pin the bytes of a fixture instead.
        self.shim = Path(tmp.name) / 'shim.rpm'
        self.shim.write_text('the shim package\n')
        self.copied_in = Path(tmp.name) / 'copied-in'
        lib = self.e2e / 'lib/boot-artifacts.sh'
        lib.write_text(re.sub('SHIM_SHA256="[0-9a-f]{64}"',
                              f'SHIM_SHA256="{hashlib.sha256(self.shim.read_bytes()).hexdigest()}"',
                              lib.read_text()))
        (self.e2e / 'setup-wootc.ps1').write_text('fixture\n')
        self.files = self.e2e / 'wootc-files'
        podman = Path(tmp.name) / 'bin/podman'
        podman.parent.mkdir()
        podman.write_text(PODMAN)
        podman.chmod(0o755)
        curl = podman.with_name('curl')
        curl.write_text(CURL)
        curl.chmod(0o755)
        self.seed, self.public = self.key(tmp.name, 'run')
        self.other = self.key(tmp.name, 'other')[1]
        self.env = dict(os.environ, PATH=f'{podman.parent}:{os.environ["PATH"]}',
                        WOOTC_E2E_MANIFEST_KEY=str(self.seed),
                        SHIM_FIXTURE=str(self.shim), COPIED_IN=str(self.copied_in))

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
        self.assertTrue(self.copied_in.exists(), 'the container did not get the checked package')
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

    def test_a_changed_shim_package_stops_the_build(self):
        # dnf checks no signature on this package (#118).
        self.shim.write_text('the shim package, changed\n')
        result = self.build()
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.copied_in.exists())
        self.assertFalse((self.files / 'shimx64.efi').exists())
        self.assertFalse((self.files / 'SHA256SUMS.sig').exists())

    def test_the_guest_agent_is_one_pinned_file_in_both_places(self):
        # The hosted workflow fills the cache that run-e2e.sh reads.
        runner = (ROOT / 'tests/e2e/run-e2e.sh').read_text()
        hosted = (ROOT.parent / '.github/workflows/windows-e2e-hosted.yml').read_text()
        for pin in (r'https://fedorapeople\.org/\S+/archive-qemu-ga/\S+/qemu-ga-x86_64\.msi',
                    r'QGA_MSI_SHA256\S*[-"\s]([0-9a-f]{64})\b'):
            found = [set(re.findall(pin, text)) for text in (runner, hosted)]
            self.assertEqual(len(found[0]), 1, pin)
            self.assertEqual(found[0], found[1])
        self.assertIn('fetch_verified "$QGA_MSI_URL" "$QGA_MSI_SHA256" "$QGA_MSI"', runner)
        self.assertRegex(hosted, r'echo "\$QGA_MSI_SHA256  \$msi\.tmp" \| sha256sum -c -')

    def test_the_runner_verifies_presigned_artifacts_instead_of_signing(self):
        runner = (ROOT / 'tests/e2e/run-e2e.sh').read_text()
        verify = runner.index('verify_boot_manifest "$WOOTC_E2E_PRESIGNED_PUBLIC"')
        self.assertLess(runner.index('\nwrite_boot_manifest'), verify)
        self.assertLess(verify, runner.index('sign_boot_manifest "$WOOTC_E2E_MANIFEST_KEY"'))


if __name__ == '__main__':
    unittest.main()
