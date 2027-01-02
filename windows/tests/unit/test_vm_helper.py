"""Exercise the helper contract and refusal paths without block-device writes."""
import json
import pathlib
import tempfile
import subprocess
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[2]
LIB = ROOT / 'payload/builder/wootc-builder.sh'


class HelperContract(unittest.TestCase):
    def run_helper(self, body, input_data=None):
        return subprocess.run(['bash', '-eu', '-c',
                               '. "$1"\nfailed() { echo "REFUSED:$1"; exit 91; }\n' + body,
                               'helper-test', str(LIB)], text=True, capture_output=True, input=input_data)

    def test_pid1_restores_administrator_tool_path(self):
        # Ubuntu keeps chroot in /usr/sbin, like Yellowfin's useradd. Stop at
        # the first mount so this exercises PID 1 setup without mount writes.
        # Assert on PATH, not on where chroot resolves: images that merge
        # /usr/sbin into /usr/bin report /usr/bin/chroot for the same file.
        result = self.run_helper('''
mount() { echo "$PATH"; command -v chroot >&2; trap - EXIT; exit 0; }
PATH=/usr/bin:/bin
builder_main
''')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), '/usr/sbin:/usr/bin:/sbin:/bin')
        self.assertTrue(result.stderr.strip().endswith('/chroot'), result.stderr)

    def test_cpu_report_names_the_missing_x86_64_v3_flags(self):
        # An EL10 image stops in glibc on such a CPU (run 52904176467).
        v3 = 'cx16 lahf_lm popcnt pni sse4_1 sse4_2 ssse3 avx avx2 bmi1 bmi2 f16c fma abm movbe xsave'
        without = v3.replace('pni ', '').replace('avx2 ', '').replace('abm ', '')
        for flags, missing in ((v3, 'none'), (without, 'pni,avx2,abm')):
            with tempfile.NamedTemporaryFile('w') as cpuinfo:
                cpuinfo.write(f'model name\t: Example CPU\nflags\t\t: fpu {flags}\n')
                cpuinfo.flush()
                result = self.run_helper(f'CPUINFO={cpuinfo.name}; report_cpu')
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout,
                             f'wootc-builder: cpu=Example CPU x86-64-v3-missing={missing}\n')
        # Diagnostics only: an unreadable file never stops the preparation.
        result = self.run_helper('CPUINFO=/nonexistent; report_cpu')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('x86-64-v3-missing=unknown', result.stdout)

    def test_cpu_report_comes_before_the_first_stage(self):
        # Stop at the first stage, so that no storage or network step runs.
        with tempfile.NamedTemporaryFile('w') as cpuinfo:
            cpuinfo.write('model name\t: Example CPU\nflags\t\t: fpu\n')
            cpuinfo.flush()
            result = self.run_helper(f'''
mount() {{ :; }}; mkdir() {{ :; }}; modprobe() {{ :; }}; mdev() {{ :; }}; udevd() {{ :; }}; udevadm() {{ :; }}
read_contract() {{ OPERATION=install ACCOUNT_MODE=image-default; }}
stage() {{ echo "STAGE=$1"; trap - EXIT; exit 0; }}
CPUINFO={cpuinfo.name} IPC=/dev/null
builder_main
''')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        lines = result.stdout.splitlines()
        self.assertEqual(len(lines), 2, result.stdout)
        self.assertTrue(lines[0].startswith('wootc-builder: cpu=Example CPU x86-64-v3-missing='), lines[0])
        self.assertEqual(lines[1], 'STAGE=storage')

    def test_pinned_image_and_ids(self):
        base = 'RUN_ID=run_123456 INSTALL_ID=install_123456; '
        result = self.run_helper(base + 'IMAGE=ghcr.io/example/os@sha256:' + 'a' * 64 + '; validate_contract')
        self.assertEqual(result.returncode, 0, result.stderr)
        for image in ('ghcr.io/example/os:latest', 'evil;command', 'ghcr.io/example/os@sha256:123'):
            result = self.run_helper(base + f'IMAGE="{image}"; validate_contract')
            self.assertEqual(result.returncode, 91)
            self.assertIn('pinned', result.stdout)

    def test_missing_identity_refused(self):
        result = self.run_helper('IMAGE=ghcr.io/example/os@sha256:' + 'a' * 64 +
                                 '; RUN_ID=""; INSTALL_ID=install_123456; validate_contract')
        self.assertEqual(result.returncode, 91)
        self.assertIn('identity', result.stdout)

    def test_disk_refusals_happen_before_format(self):
        # Mock observations, not the guard. Every scenario executes prepare_storage.
        common = r'''
function [() { if test "$1" = -b; then return 0; fi; builtin [ "$@"; }
cat() { if [[ $1 == */vda/serial ]]; then echo "${ROOT_SERIAL:-wootc-root}"; else echo wootc-scratch; fi; }
lsblk() { if [[ $1 == -dn ]]; then echo disk; else echo "${@: -1}"; fi; }
blockdev() { if [[ ${@: -1} == /dev/vdb ]]; then echo "${SCRATCH_CAPACITY:-17179869184}"; else echo "${CAPACITY:-34359738368}"; fi; }
wipefs() { if [[ ${@: -1} == /dev/vdb && ${DIRTY:-0} == 1 ]]; then echo '{"signatures":[{}]}'; else echo '{"signatures":[]}'; fi; }
findmnt() { return 1; }
mkfs.ext4() { echo FORMATTED; exit 92; }
'''
        for setup, reason in [('ROOT_SERIAL=untrusted', 'identity'),
                              ('DIRTY=1', 'contains data'),
                              ('CAPACITY=34359738367', '32 GiB'),
                              ('SCRATCH_CAPACITY=17179869183', '16 GiB')]:
            result = self.run_helper(common + setup + '\nprepare_storage')
            self.assertEqual(result.returncode, 91, result.stderr)
            self.assertIn(reason, result.stdout)
            self.assertNotIn('FORMATTED', result.stdout)
        # Exact independent boundaries reach the first format, without real writes.
        result = self.run_helper(common + 'prepare_storage')
        self.assertEqual(result.returncode, 92, result.stderr)
        self.assertIn('FORMATTED', result.stdout)

    def test_protocol_minimums_match_guest_enforcement(self):
        protocol = json.loads((ROOT / 'payload/builder/protocol.json').read_text())
        result = self.run_helper('printf "%s %s" "$MIN_TARGET_BYTES" "$MIN_SCRATCH_BYTES"')
        target, scratch = map(int, result.stdout.split())
        self.assertEqual(protocol['minimumTargetDiskBytes'], target)
        self.assertEqual(protocol['minimumScratchDiskBytes'], scratch)
        self.assertGreaterEqual(protocol['minimumDiskBytes'], max(target, scratch))

    def test_private_account_contract_and_no_secret_output(self):
        config = {'schemaVersion': 1, 'runId': 'run_123456', 'installId': 'install_123456',
                  'username': 'alice', 'passwordHash': '$6$salt$' + 'a' * 86}
        script = 'RUN_ID=run_123456 INSTALL_ID=install_123456; validate_account "$(cat)"'
        result = self.run_helper(script, json.dumps(config))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn(config['passwordHash'], result.stdout + result.stderr)
        for key, value in [('runId', 'stale_run'), ('username', 'root'),
                           ('username', 'alice\nroot'), ('passwordHash', 'plaintext'),
                           ('passwordHash', config['passwordHash'] + '\nroot:injected')]:
            changed = dict(config, **{key: value})
            result = self.run_helper(script, json.dumps(changed))
            self.assertEqual(result.returncode, 91, (key, result.stderr))
            self.assertNotIn(changed['passwordHash'], result.stdout + result.stderr)

    def test_account_username_boundaries_match_host(self):
        config = {'schemaVersion': 1, 'runId': 'run_123456', 'installId': 'install_123456',
                  'username': 'a' * 32, 'passwordHash': '$6$salt$' + 'a' * 86}
        script = 'RUN_ID=run_123456 INSTALL_ID=install_123456; validate_account "$(cat)"'
        for username in ('a', 'a' * 32):
            result = self.run_helper(script, json.dumps(dict(config, username=username)))
            self.assertEqual(result.returncode, 0, (username, result.stderr))
        for username in ('a' * 33, 'root', 'nobody', 'daemon', 'bin', 'sys'):
            result = self.run_helper(script, json.dumps(dict(config, username=username)))
            self.assertEqual(result.returncode, 91, (username, result.stderr))

    def test_export_refuses_writable_or_changed_disk_before_mount(self):
        source = '. "' + str(ROOT / 'payload/builder/wootc-export.sh') + '"\n'
        common = '''
EXPORT_DISK_ID=12345678-1234-1234-1234-123456789abc
cat() { echo wootc-root; }
blockdev() { echo "$READ_ONLY"; }
blkid() { echo "$ACTUAL_DISK"; }
mount() { echo MOUNTED; exit 92; }
'''
        for read_only, actual, reason in [
                ('0', '12345678-1234-1234-1234-123456789abc', 'read-only'),
                ('1', '87654321-1234-1234-1234-123456789abc', 'identity changed')]:
            result = self.run_helper(source + common +
                                     f'READ_ONLY={read_only} ACTUAL_DISK={actual}; export_boot_inputs')
            self.assertEqual(result.returncode, 91, result.stderr)
            self.assertIn(reason, result.stdout)
            self.assertNotIn('MOUNTED', result.stdout)

    def secure_boot_chain(self, files, links=()):
        """Run the chain lookup on a deployment holding these files (and symlinks)."""
        with tempfile.TemporaryDirectory() as temporary:
            root = pathlib.Path(temporary)
            deployment = root / 'deployment'
            deployment.mkdir()
            for name, content in files.items():
                path = deployment / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(content)
            for name, target in links:
                path = deployment / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.symlink_to(target)
            source = '. "' + str(ROOT / 'payload/builder/wootc-export.sh') + '"\n'
            return self.run_helper(source + f'''
deployment="$(readlink -f "{deployment}")"
locate_secure_boot_chain
printf '%s\\n' "${{chain_shim#"$deployment"/}}" "${{chain_grub#"$deployment"/}}" "${{chain_mm#"$deployment"/}}" "$chain_vendor"
''')

    def test_export_finds_target_signed_chain_in_bootupd_updates(self):
        bootupd = 'usr/lib/bootupd/updates/EFI/almalinux/'
        result = self.secure_boot_chain({bootupd + 'shimx64.efi': b's', bootupd + 'grubx64.efi': b'g',
                                         bootupd + 'mmx64.efi': b'm'})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stdout.splitlines(),
                         [bootupd + 'shimx64.efi', bootupd + 'grubx64.efi', bootupd + 'mmx64.efi', 'almalinux'])

    def test_export_chain_lookup_prefers_bootupd_and_leaves_mokmanager_optional(self):
        bootupd = 'usr/lib/bootupd/updates/EFI/fedora/'
        ostree = 'usr/lib/ostree-boot/efi/EFI/centos/'
        result = self.secure_boot_chain({bootupd + 'shimx64.efi': b's', bootupd + 'grubx64.efi': b'g',
                                         ostree + 'shimx64.efi': b's', ostree + 'grubx64.efi': b'g'})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.stdout.splitlines(), [bootupd + 'shimx64.efi', bootupd + 'grubx64.efi', '', 'fedora'])
        result = self.secure_boot_chain({ostree + 'shimx64.efi': b's', ostree + 'grubx64.efi': b'g'})
        self.assertEqual(result.stdout.splitlines()[0], ostree + 'shimx64.efi')

    def test_export_matches_split_shim_and_grub_payloads_by_vendor(self):
        result = self.secure_boot_chain({
            'usr/lib/efi/grub2/2.12/EFI/fedora/grubx64.efi': b'g',
            'usr/lib/efi/shim/15.8/EFI/other/shimx64.efi': b'wrong vendor',
            'usr/lib/efi/shim/15.8/EFI/fedora/shimx64.efi': b's',
            'usr/lib/efi/shim/15.8/EFI/fedora/mmx64.efi': b'm'})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        lines = result.stdout.splitlines()
        self.assertEqual(lines[0], 'usr/lib/efi/shim/15.8/EFI/fedora/shimx64.efi')
        self.assertEqual(lines[2], 'usr/lib/efi/shim/15.8/EFI/fedora/mmx64.efi')
        self.assertEqual(lines[3], 'fedora')

    def test_export_refuses_a_missing_or_unsafe_chain(self):
        bootupd = 'usr/lib/bootupd/updates/EFI/fedora/'
        for files, links in [
                ({}, ()),
                ({bootupd + 'shimx64.efi': b's'}, ()),
                ({bootupd + 'grubx64.efi': b'g'}, ()),
                ({'usr/lib/efi/grub2/EFI/fedora/grubx64.efi': b'g'}, ()),
                ({bootupd + 'shimx64.efi': b's', 'elsewhere/grub': b'g'}, [(bootupd + 'grubx64.efi', '/etc/hostname')]),
                ({bootupd + 'shimx64.efi': b's', bootupd + 'grubx64.efi': b'g', 'elsewhere/mm': b'm'},
                 [(bootupd + 'mmx64.efi', '../../../../../../elsewhere/mm')])]:
            result = self.secure_boot_chain(files, links)
            self.assertEqual(result.returncode, 91, (files, links, result.stdout, result.stderr))
            self.assertIn('REFUSED:', result.stdout)

    def test_export_refuses_a_chain_lookup_without_an_installed_deployment(self):
        source = '. "' + str(ROOT / 'payload/builder/wootc-export.sh') + '"\n'
        result = self.run_helper(source + 'deployment=""; locate_secure_boot_chain; echo "LOOKED: $chain_shim"')
        self.assertEqual(result.returncode, 91, result.stdout + result.stderr)
        self.assertIn('installed deployment is unavailable', result.stdout)
        self.assertNotIn('LOOKED', result.stdout)

    def native_export_closure(self, modules):
        """Run the export's kernel check with these module trees, up to the first mount."""
        with tempfile.TemporaryDirectory() as temporary:
            root = pathlib.Path(temporary)
            deployment = root / 'deployment'
            for version, content in modules.items():
                tree = deployment / 'usr/lib/modules' / version
                tree.mkdir(parents=True)
                (tree / 'vmlinuz').write_bytes(content)
            deployment.mkdir(exist_ok=True)
            (root / 'kernel').write_bytes(b'boot entry kernel')
            # ostree writes a sort number here, not the kernel version.
            (root / 'entry.conf').write_text('version 1\n')
            source = '. "' + str(ROOT / 'payload/builder/wootc-export.sh') + '"\n'
            script = source + f'''
deployment="{deployment}"
entry="{root / 'entry.conf'}"
boot_root="{root}"
export_root="{root / 'export'}"
kernel=/kernel
mount() {{ echo "MOUNTED kver=$kver"; exit 92; }}
prepare_native_initramfs
'''
            return self.run_helper(script)

    def test_native_export_takes_kernel_version_from_the_matching_module_tree(self):
        result = self.native_export_closure({'6.0': b'another kernel', '6.1': b'boot entry kernel'})
        self.assertEqual(result.returncode, 92, result.stdout + result.stderr)
        self.assertEqual(result.stdout.strip(), 'MOUNTED kver=6.1')

    def test_native_export_rejects_kernel_without_one_module_tree_before_overlay(self):
        for modules, reason in [
                ({}, 'no matching module tree'),
                ({'1': b'another kernel'}, 'no matching module tree'),
                ({'6.0': b'boot entry kernel', '6.1': b'boot entry kernel'}, 'more than one module tree'),
                ({'6 1': b'boot entry kernel'}, 'unsupported installed kernel version')]:
            result = self.native_export_closure(modules)
            self.assertEqual(result.returncode, 91, (modules, result.stderr))
            self.assertIn(reason, result.stdout)
            self.assertNotIn('MOUNTED', result.stdout)

    def native_export_dracut(self, ntfs3_module):
        """Run the export up to dracut, for an image without a userspace NTFS driver."""
        with tempfile.TemporaryDirectory() as temporary:
            root = pathlib.Path(temporary)
            tree = root / 'deployment/usr/lib/modules/6.1'
            tree.mkdir(parents=True)
            (tree / 'vmlinuz').write_bytes(b'kernel')
            (root / 'kernel').write_bytes(b'kernel')
            closure = root / 'closure'
            closure.mkdir()
            for name in ('ntfs-3g', 'ld-musl-x86_64.so.1', 'libntfs-3g.so.89'):
                (closure / name).write_bytes(b'binary')
            source = '. "' + str(ROOT / 'payload/builder/wootc-export.sh') + '"\n'
            script = source + f'''
deployment="{root / 'deployment'}"
boot_root="{root}"
export_root="{root / 'export'}"
kernel=/kernel
NTFS3G_CLOSURE="{closure}"
mount() {{ :; }}
cp() {{ [[ $2 == /lib/wootc-native-boot/. ]] || command cp "$@"; }}
timeout() {{ shift; "$@"; }}
chroot() {{
    if [[ $2 == modinfo ]]; then {'echo /usr/lib/modules/6.1/ntfs3.ko' if ntfs3_module else 'return 1'}; return; fi
    echo "DRACUT: ${{*:3}}"
    (cd "$1/usr" && find . -path "*ntfs*" | sort)
    exit 92
}}
prepare_native_initramfs
'''
            result = self.run_helper(script)
            self.assertEqual(result.returncode, 92, result.stdout + result.stderr)
            return result.stdout

    def test_native_export_brings_its_own_ntfs_driver_when_the_image_has_none(self):
        # Yellowfin has no ntfs3 module and no ntfs-3g (run 53101491067).
        output = self.native_export_dracut(ntfs3_module=False)
        self.assertIn('--install /usr/bin/ntfs-3g ', output)
        self.assertIn('--include /usr/lib/wootc/ntfs3g /usr/lib/wootc/ntfs3g ', output)
        for path in ('bin/ntfs-3g', 'lib/wootc/ntfs3g/ntfs-3g', 'lib/wootc/ntfs3g/libntfs-3g.so.89',
                     'lib/wootc/ntfs3g/ld-musl-x86_64.so.1', 'lib/wootc/ntfs3g/argv0/@ntfs-3g'):
            self.assertIn(f'./{path}\n', output)

    def test_native_export_adds_no_driver_when_the_kernel_has_ntfs3(self):
        output = self.native_export_dracut(ntfs3_module=True)
        self.assertNotIn('--include', output)
        self.assertNotIn('./bin/ntfs-3g', output)

    def test_no_deployment_cannot_be_verified(self):
        with tempfile.TemporaryDirectory() as temporary:
            result = self.run_helper(f'''
TARGET="{temporary}/missing-disk"
partprobe() {{ :; }}; mdev() {{ :; }}; mkdir() {{ :; }}
verify_disk
''')
        self.assertEqual(result.returncode, 91)
        self.assertNotIn('STATUS=SUCCESS', result.stdout)


if __name__ == '__main__':
    unittest.main()
