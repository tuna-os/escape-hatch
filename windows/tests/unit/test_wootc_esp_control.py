#!/usr/bin/env python3
"""The actual CLI must observe this boot before either mutation path."""
import importlib.machinery
import importlib.util
import os
import hashlib
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch,MagicMock
from types import SimpleNamespace
ROOT=Path(__file__).resolve().parents[2]
os.environ.setdefault('WOOTC_CHAIN_LIBRARY',str(ROOT/'payload/migration/lib'))
loader=importlib.machinery.SourceFileLoader('esp_control',str(ROOT/'payload/migration/wootc-esp-control'))
spec=importlib.util.spec_from_loader('esp_control',loader)
control=importlib.util.module_from_spec(spec);loader.exec_module(control)

class ControlTests(unittest.TestCase):
    def test_fresh_observation_is_mandatory_before_prepare_or_write(self):
        with tempfile.TemporaryDirectory() as directory:
            esp=Path(directory)/'esp';esp.mkdir();foreign=esp/'foreign';foreign.write_bytes(b'foreign work')
            for action in ('prepare','write'):
                args=['esp-control',action,'--esp',str(esp),'--uuid','fixture']
                if action=='write':args+=['--source',str(foreign),'--destination','foreign']
                with self.subTest(action=action),patch.object(sys,'argv',args),\
                     patch.object(control,'observe_installed_boot',side_effect=ValueError('native ancestry')) as observe,\
                     patch.object(control,'prepare') as prepare,patch.object(control,'write') as write:
                    with self.assertRaisesRegex(ValueError,'native ancestry'):control.main()
                    observe.assert_called_once();prepare.assert_not_called();write.assert_not_called()
                    self.assertEqual(foreign.read_bytes(),b'foreign work')
    def test_source_swap_after_control_approval_refuses_before_esp_write(self):
        with tempfile.TemporaryDirectory() as temporary:
            root=Path(temporary);esp=root/'esp';folder=esp/'EFI/wootc';folder.mkdir(parents=True)
            kernel=folder/'phase2-vmlinuz';kernel.write_bytes(b'old kernel')
            source=root/'approved-kernel';source.write_bytes(b'approved kernel')
            manifest=b'EFI/wootc/phase2-vmlinuz\n';(folder/'wootc-owned.txt').write_bytes(manifest)
            mirror=root/'manifest';mirror.write_bytes(manifest)
            receipt={'schemaVersion':1,'hostEspUuid':'fixture','loaderVendor':'fedora',
                     'preparedBootId':'this-boot','approvedKernelBootId':'this-boot',
                     'approvedKernelSha256':control.digest(source),
                     'ownedManifestSha256':hashlib.sha256(manifest).hexdigest(),
                     'files':{'efi/wootc/phase2-vmlinuz':control.digest(kernel)}}
            receipt_path=root/'receipt';control.atomic_json(receipt_path,receipt)
            args=SimpleNamespace(esp=str(esp),receipt=str(receipt_path),state=str(root/'state'),
                                 uuid='fixture',manifest=str(mirror),source=str(source),
                                 destination='EFI/wootc/phase2-vmlinuz')
            original=control.Transaction.write_artifact
            captured=[]
            def swap(transaction,path,relative,record,approved_hash=None):
                captured.append(approved_hash)
                path.write_bytes(b'unauthenticated replacement')
                return original(transaction,path,relative,record,approved_hash=approved_hash)
            before={str(p):p.read_bytes() for p in esp.rglob('*') if p.is_file()}
            with patch.object(control.Transaction,'write_artifact',swap),                 self.assertRaisesRegex(ValueError,'authenticated preflight hash'):
                control.write(args,{'loaderVendor':'fedora','bootId':'this-boot'})
            self.assertEqual(captured,[receipt['approvedKernelSha256']])
            self.assertEqual(before,{str(p):p.read_bytes() for p in esp.rglob('*') if p.is_file()})
            self.assertFalse((root/'state/pending.json').exists())
            self.assertEqual(control.read_json(receipt_path),receipt)

    def test_artifact_api_cannot_bypass_complete_trio_publication(self):
        args=SimpleNamespace(esp='/fixture',receipt='/fixture/receipt',state='/fixture/state',
                             uuid='fixture',manifest='/fixture/manifest')
        receipt={'loaderVendor':'fedora','preparedBootId':'this-boot'}
        transaction=MagicMock()
        for name in ('shimx64.efi','grubx64.efi','mmx64.efi','deployer-vmlinuz'):
            args.destination='EFI/fedora/'+name
            with self.subTest(name=name),patch.object(control,'Transaction',return_value=transaction),                 patch.object(control,'read_json',return_value=receipt),patch.object(control,'ownership'):
                with self.assertRaisesRegex(ValueError,'cannot publish signed-chain'):
                    control.write(args,{'loaderVendor':'fedora','bootId':'this-boot'})
                transaction.__enter__.return_value.write_artifact.assert_not_called()

    def test_previous_boot_preflight_cannot_authorize_artifact_write(self):
        args=SimpleNamespace(esp='/fixture',receipt='/fixture/receipt',state='/fixture/state',
                             uuid='fixture',manifest='/fixture/manifest',destination='EFI/fedora/grub.cfg')
        receipt={'loaderVendor':'fedora','preparedBootId':'previous-boot'}
        transaction=MagicMock()
        with patch.object(control,'Transaction',return_value=transaction),             patch.object(control,'read_json',return_value=receipt),patch.object(control,'ownership'):
            with self.assertRaisesRegex(ValueError,'no authenticated preflight for this boot'):
                control.write(args,{'loaderVendor':'fedora','bootId':'this-boot'})
            transaction.__enter__.return_value.write_artifact.assert_not_called()

    def test_live_observation_is_passed_to_actual_operation(self):
        observed={'bootId':'this-boot','loaderVendor':'fedora','rootKind':'loop'}
        with patch.object(sys,'argv',['esp-control','prepare','--esp','/fixture','--uuid','fixture']),\
             patch.object(control,'observe_installed_boot',return_value=observed),\
             patch.object(control,'prepare',return_value={'cfgs':['efi/fedora/grub.cfg']}) as prepare,\
             patch('builtins.print'):
            control.main();self.assertIs(prepare.call_args.args[1],observed)


