#!/usr/bin/env python3
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'payload/migration/lib'))
import wootc_chain_source as s
from wootc_chain_verify import FILES

class SourceTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name);self.updates=self.root/'updates';self.updates.mkdir()
        self.versioned=self.root/'versioned'
        self.info={'version':'shim-16.1 grub2-2.12','timestamp':'2026-09-27T00:00:00Z',
                   'versions':[{'name':'shim','rpm_evr':'16.1-5'},
                               {'name':'grub2','rpm_evr':'1:2.12-64.fc44'}]}
        self.metadata()
    def metadata(self): (self.updates/'EFI.json').write_text(json.dumps(self.info))
    def bundle(self,root):
        root.mkdir(parents=True)
        for name in FILES:(root/name).write_bytes(name.encode())
    def freeze(self):return s.freeze_sources(self.root/'snapshot',None,self.updates,self.versioned)
    def test_direct_complete_same_vendor(self):
        self.bundle(self.updates/'EFI/almalinux')
        result=self.freeze()
        self.assertEqual(set(result),{'almalinux'})
        for n in FILES:self.assertEqual((result['almalinux']/n).read_bytes(),n.encode())
    def test_actual_fedora_versioned_package_layout(self):
        shim=self.versioned/'shim/16.1-5/EFI/fedora';shim.mkdir(parents=True)
        grub=self.versioned/'grub2/1:2.12-64.fc44/EFI/fedora';grub.mkdir(parents=True)
        for n in ('shimx64.efi','mmx64.efi'):(shim/n).write_bytes(n.encode())
        (grub/'grubx64.efi').write_bytes(b'grubx64.efi')
        self.assertEqual(set(self.freeze()),{'fedora'})
    def test_missing_mokmanager_refuses(self):
        path=self.updates/'EFI/fedora';self.bundle(path);(path/'mmx64.efi').unlink()
        with self.assertRaisesRegex(ValueError,'complete'):self.freeze()
    def test_conflicting_direct_and_versioned_refuses(self):
        self.bundle(self.updates/'EFI/fedora')
        shim=self.versioned/'shim/16.1-5/EFI/fedora';self.bundle(shim)
        grub=self.versioned/'grub2/1:2.12-64.fc44/EFI/fedora';self.bundle(grub)
        (grub/'grubx64.efi').write_bytes(b'other generation')
        with self.assertRaisesRegex(ValueError,'ambiguous'):self.freeze()
    def test_duplicate_version_and_traversal_refuse(self):
        self.bundle(self.updates/'EFI/fedora')
        for mutation in ([self.info['versions'][0]]*2,[{'name':'shim','rpm_evr':'../other'},{'name':'grub2','rpm_evr':'good'}]):
            self.info['versions']=mutation;self.metadata()
            with self.assertRaises(ValueError):self.freeze()
    def test_source_mutation_during_snapshot_refuses(self):
        self.bundle(self.updates/'EFI/fedora');original=s.write_bytes
        def mutate(path,data,**kwargs):
            original(path,data,**kwargs)
            if path.name=='shimx64.efi':(self.updates/'EFI/fedora/mmx64.efi').write_bytes(b'new source')
        with patch.object(s,'write_bytes',mutate),self.assertRaisesRegex(ValueError,'changed while'):self.freeze()

    def installed(self,component,version,vendor='fedora'):
        """One package's files in the versioned layout, with bytes naming their version."""
        folder=self.versioned/component/version/'EFI'/vendor;folder.mkdir(parents=True)
        for name in (('shimx64.efi','mmx64.efi') if component=='shim' else ('grubx64.efi',)):
            (folder/name).write_bytes((name+' '+version+' '+vendor).encode())
        return folder
    def recorded(self,shim,grub2):
        self.info['versions']=[{'name':'grub2','rpm_evr':grub2},{'name':'shim','rpm_evr':shim}];self.metadata()
    def frozen_metadata(self):return json.loads((self.root/'snapshot/EFI.json').read_text())
    def test_bazzite_stale_grub_record_uses_the_single_installed_version(self):
        # ghcr.io/ublue-os/bazzite:stable 45.20261221.0 (#733).
        self.recorded('16.1-7','1:2.12-83.fc45')
        self.installed('shim','16.1-7');self.installed('grub2','1:2.12-84.fc45')
        result=self.freeze()
        self.assertEqual(set(result),{'fedora'})
        self.assertEqual((result['fedora']/'grubx64.efi').read_bytes(),b'grubx64.efi 1:2.12-84.fc45 fedora')
        self.assertEqual(self.frozen_metadata(),
                         {**self.info,'resolvedVersions':{'shim':'16.1-7','grub2':'1:2.12-84.fc45'}})
    def test_stale_shim_record_uses_the_single_installed_version(self):
        self.recorded('16.1-6','1:2.12-84.fc45')
        self.installed('shim','16.1-7');self.installed('grub2','1:2.12-84.fc45')
        result=self.freeze()
        self.assertEqual((result['fedora']/'shimx64.efi').read_bytes(),b'shimx64.efi 16.1-7 fedora')
        self.assertEqual(self.frozen_metadata()['resolvedVersions'],{'shim':'16.1-7','grub2':'1:2.12-84.fc45'})
    def test_stale_record_with_several_installed_versions_refuses(self):
        self.recorded('16.1-7','1:2.12-83.fc45');self.installed('shim','16.1-7')
        for version in ('1:2.12-84.fc45','1:2.12-85.fc45'):self.installed('grub2',version)
        with self.assertRaisesRegex(ValueError,'no complete same-vendor bootupd signed trio') as caught:self.freeze()
        for version in ('16.1-7','1:2.12-83.fc45','1:2.12-84.fc45','1:2.12-85.fc45'):
            self.assertIn(version,str(caught.exception))
    def test_refusal_stays_one_bounded_line(self):
        self.recorded('16.1-7','1:2.12\n-83.fc45');self.installed('shim','16.1-7')
        for number in range(40):self.installed('grub2','1:2.12-%d.fc45'%(100+number))
        with self.assertRaises(ValueError) as caught:self.freeze()
        self.assertNotIn('\n',str(caught.exception))
        self.assertLessEqual(len(str(caught.exception)),260)
    def test_recorded_version_wins_over_another_installed_one(self):
        self.recorded('16.1-7','1:2.12-83.fc45');self.installed('shim','16.1-7')
        for version in ('1:2.12-83.fc45','1:2.12-84.fc45'):self.installed('grub2',version)
        result=self.freeze()
        self.assertEqual((result['fedora']/'grubx64.efi').read_bytes(),b'grubx64.efi 1:2.12-83.fc45 fedora')
        self.assertNotIn('resolvedVersions',self.frozen_metadata())
    def test_fallback_ignores_symlinks_and_directories_without_efi(self):
        self.recorded('16.1-7','1:2.12-83.fc45');self.installed('shim','16.1-7')
        real=self.installed('grub2','1:2.12-84.fc45').parents[1]
        (real.parent/'current').symlink_to(real.name);(real.parent/'empty').mkdir()
        self.assertEqual(set(self.freeze()),{'fedora'})
        self.assertEqual(self.frozen_metadata()['resolvedVersions']['grub2'],'1:2.12-84.fc45')
    def test_fallback_does_not_pair_different_vendors(self):
        self.recorded('16.1-7','1:2.12-83.fc45')
        self.installed('shim','16.1-7','fedora');self.installed('grub2','1:2.12-84.fc45','centos')
        with self.assertRaisesRegex(ValueError,'complete same-vendor'):self.freeze()
    def test_exact_record_keeps_metadata_bytes(self):
        raw=(json.dumps(self.info,indent=3)+'\n\n').encode();(self.updates/'EFI.json').write_bytes(raw)
        self.installed('shim','16.1-5');self.installed('grub2','1:2.12-64.fc44')
        self.freeze()
        self.assertEqual((self.root/'snapshot/EFI.json').read_bytes(),raw)
    def test_direct_bundle_does_not_claim_a_fallback_version(self):
        # The versioned layout supplied nothing, so it is not the provenance.
        self.recorded('16.1-7','1:2.12-83.fc45');self.bundle(self.updates/'EFI/fedora')
        self.installed('grub2','1:2.12-84.fc45');raw=(self.updates/'EFI.json').read_bytes()
        self.freeze()
        self.assertEqual((self.root/'snapshot/EFI.json').read_bytes(),raw)
    def test_version_directory_change_during_fallback_snapshot_refuses(self):
        for appeared in ('1:2.12-83.fc45','1:2.12-85.fc45'):
            with self.subTest(appeared):
                self.setUp();self.recorded('16.1-7','1:2.12-83.fc45')
                self.installed('shim','16.1-7');self.installed('grub2','1:2.12-84.fc45');original=s.write_bytes
                def mutate(path,data,**kwargs):
                    original(path,data,**kwargs)
                    if path.name=='shimx64.efi':self.installed('grub2',appeared)
                with patch.object(s,'write_bytes',mutate),self.assertRaisesRegex(ValueError,'changed while'):self.freeze()

if __name__=='__main__':unittest.main()
