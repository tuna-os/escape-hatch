#!/usr/bin/env python3
"""A kernel signed with an enrolled MOK key is a kernel shim will boot (#265).

Bazzite's kernel carries one signature, by the Universal Blue "ublue kernel"
key that MokManager enrolls. wootc-esp-control authenticated kernels against
the shim's vendor certificate only, refused that kernel, and so
wootc-esp-sync.service failed on every Bazzite boot; Windows then read the
first-boot record as a mismatch.
"""
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'payload/migration/lib'))
import wootc_chain_verify as c  # noqa: E402
from wootc_pe import X509, SHA256  # noqa: E402

OWNER = uuid.UUID('605dab50-e046-4300-abb6-3dd810dd8b23')


def esl(kind, values):
    stride = 16 + len(values[0])
    body = b''.join(OWNER.bytes_le + value for value in values)
    return kind.bytes_le + struct.pack('<III', 28 + len(body), 0, stride) + body


@unittest.skipUnless(shutil.which('openssl'), 'openssl unavailable')
class MokTrustTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.dir = Path(self.temp.name)
        self.certs = [self.certificate('ublue kernel'), self.certificate('second key')]

    def tearDown(self):
        self.temp.cleanup()

    def certificate(self, name):
        der = self.dir / (name.replace(' ', '-') + '.der')
        subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1',
                        '-subj', '/CN=' + name, '-keyout', os.devnull, '-outform', 'DER',
                        '-out', str(der)], check=True, capture_output=True)
        return der.read_bytes()

    def variable(self, name, value, attrs=b'\x06\0\0\0'):
        (self.dir / (name + '-' + c.SHIM_GUID)).write_bytes(attrs + value)

    def test_no_enrolled_keys_is_no_extra_trust(self):
        self.assertEqual(c.mok_trust(self.dir), [])

    def test_enrolled_certificates_become_anchors_across_split_variables(self):
        self.variable('MokListRT', esl(X509, [self.certs[0]]))
        self.variable('MokListRT1', esl(X509, [self.certs[1]]))
        self.assertEqual(c.mok_trust(self.dir), self.certs)

    def test_hash_enrollments_are_not_certificate_anchors(self):
        self.variable('MokListRT', esl(SHA256, [b'\1' * 32]) + esl(X509, [self.certs[0]]))
        self.assertEqual(c.mok_trust(self.dir), [self.certs[0]])

    def test_a_malformed_list_never_becomes_partial_trust(self):
        self.variable('MokListRT', esl(X509, [self.certs[0]])[:-5])
        with self.assertRaises(ValueError):
            c.mok_trust(self.dir)


class ControllerWiringTests(unittest.TestCase):
    def test_kernel_anchors_include_enrolled_keys_and_keep_revocations(self):
        source = (ROOT / 'payload/migration/wootc-esp-control').read_text()
        loop = source[source.index('enrolled=mok_trust('):source.index('chain_changed=tx.refresh(')]
        self.assertIn("anchors=[value for kind,value in allowed if kind==X509]+enrolled", loop)
        self.assertIn('verifier.check_revocations(kernel,image,denied+firmware_denied)', loop)


if __name__ == '__main__':
    unittest.main()