class SharedReceiptTests(unittest.TestCase):
    """#265, run 49866253316: the ESP receipt lived in the per-deployment /etc.
    A shutdown sync after ostree finalized a staged deployment updated only the
    old deployment's copy; the next boot refused the ESP."""

    def test_receipt_defaults_to_var_shared_by_every_deployment(self):
        captured={}
        def fake_prepare(args,observation):
            captured.update(vars(args));return {}
        args=['esp-control','prepare','--esp','/fixture','--uuid','fixture']
        with patch.object(sys,'argv',args),patch.object(control,'observe_installed_boot',return_value={}),\
             patch.object(control,'prepare',side_effect=fake_prepare),patch('builtins.print'):
            control.main()
        self.assertTrue(captured['receipt'].startswith('/var/lib/wootc/'))
        self.assertEqual(captured['legacy_receipt'],'/etc/wootc/esp-chain.json')

    def test_legacy_etc_receipt_is_adopted_once(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);legacy=root/'etc-receipt';shared=root/'var'/'receipt'
            control.atomic_json(legacy,{'schemaVersion':1,'files':{'a':'1'}})
            control.adopt_legacy_receipt(shared,legacy)
            self.assertEqual(control.read_json(shared),{'schemaVersion':1,'files':{'a':'1'}})
            # Later writes go to the shared receipt; a stale /etc copy (another
            # deployment's) never replaces it.
            control.atomic_json(shared,{'schemaVersion':1,'files':{'a':'2'}})
            control.adopt_legacy_receipt(shared,legacy)
            self.assertEqual(control.read_json(shared)['files'],{'a':'2'})

    def test_no_legacy_receipt_leaves_a_fresh_install_alone(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);shared=root/'receipt'
            control.adopt_legacy_receipt(shared,root/'absent')
            control.adopt_legacy_receipt(shared,None)
            self.assertFalse(shared.exists())

HOOK='usr/lib/wootc/wootc-attach-loop.sh'
def newc(*members):
    """What `find . | cpio -o -H newc` writes: GNU cpio stores ./a/b as a/b,
    and pads the archive with NUL to a whole number of 512-byte blocks."""
    out=b''
    for name,data in (*members,('TRAILER!!!',b'')):
        raw=name.encode()+b'\0'
        out+=b'070701'+b''.join(b'%08X'%n for n in (1,0o100755,0,0,1,0,len(data),0,0,0,0,len(raw),0))+raw
        out+=b'\0'*(-len(out)%4)+data;out+=b'\0'*(-len(out)%4)
    return out+b'\0'*(-len(out)%512)
OVERLAY=newc(('.',b''),(HOOK,b'#!/bin/sh\n'))

class MenuOnlyTests(unittest.TestCase):
    """#112: a refused signed-chain refresh left the ESP on an ostree= path that
    no longer existed. The menu-only path publishes grub.cfg and nothing else."""
    OLD=b'menuentry "x" {\n linux /EFI/wootc/phase2-vmlinuz ostree=/ostree/boot.1/default/a/0\n}\n'
    NEW=OLD.replace(b'boot.1',b'boot.0')
    BOOT={'loaderVendor':'fedora','bootId':'this-boot'}

    def setUp(self):
        temporary=tempfile.TemporaryDirectory();self.addCleanup(temporary.cleanup)
        self.root=Path(temporary.name);self.esp=self.root/'esp'
        files={'EFI/fedora/'+name:b'old '+name.encode() for name in control.FILES}
        files.update({'EFI/fedora/grub.cfg':self.OLD,'EFI/wootc/grub.cfg':self.OLD,
                      # Phase 1's deployer menu: owned, but not a Phase 2 menu.
                      'EFI/redhat/grub.cfg':b'linux /EFI/wootc/deployer-vmlinuz\n',
                      'EFI/wootc/phase2-vmlinuz':b'kernel','EFI/wootc/phase2-initramfs.img':b'initramfs'})
        for path,data in files.items():
            target=self.esp/path;target.parent.mkdir(parents=True,exist_ok=True);target.write_bytes(data)
        # Claimed before a write that never came: owned, but absent.
        self.set_manifest([*files,'EFI/gone/grub.cfg'])
        (self.esp/'EFI/ubuntu').mkdir();(self.esp/'EFI/ubuntu/grub.cfg').write_bytes(self.OLD)
        for name,data in (('kernel',b'kernel'),('initramfs',b'initramfs'),('menu',self.NEW)):
            (self.root/name).write_bytes(data)
        self.args=SimpleNamespace(esp=str(self.esp),receipt=str(self.root/'receipt'),state=str(self.root/'state'),
            uuid='fixture',manifest=str(self.root/'manifest'),kernel=str(self.root/'kernel'),
            initramfs=str(self.root/'initramfs'),source=str(self.root/'menu'),destination='EFI/fedora/grub.cfg',
            host='/fixture',efivars='/fixture',verifier='/fixture',updates='/fixture',versioned='/fixture')

    def set_manifest(self,paths):
        raw=('\n'.join(paths)+'\n').encode()
        (self.esp/'EFI/wootc/wootc-owned.txt').write_bytes(raw);(self.root/'manifest').write_bytes(raw)
    def snapshot(self):
        return {str(p.relative_to(self.esp)):p.read_bytes() for p in self.esp.rglob('*') if p.is_file()}
    def normal_prepare(self,kernel_error=None,vendors=('fedora',),refused={}):
        """The shipped prepare; only the signature tools and sources are fixtures.
        refused: the reason of verify_transition for each vendor it refuses."""
        sources={vendor:self.root/'updates/EFI'/vendor for vendor in vendors}
        for source in sources.values():
            source.mkdir(parents=True,exist_ok=True)
            for name in control.FILES:(source/name).write_bytes(b'old '+name.encode())
        (self.root/'updates/EFI.json').write_text('{"version":"1","timestamp":"2026-12-23T00:00:00Z"}')
        def verified(old,new,*_):
            if new.name in refused:raise ValueError(refused[new.name])
            return {'verified':True,'current':{n:control.digest(old/n) for n in control.FILES},
                    'candidate':{n:control.digest(new/n) for n in control.FILES}}
        refresh=control.Transaction.refresh
        verifier=MagicMock();verifier.return_value.authenticate.side_effect=kernel_error
        pe=MagicMock();pe.return_value.vendor_trust.return_value=([],[])
        with patch.multiple(control,freeze_sources=MagicMock(return_value=sources),verify_transition=verified,
                            Verifier=verifier,PE=pe,checked_database=MagicMock(return_value=[]),
                            efi_variable=MagicMock(),mok_trust=MagicMock(return_value=[])),\
             patch.object(control.Transaction,'refresh',lambda tx,*a:refresh(tx,*a,verify=verified)):
            return control.prepare(self.args,self.BOOT)
    def publish(self):
        for path in control.prepare_menu(self.args,self.BOOT)['cfgs']:
            self.args.destination=path;control.write_menu(self.args,self.BOOT)
    def assert_only_the_menus_changed(self,before):
        want=dict(before);want.update({'EFI/fedora/grub.cfg':self.NEW,'EFI/wootc/grub.cfg':self.NEW})
        self.assertEqual(self.snapshot(),want)
    def assert_refused(self,message):
        before=self.snapshot()
        receipt=Path(self.args.receipt);record=receipt.read_bytes() if receipt.exists() else None
        for operation in (control.prepare_menu,control.write_menu):
            with self.subTest(operation=operation.__name__),self.assertRaisesRegex(ValueError,message):
                operation(self.args,self.BOOT)
        self.assertEqual(self.snapshot(),before)
        self.assertEqual(receipt.read_bytes() if receipt.exists() else None,record)

    def test_first_run_publishes_the_owned_menus_and_leaves_no_receipt(self):
        before=self.snapshot();self.publish()
        self.assert_only_the_menus_changed(before)
        self.assertFalse(Path(self.args.receipt).exists())
        self.assertFalse((self.root/'state/pending.json').exists())
        self.normal_prepare()
        self.assertEqual(control.read_json(Path(self.args.receipt))['preparedBootId'],'this-boot')

    def test_with_a_receipt_only_the_menu_hashes_change(self):
        self.normal_prepare();old=control.read_json(Path(self.args.receipt))
        self.BOOT=dict(self.BOOT,bootId='next-boot')
        before=self.snapshot();self.publish()
        self.assert_only_the_menus_changed(before)
        new=control.read_json(Path(self.args.receipt))
        for path in ('efi/fedora/grub.cfg','efi/wootc/grub.cfg'):
            self.assertEqual(new['files'][path],control.digest(self.root/'menu'));old['files'][path]=new['files'][path]
        self.assertEqual(new,old)
        # No prepared chain: the normal write still refuses on this boot.
        with self.assertRaisesRegex(ValueError,'no authenticated preflight'):control.write(self.args,self.BOOT)
        self.normal_prepare()

    def test_a_prepare_that_refuses_the_kernel_can_be_followed_by_the_menu(self):
        with self.assertRaisesRegex(ValueError,'bad signature'):self.normal_prepare(ValueError('bad signature'))
        before=self.snapshot();self.publish();self.assert_only_the_menus_changed(before)
        self.assertNotIn('approvedKernelSha256',control.read_json(Path(self.args.receipt)))
        self.normal_prepare()

    def test_no_unique_source_names_each_vendor_and_reason_and_writes_nothing(self):
        # wootc-esp-sync sends only the last stderr line to the kernel log (#733).
        two=('fedora','centos')
        for vendors,refused,shown in (
                (('fedora',),{'fedora':'SBAT component\n revoked: shim'},['fedora: SBAT component revoked: shim']),
                (two,{'fedora':'reason one','centos':'reason two'},['fedora: reason one','centos: reason two']),
                (two,{},['fedora','centos'])):
            with self.subTest(vendors=vendors,refused=refused):
                before=self.snapshot()
                with self.assertRaisesRegex(ValueError,'no unique') as caught:
                    self.normal_prepare(vendors=vendors,refused=refused)
                for text in shown:self.assertIn(text,str(caught.exception))
                self.assertNotIn('\n',str(caught.exception))
                self.assertEqual(self.snapshot(),before)
                self.assertFalse(Path(self.args.receipt).exists())
        # One valid source among refused ones is still accepted.
        self.normal_prepare(vendors=two,refused={'centos':'reason two'})
        self.assertEqual(control.read_json(Path(self.args.receipt))['sourceVendor'],'fedora')

    def test_a_different_kernel_or_initramfs_writes_nothing(self):
        # The last one has bytes in front that are not the deployer's overlay.
        for with_receipt in (False,True):
            if with_receipt:self.normal_prepare()
            for name,data in (('phase2-vmlinuz',b'other'),('phase2-initramfs.img',b'other'),
                              ('phase2-initramfs.img',b'overlay'+b'initramfs')):
                source=self.root/('kernel' if name=='phase2-vmlinuz' else 'initramfs')
                target=self.esp/'EFI/wootc'/name
                with self.subTest(name=name,data=data,receipt=with_receipt):
                    kept=(source,source.read_bytes()) if with_receipt else (target,target.read_bytes())
                    kept[0].write_bytes(data)
                    self.assert_refused(name+'.*differs')
                    kept[0].write_bytes(kept[1])

    def test_the_deployer_overlay_before_the_same_initramfs_is_accepted(self):
        # A fresh install: build_phase2_initrd wrote the ESP initramfs (#112).
        (self.esp/'EFI/wootc/phase2-initramfs.img').write_bytes(OVERLAY+b'initramfs')
        for with_receipt in (False,True):
            with self.subTest(receipt=with_receipt):
                if with_receipt:self.normal_prepare()
                for path in ('EFI/fedora/grub.cfg','EFI/wootc/grub.cfg'):
                    self.assertEqual((self.esp/path).read_bytes(),self.OLD)
                before=self.snapshot();self.publish();self.assert_only_the_menus_changed(before)
                self.assertEqual(Path(self.args.receipt).exists(),with_receipt)
            if not with_receipt:
                for path in ('EFI/fedora/grub.cfg','EFI/wootc/grub.cfg'):(self.esp/path).write_bytes(self.OLD)

    def test_anything_but_overlay_and_the_same_initramfs_writes_nothing(self):
        kernel,initramfs='phase2-vmlinuz','phase2-initramfs.img'
        cases=(('another initramfs',initramfs,OVERLAY+b'other',b'initramfs'),
               ('trailing bytes',initramfs,OVERLAY+b'initramfs'+b'more',b'initramfs'),
               ('bytes between',initramfs,OVERLAY+b'more'+b'initramfs',b'initramfs'),
               ('bytes in front',initramfs,b'more'+OVERLAY+b'initramfs',b'initramfs'),
               ('no wootc hook',initramfs,newc(('.',b''),('usr/bin/other',b'x'))+b'initramfs',b'initramfs'),
               ('longer hook name',initramfs,newc((HOOK+'.bak',b'x'))+b'initramfs',b'initramfs'),
               ('no end record',initramfs,OVERLAY[:OVERLAY.index(b'TRAILER!!!')]+b'initramfs',b'initramfs'),
               ('empty default initramfs',initramfs,OVERLAY,b''),
               ('both initramfs empty',initramfs,b'',b''),
               ('overlay before the kernel',kernel,OVERLAY+b'kernel',b'kernel'))
        pristine=self.snapshot()
        for with_receipt in (False,True):
            for label,name,on_esp,default in cases:
                with self.subTest(label,receipt=with_receipt):
                    Path(self.args.receipt).unlink(missing_ok=True)
                    for path,data in pristine.items():(self.esp/path).write_bytes(data)
                    source=self.root/('kernel' if name==kernel else 'initramfs');kept=source.read_bytes()
                    (self.esp/'EFI/wootc'/name).write_bytes(on_esp)
                    if with_receipt:self.normal_prepare()
                    source.write_bytes(default)
                    self.assert_refused(name+'.*differs')
                    source.write_bytes(kept)

    def test_an_overlay_the_receipt_does_not_own_writes_nothing(self):
        self.normal_prepare()
        (self.esp/'EFI/wootc/phase2-initramfs.img').write_bytes(OVERLAY+b'initramfs')
        self.assert_refused('changed outside transaction')
        # The bytes that are compared must be the owned ones on their own account.
        with patch.object(control,'ownership'):self.assert_refused('phase2-initramfs.img.*differs')

    def test_failed_ownership_writes_nothing(self):
        owned=(self.root/'manifest').read_text().splitlines()
        self.set_manifest([path for path in owned if path!='EFI/wootc/phase2-initramfs.img'])
        self.assert_refused('did not claim')
        self.set_manifest(owned);(self.root/'manifest').write_text('EFI/fedora/grub.cfg\n')
        self.assert_refused('manifest differs')
        self.set_manifest(owned);self.normal_prepare()
        (self.esp/'EFI/fedora/shimx64.efi').write_bytes(b'foreign shim')
        self.assert_refused('changed outside transaction')

    def test_another_loader_vendor_writes_nothing(self):
        self.normal_prepare();self.BOOT=dict(self.BOOT,loaderVendor='redhat')
        self.assert_refused('loader differs')

    def test_only_an_owned_phase2_menu_is_a_destination(self):
        for with_receipt in (False,True):
            if with_receipt:self.normal_prepare()
            before=self.snapshot()
            for destination in ('EFI/fedora/shimx64.efi','EFI/fedora/grubx64.efi','EFI/fedora/mmx64.efi',
                                'EFI/wootc/phase2-vmlinuz','EFI/wootc/phase2-initramfs.img','EFI/wootc/wootc-owned.txt',
                                'EFI/ubuntu/grub.cfg','EFI/redhat/grub.cfg','EFI/gone/grub.cfg','../grub.cfg'):
                self.args.destination=destination
                with self.subTest(destination=destination,receipt=with_receipt),self.assertRaises(ValueError):
                    control.write_menu(self.args,self.BOOT)
            self.assertEqual(self.snapshot(),before)

    def test_an_interrupted_first_menu_write_rolls_back_without_a_receipt(self):
        before=self.snapshot()
        class PowerLoss(BaseException):pass
        def cut(*_):raise PowerLoss
        with patch.object(control.Transaction,'recover',side_effect=[None,PowerLoss]),\
             patch.object(control.Transaction,'replace_verified',cut),self.assertRaises(PowerLoss):
            control.write_menu(self.args,self.BOOT)
        (self.esp/'EFI/fedora/grub.cfg').write_bytes(self.NEW)
        self.assertTrue((self.root/'state/pending.json').exists())
        control.prepare_menu(self.args,self.BOOT)
        self.assertEqual(self.snapshot(),before)
        self.assertFalse(Path(self.args.receipt).exists())
        self.normal_prepare()

    def test_the_menu_actions_observe_this_boot_first(self):
        for action in ('prepare-menu','write-menu'):
            argv=['esp-control',action,'--esp','/fixture','--uuid','fixture','--kernel','k','--initramfs','i',
                  '--source','s','--destination','d']
            with self.subTest(action=action),patch.object(sys,'argv',argv),\
                 patch.object(control,'observe_installed_boot',side_effect=ValueError('native ancestry')),\
                 patch.object(control,'prepare_menu') as prepare,patch.object(control,'write_menu') as write:
                with self.assertRaisesRegex(ValueError,'native ancestry'):control.main()
                prepare.assert_not_called();write.assert_not_called()

if __name__=='__main__':unittest.main()
