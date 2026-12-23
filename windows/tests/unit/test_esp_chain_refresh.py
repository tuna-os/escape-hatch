#!/usr/bin/env python3
"""Actual shell consumer ordering; cryptographic policy has separate controls."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
ROOT=Path(__file__).resolve().parents[2]

class ConsumerTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name);self.esp=self.root/'esp';self.boot=self.root/'boot'
        (self.esp/'EFI/wootc').mkdir(parents=True);(self.esp/'EFI/fedora').mkdir()
        (self.esp/'EFI/fedora/grub.cfg').write_text('original config')
        (self.boot/'loader/entries').mkdir(parents=True)
        (self.boot/'vmlinuz-new').write_bytes(b'kernel')
        (self.boot/'initrd-new').write_bytes(b'initrd')
        (self.boot/'loader/entries/test.conf').write_text('linux /vmlinuz-new\ninitrd /initrd-new\noptions ro\n')
        self.cmd=self.root/'cmdline';self.cmd.write_text('loop=/wootc/disks/root.disk wootc.host_uuid=0123456789ABCDEF\n')
        self.calls=self.root/'calls';self.control=self.root/'control.py'
        self.control.write_text('''import json,os,sys
from pathlib import Path
args=sys.argv[1:]
with open(os.environ['CALLS'],'a') as stream:stream.write(json.dumps(args)+'\\n')
if args[0].startswith('prepare'):
 if os.environ.get('REFUSE'):sys.exit('[wootc-esp-control] refusing refresh: fixture reason '+'x'*400)
 print(os.environ.get('PREPARED',json.dumps({'cfgs':['EFI/fedora/grub.cfg'],'chainChanged':False})))
else:
 destination=args[args.index('--destination')+1]
 source=args[args.index('--source')+1]
 esp=args[args.index('--esp')+1]
 (Path(esp)/destination).write_bytes(Path(source).read_bytes())
''')
        # Execute through a real shell/Python wrapper on an executable filesystem.
        self.wrapper=self.root/'control'
        self.wrapper.write_text('#!/bin/sh\nexec python3 "'+str(self.control)+'" "$@"\n');self.wrapper.chmod(0o755)
        probe=subprocess.run([str(self.wrapper),'prepare'],env=dict(os.environ,CALLS=str(self.calls)),capture_output=True)
        self.assertEqual(probe.returncode,0,'fixture filesystem must execute scripts')
        self.calls.unlink()
        self.env=dict(os.environ,WOOTC_ESP_DIR=str(self.esp),WOOTC_BOOT_DIR=str(self.boot),
                      WOOTC_CMDLINE=str(self.cmd),WOOTC_ESP_UUID='fixture',
                      WOOTC_ESP_CONTROL=str(self.wrapper),CALLS=str(self.calls),
                      WOOTC_KMSG=str(self.root/'kmsg'))
    def run_sync(self):return subprocess.run(['bash',str(ROOT/'payload/migration/wootc-esp-sync')],env=self.env,capture_output=True,text=True)
    def snapshot(self):return {str(p.relative_to(self.esp)):p.read_bytes() for p in self.esp.rglob('*') if p.is_file()}
    def test_refused_preflight_writes_nothing(self):
        before=self.snapshot();self.env['REFUSE']='1'
        self.assertNotEqual(self.run_sync().returncode,0);self.assertEqual(self.snapshot(),before)
        calls=[json.loads(line)[0] for line in self.calls.read_text().splitlines()]
        self.assertEqual(calls,['prepare','prepare-menu'])
    def test_malformed_controller_response_writes_nothing(self):
        before=self.snapshot();self.env['PREPARED']='{"cfgs":["../foreign/grub.cfg"]}'
        self.assertNotEqual(self.run_sync().returncode,0);self.assertEqual(self.snapshot(),before)
    def test_prepare_precedes_each_delegated_artifact_write(self):
        result=self.run_sync();self.assertEqual(result.returncode,0,result.stderr)
        calls=[json.loads(line) for line in self.calls.read_text().splitlines()]
        self.assertEqual(calls[0][0],'prepare');self.assertTrue(all(call[0]=='write' for call in calls[1:]))
        self.assertEqual((self.esp/'EFI/wootc/phase2-vmlinuz').read_bytes(),b'kernel')
        self.assertIn('Windows',(self.esp/'EFI/fedora/grub.cfg').read_text())
    def test_neighboring_systemd_binary_does_not_change_observed_shim_route(self):
        folder=self.esp/'EFI/systemd';folder.mkdir()
        neighbor=folder/'systemd-bootx64.efi';neighbor.write_bytes(b'foreign neighboring bootloader')
        result=self.run_sync();self.assertEqual(result.returncode,0,result.stderr)
        self.assertEqual(neighbor.read_bytes(),b'foreign neighboring bootloader')
        self.assertFalse((self.esp/'loader').exists())
        self.assertIn('Windows',(self.esp/'EFI/fedora/grub.cfg').read_text())
        calls=[json.loads(line) for line in self.calls.read_text().splitlines()]
        destinations=[call[call.index('--destination')+1] for call in calls if call[0]=='write']
        self.assertIn('EFI/fedora/grub.cfg',destinations)
        self.assertTrue(all(not path.startswith('loader/') for path in destinations))

    def test_chain_prepare_runs_without_kernel_pair(self):
        (self.boot/'initrd-new').unlink()
        result=self.run_sync();self.assertEqual(result.returncode,0,result.stderr)
        calls=[json.loads(line) for line in self.calls.read_text().splitlines()]
        self.assertEqual(len(calls),1);self.assertEqual(calls[0][0],'prepare')
        self.assertNotIn('--kernel',calls[0])

    def test_systemd_record_refreshes_kernel_and_loader_entry_without_trio(self):
        # The deployer's BOOTLOADER=systemd record (composefs-native images):
        # no shim/GRUB/MokManager trio exists, so the controller is never asked.
        self.env['BOOTLOADER']='systemd'
        result=self.run_sync();self.assertEqual(result.returncode,0,result.stderr)
        self.assertFalse(self.calls.exists())
        self.assertEqual((self.esp/'EFI/wootc/phase2-vmlinuz').read_bytes(),b'kernel')
        self.assertEqual((self.esp/'EFI/wootc/phase2-initramfs.img').read_bytes(),b'initrd')
        entry=(self.esp/'loader/entries/wootc.conf').read_text()
        self.assertIn('linux /EFI/wootc/phase2-vmlinuz\n',entry)
        self.assertIn('loop=/wootc/disks/root.disk',entry)
        self.assertIn('wootc.host_uuid=0123456789ABCDEF',entry)
        self.assertEqual((self.esp/'EFI/fedora/grub.cfg').read_text(),'original config')
        again=self.run_sync();self.assertEqual(again.returncode,0,again.stderr)
        self.assertIn('ESP already current',again.stdout)

    def test_missing_controller_refreshes_marked_grub_config_only(self):
        (self.esp/'EFI/fedora/grub.cfg').write_text('# wootc Phase 2 - old\n')
        (self.esp/'EFI/fedora/shimx64.efi').write_bytes(b'installed shim')
        self.env['WOOTC_ESP_CONTROL']=str(self.root/'absent-control')
        result=self.run_sync();self.assertEqual(result.returncode,0,result.stderr)
        self.assertEqual((self.esp/'EFI/wootc/phase2-vmlinuz').read_bytes(),b'kernel')
        config=(self.esp/'EFI/fedora/grub.cfg').read_text()
        self.assertIn('loop=/wootc/disks/root.disk',config);self.assertIn('Windows',config)
        self.assertEqual((self.esp/'EFI/fedora/shimx64.efi').read_bytes(),b'installed shim')
        self.assertFalse((self.esp/'loader').exists())

    def test_missing_controller_never_rewrites_unmarked_config(self):
        before=self.snapshot();self.env['WOOTC_ESP_CONTROL']=str(self.root/'absent-control')
        result=self.run_sync();self.assertEqual(result.returncode,0,result.stderr)
        self.assertEqual(self.snapshot(),before)

    # "Replace Windows", stage 3 (media-writer#35): the menu after the move.
    SOURCE='0f0f0f0f-2222-4222-8222-222222222222'
    NATIVE='0f0f0f0f-9999-4999-8999-999999999999'
    def graduate(self,state='graduated'):
        install=self.root/'host/wootc/install';install.mkdir(parents=True)
        (install/'linux-graduation.json').write_text(json.dumps({'schemaVersion':1,'state':state,
            'bootPartitionGuid':'bbbbbbbb-0000-0000-0000-000000000002','rootPartitionGuid':'cccccccc-0000-0000-0000-000000000003',
            'filesystem':'xfs','sourceBootUuid':'0b0b0b0b-1111-4111-8111-111111111111','sourceRootUuid':self.SOURCE,
            'nativeBootUuid':'0b0b0b0b-9999-4999-8999-999999999999','nativeRootUuid':self.NATIVE}))
        self.env['WOOTC_HOST_DIR']=str(self.root/'host')
        (self.boot/'loader/entries/test.conf').write_text('linux /vmlinuz-new\ninitrd /initrd-new\noptions root=UUID='+self.SOURCE+' rw boot=UUID=0b0b0b0b-1111-4111-8111-111111111111 ostree=/ostree/boot.1/x\n')
    def entries(self,config):
        blocks=config.split('\nmenuentry ')[1:]
        return ['menuentry '+b.split('\n}')[0]+'\n}' for b in blocks]
    def test_menu_carries_the_one_time_move_hook_before_graduation(self):
        self.graduate(state='copying')
        result=self.run_sync();self.assertEqual(result.returncode,0,result.stderr)
        config=(self.esp/'EFI/fedora/grub.cfg').read_text()
        self.assertIn('load_env -f /EFI/wootc/grubenv wootc_graduate',config)
        self.assertIn('save_env -f /EFI/wootc/grubenv wootc_graduate',config)
        self.assertIn('set default=0\n',config)
        first=self.entries(config)[0]
        self.assertIn('/EFI/wootc/phase2-vmlinuz',first);self.assertIn('${wootc_graduate_args}',first)
        self.assertNotIn('native-vmlinuz',config);self.assertFalse((self.esp/'EFI/wootc/native-vmlinuz').exists())
    def test_phase2_boot_after_graduation_adds_native_default(self):
        self.graduate()
        result=self.run_sync();self.assertEqual(result.returncode,0,result.stderr)
        config=(self.esp/'EFI/fedora/grub.cfg').read_text()
        self.assertIn('set default=wootc-native\n',config)
        phase2,native,windows=self.entries(config)
        self.assertIn('/EFI/wootc/phase2-vmlinuz',phase2);self.assertIn('root=UUID='+self.SOURCE,phase2)
        self.assertIn('loop=/wootc/disks/root.disk',phase2)
        self.assertIn('--id wootc-native',native);self.assertIn('/EFI/wootc/native-vmlinuz',native)
        self.assertIn('root=UUID='+self.NATIVE,native);self.assertIn('wootc.host_uuid=',native)
        self.assertNotIn('loop=',native);self.assertNotIn(self.SOURCE,native)
        # /boot by its copy too (run 47532598187 kept the boot=UUID= of root.disk).
        self.assertIn('boot=UUID=0b0b0b0b-9999-4999-8999-999999999999',native)
        self.assertNotIn('0b0b0b0b-1111-4111-8111-111111111111',native)
        self.assertIn('Windows',windows)
        self.assertEqual((self.esp/'EFI/wootc/native-vmlinuz').read_bytes(),b'kernel')
        self.assertEqual((self.esp/'EFI/wootc/native-initramfs.img').read_bytes(),b'initrd')
    def test_native_boot_refreshes_native_pair_and_keeps_the_way_back(self):
        self.graduate()
        self.assertEqual(self.run_sync().returncode,0)
        phase2_before=self.entries((self.esp/'EFI/fedora/grub.cfg').read_text())[0]
        # The native system updated: a new kernel, its own root=UUID=.
        (self.boot/'vmlinuz-new').write_bytes(b'native kernel 2')
        (self.boot/'loader/entries/test.conf').write_text('linux /vmlinuz-new\ninitrd /initrd-new\noptions root=UUID='+self.NATIVE+' rw ostree=/ostree/boot.0/y\n')
        self.cmd.write_text('root=UUID='+self.NATIVE+' wootc.host_uuid=0123456789ABCDEF\n')
        self.calls.unlink()
        result=self.run_sync();self.assertEqual(result.returncode,0,result.stderr)
        self.assertFalse(self.calls.exists(),'the loop-measuring controller ran on a native boot')
        self.assertEqual((self.esp/'EFI/wootc/native-vmlinuz').read_bytes(),b'native kernel 2')
        self.assertEqual((self.esp/'EFI/wootc/phase2-vmlinuz').read_bytes(),b'kernel')
        config=(self.esp/'EFI/fedora/grub.cfg').read_text()
        phase2,native,_=self.entries(config)
        self.assertEqual(phase2,phase2_before)
        self.assertIn('ostree=/ostree/boot.0/y',native);self.assertIn('root=UUID='+self.NATIVE,native)
        self.assertIn('set default=wootc-native\n',config)
    def test_native_boot_without_a_phase2_entry_writes_nothing(self):
        self.graduate()
        (self.esp/'EFI/fedora/grub.cfg').write_text('# wootc Phase 2 - old\nmenuentry "Windows" {\n}\n')
        self.cmd.write_text('root=UUID='+self.NATIVE+' wootc.host_uuid=0123456789ABCDEF\n')
        before=self.snapshot()
        result=self.run_sync();self.assertEqual(result.returncode,0,result.stderr)
        self.assertEqual(self.snapshot(),before)
    def test_a_request_that_grub_could_not_clear_is_cleared_after_boot(self):
        env=self.esp/'EFI/wootc/grubenv'
        body=b'# GRUB Environment Block\nwootc_graduate=bbbbbbbb-0000-0000-0000-000000000002,cccccccc-0000-0000-0000-000000000003\n'
        env.write_bytes(body+b'#'*(1024-len(body)))
        result=self.run_sync();self.assertEqual(result.returncode,0,result.stderr)
        data=env.read_bytes()
        self.assertEqual(len(data),1024)
        self.assertTrue(data.startswith(b'# GRUB Environment Block\nwootc_graduate=\n#'))
        self.assertEqual(data.rstrip(b'#'),b'# GRUB Environment Block\nwootc_graduate=\n')

    # Stage 4 ("Remove Windows"): the stage record on the Linux root drives
    # the native entry and the menu.
    def remove_windows_stage(self,stage):
        rw=self.root/'rw';rw.mkdir(exist_ok=True)
        (rw/'remove-windows.json').write_text(json.dumps({'schemaVersion':1,'stage':stage}))
        self.env['WOOTC_RW_DIR']=str(rw)
    def native_boot(self):
        self.graduate()
        self.assertEqual(self.run_sync().returncode,0)
        self.cmd.write_text('root=UUID='+self.NATIVE+' wootc.host_uuid=0123456789ABCDEF\n')
        (self.boot/'loader/entries/test.conf').write_text('linux /vmlinuz-new\ninitrd /initrd-new\noptions root=UUID='+self.NATIVE+' rw wootc.host_uuid=0123456789ABCDEF ostree=/ostree/boot.0/y\n')
    def test_detached_native_entry_no_longer_mounts_windows(self):
        self.native_boot();self.remove_windows_stage('detach-armed')
        result=self.run_sync();self.assertEqual(result.returncode,0,result.stderr)
        config=(self.esp/'EFI/fedora/grub.cfg').read_text()
        native=[e for e in self.entries(config) if '--id wootc-native' in e][0]
        self.assertNotIn('wootc.host_uuid=',native);self.assertIn('root=UUID='+self.NATIVE,native)
        self.assertIn('${wootc_native_args}',native)
        self.assertIn('/EFI/wootc/phase2-vmlinuz',config);self.assertIn('menuentry "Windows"',config)
    def test_after_windows_is_deleted_the_menu_has_only_linux(self):
        self.native_boot();self.remove_windows_stage('done')
        (self.root/'host/wootc/install/linux-graduation.json').rename(self.root/'rw/linux-graduation.json')
        result=self.run_sync();self.assertEqual(result.returncode,0,result.stderr)
        config=(self.esp/'EFI/fedora/grub.cfg').read_text()
        entries=self.entries(config)
        self.assertEqual(len(entries),1,config);self.assertIn('/EFI/wootc/native-vmlinuz',entries[0])
        self.assertNotIn('Windows',config);self.assertNotIn('phase2-vmlinuz',config)
        self.assertIn('set default=wootc-native\n',config)
        self.assertIn('load_env -f /EFI/wootc/grubenv wootc_graduate wootc_varmove',config)
    def test_clearing_a_stuck_graduation_keeps_the_var_move(self):
        env=self.esp/'EFI/wootc/grubenv'
        body=b'# GRUB Environment Block\nwootc_graduate=a,b\nwootc_varmove=cccccccc-0000-0000-0000-000000000007\n'
        env.write_bytes(body+b'#'*(1024-len(body)))
        self.assertEqual(self.run_sync().returncode,0)
        data=env.read_bytes()
        self.assertEqual(len(data),1024);self.assertIn(b'\nwootc_varmove=cccccccc-0000-0000-0000-000000000007\n',data)
        self.assertIn(b'\nwootc_graduate=\n',data)

    # #617: the synced menu keeps the name, the console policy and the Secure
    # Boot fallback of the menu that deploy.sh staged.
    def deployed_conf(self,name,console,*lines):
        """host-esp.conf as deploy.sh's own writer records it."""
        deploy=(ROOT/'payload/deployer/deploy.sh').read_text()
        self.assertIn('\nwrite_host_esp_conf() {',deploy)
        start=deploy.index('\nwrite_host_esp_conf() {')
        writer=deploy[start:deploy.index('\n}\n',start)+3]
        env=dict(os.environ,DEPLOY_ROOT=str(self.root/'deploy'),ESP_UUID='1234-5678',SOURCE_IMAGE='ghcr.io/x/y:z',
                 FILESYSTEM='xfs',DISTRO_NAME=name,PHASE2_CONSOLE=console)
        subprocess.run(['bash','-euc',writer+'write_host_esp_conf "$@"','bash',*lines],env=env,check=True)
        conf=self.root/'deploy/etc/wootc/host-esp.conf'
        self.env['WOOTC_ESP_CONF']=str(conf)
        return conf.read_text()
    def bls_options(self,options):
        (self.boot/'loader/entries/test.conf').write_text('linux /vmlinuz-new\ninitrd /initrd-new\noptions '+options+'\n')
    def synced_menu(self):
        result=self.run_sync();self.assertEqual(result.returncode,0,result.stderr)
        return self.entries((self.esp/'EFI/fedora/grub.cfg').read_text())
    def linux_args(self,entry):
        return next(line.split() for line in entry.splitlines() if line.strip().startswith('linux '))
    def test_product_menu_keeps_the_name_and_the_quiet_boot(self):
        conf=self.deployed_conf("Bluefin's Classic (LTS)",'quiet')
        self.assertIn('HOST_ESP_UUID=1234-5678\n',conf);self.assertIn('SOURCE_IMAGE_REF=ghcr.io/x/y:z\n',conf)
        self.bls_options('ro rhgb quiet splash')
        phase2=self.synced_menu()[0]
        self.assertTrue(phase2.startswith('menuentry "Bluefin\'s Classic (LTS)" {'),phase2)
        self.assertNotIn('wootc Linux',phase2)
        args=self.linux_args(phase2)
        for arg in ('quiet','rhgb','splash'):self.assertEqual(args.count(arg),1,args)
        self.assertNotIn('console=tty1',args)
    def test_product_menu_is_quiet_when_the_image_does_not_ask_for_it(self):
        # deploy.sh adds quiet to its own menu; the source options lack it.
        self.deployed_conf('Bazzite','quiet')
        args=self.linux_args(self.synced_menu()[0])
        self.assertEqual(args.count('quiet'),1,args)
    def test_observed_install_keeps_the_verbose_console(self):
        self.deployed_conf('Bazzite','verbose');self.bls_options('ro rhgb quiet splash')
        args=self.linux_args(self.synced_menu()[0])
        self.assertIn('console=tty1',args)
        for arg in ('quiet','rhgb','splash'):self.assertNotIn(arg,args)
    def test_install_without_the_record_keeps_the_old_title_and_its_own_options(self):
        self.bls_options('ro rhgb quiet')
        phase2=self.synced_menu()[0];args=self.linux_args(phase2)
        self.assertTrue(phase2.startswith('menuentry "wootc Linux" {'),phase2)
        self.assertIn('quiet',args);self.assertIn('rhgb',args);self.assertNotIn('console=tty1',args)
    # #736: the arguments of `ujust check-anticheat --set-kargs` are the user's.
    EAC_ARGS=('lockdown=integrity','iommu.passthrough=0','sysctl.kernel.kexec_load_disabled=1')
    def test_the_synced_menu_keeps_the_users_anticheat_arguments(self):
        self.deployed_conf('Bazzite','quiet')
        self.bls_options('ro rhgb quiet '+' '.join(self.EAC_ARGS))
        args=self.linux_args(self.synced_menu()[0])
        for arg in self.EAC_ARGS:self.assertEqual(args.count(arg),1,args)
    def test_the_synced_menu_adds_no_kexec_argument(self):
        self.deployed_conf('Bazzite','quiet');self.bls_options('ro rhgb quiet')
        self.assertNotIn('kexec',' '.join(self.linux_args(self.synced_menu()[0])))
    def test_the_deployer_removes_only_console_arguments_of_the_image(self):
        deploy=(ROOT/'payload/deployer/deploy.sh').read_text()
        filters=[line.strip() for line in deploy.splitlines() if line.strip().startswith('ROOT_OPTIONS=')]
        self.assertEqual(len(filters),4,filters)
        source='ro root=UUID=x ostree=/ostree/boot.1/default/0 quiet rhgb $tuned_params '+' '.join(self.EAC_ARGS)
        self.bls_options(source)
        for pair in (filters[:2],filters[2:]):
            result=subprocess.run(['bash','-euo','pipefail','-c','\n'.join(pair)+'\nprintf %s "$ROOT_OPTIONS"'],
                                  env=dict(os.environ,BLS_DIR=str(self.boot/'loader/entries')),capture_output=True,text=True)
            self.assertEqual(result.returncode,0,result.stderr)
            self.assertEqual(result.stdout.split(),[arg for arg in source.split() if arg not in ('quiet','rhgb','$tuned_params')])
    def test_refused_kernel_is_recorded_and_windows_starts(self):
        self.deployed_conf('Bazzite','quiet')
        lines=[line.strip() for line in self.synced_menu()[0].splitlines()]
        linux=next(i for i,line in enumerate(lines) if line.startswith('linux '))
        # GRUB's $? of the linux command, read before anything else runs.
        self.assertEqual(lines[linux+1],'set wootc_linux_status="$?"')
        self.assertTrue(lines[linux+2].startswith('initrd '))
        steps=['if [ "${wootc_linux_status}" != "0" ]; then','set wootc_kernel_refused=1',
               'save_env -f /EFI/wootc/grubenv wootc_kernel_refused',
               'chainloader /EFI/Microsoft/Boot/bootmgfw.efi','fi']
        for step in steps:self.assertIn(step,lines)
        self.assertEqual([lines.index(s) for s in steps],sorted(lines.index(s) for s in steps))
    def test_graduated_menu_names_both_entries_and_a_native_boot_keeps_the_fallback(self):
        self.deployed_conf('Bazzite','quiet');self.graduate()
        phase2,native,_=self.synced_menu()
        self.assertIn('menuentry "Bazzite (from the Windows drive)" {',phase2)
        self.assertIn('menuentry "Bazzite" --id wootc-native {',native)
        self.assertIn('quiet',self.linux_args(native));self.assertNotIn('console=tty1',native)
        self.cmd.write_text('root=UUID='+self.NATIVE+' wootc.host_uuid=0123456789ABCDEF\n')
        self.bls_options('root=UUID='+self.NATIVE+' rw')
        kept=self.synced_menu()[0]
        self.assertEqual(kept,phase2);self.assertIn('wootc_kernel_refused=1',kept)
    def test_systemd_boot_entry_keeps_the_name_and_the_quiet_boot(self):
        self.deployed_conf('Bazzite','quiet','BOOTLOADER=systemd')
        result=self.run_sync();self.assertEqual(result.returncode,0,result.stderr)
        entry=(self.esp/'loader/entries/wootc.conf').read_text()
        self.assertIn('title Bazzite\n',entry)
        options=next(line for line in entry.splitlines() if line.startswith('options ')).split()
        self.assertIn('quiet',options);self.assertNotIn('console=tty1',options)

    # #112: prepare refused, and the ESP menu kept an ostree= path that a
    # kernel-argument change had removed. These run the shipped controller;
    # only its observation of the boot and the refusal are fixtures.
    def refusing_controller(self,observation="{'loaderVendor':'fedora','bootId':'this-boot'}"):
        for name in ('shimx64.efi','grubx64.efi','mmx64.efi'):(self.esp/'EFI/fedora'/name).write_bytes(name.encode())
        (self.esp/'EFI/wootc/phase2-vmlinuz').write_bytes(b'kernel')
        (self.esp/'EFI/wootc/phase2-initramfs.img').write_bytes(b'initrd')
        (self.esp/'EFI/fedora/grub.cfg').write_text('# wootc\nlinux /EFI/wootc/phase2-vmlinuz ostree=/ostree/boot.1/default/a/0\n')
        manifest='\n'.join(sorted(self.snapshot()))
        (self.esp/'EFI/wootc/wootc-owned.txt').write_text(manifest);(self.root/'manifest').write_text(manifest)
        self.bls_options('ro ostree=/ostree/boot.0/default/a/0')
        self.control.write_text('''import importlib.machinery,importlib.util,json,os,sys
with open(os.environ['CALLS'],'a') as stream:stream.write(json.dumps(sys.argv[1:])+'\\n')
os.environ['WOOTC_CHAIN_LIBRARY']=%r
loader=importlib.machinery.SourceFileLoader('esp_control',%r)
control=importlib.util.module_from_spec(importlib.util.spec_from_loader('esp_control',loader));loader.exec_module(control)
def observe(*_):return %s
def refuse(*_):raise ValueError('fixture reason')
control.observe_installed_boot=observe;control.prepare=refuse
sys.argv+=['--state',%r,'--receipt',%r,'--legacy-receipt',%r,'--manifest',%r]
try:control.main()
except ValueError as error:sys.exit('[wootc-esp-control] refusing refresh: '+str(error))
'''%(str(ROOT/'payload/migration/lib'),str(ROOT/'payload/migration/wootc-esp-control'),observation,
     *(str(self.root/name) for name in ('state','receipt','absent','manifest'))))
    def kmsg(self):return (self.root/'kmsg').read_text().splitlines()
    def test_refused_chain_with_the_same_pair_updates_only_the_menu(self):
        self.refusing_controller();before=self.snapshot()
        result=self.run_sync();self.assertNotEqual(result.returncode,0)
        after=self.snapshot();menu=after.pop('EFI/fedora/grub.cfg').decode();before.pop('EFI/fedora/grub.cfg')
        self.assertEqual(after,before)
        self.assertIn('ostree=/ostree/boot.0/default/a/0',menu);self.assertNotIn('boot.1',menu)
        self.assertIn('NOT refreshed',result.stdout);self.assertFalse((self.root/'receipt').exists())
        # The next sync changes nothing, and the unit still fails.
        before=self.snapshot()
        self.assertNotEqual(self.run_sync().returncode,0);self.assertEqual(self.snapshot(),before)
    def test_refused_chain_with_another_pair_writes_nothing(self):
        self.refusing_controller()
        for name in ('vmlinuz-new','initrd-new'):
            data=(self.boot/name).read_bytes();(self.boot/name).write_bytes(b'updated');before=self.snapshot()
            with self.subTest(name=name):
                self.assertNotEqual(self.run_sync().returncode,0);self.assertEqual(self.snapshot(),before)
            (self.boot/name).write_bytes(data)
    def test_failed_ownership_or_observation_writes_nothing(self):
        self.refusing_controller();(self.root/'manifest').write_text('EFI/fedora/grub.cfg');before=self.snapshot()
        self.assertNotEqual(self.run_sync().returncode,0);self.assertEqual(self.snapshot(),before)
        self.refusing_controller('refuse()');before=self.snapshot()
        self.assertNotEqual(self.run_sync().returncode,0);self.assertEqual(self.snapshot(),before)
    def test_refused_chain_never_defaults_to_a_native_pair_that_is_absent(self):
        # The menu would start native-vmlinuz, which only a normal sync writes.
        self.refusing_controller();self.graduate();before=self.snapshot()
        self.assertNotEqual(self.run_sync().returncode,0);self.assertEqual(self.snapshot(),before)
        for name in ('native-vmlinuz','native-initramfs.img'):(self.esp/'EFI/wootc'/name).write_bytes(b'native')
        self.assertNotEqual(self.run_sync().returncode,0)
        self.assertIn('set default=wootc-native\n',(self.esp/'EFI/fedora/grub.cfg').read_text())
    def test_refusal_reason_reaches_the_kernel_log_at_a_level_quiet_hides(self):
        self.env['REFUSE']='1';result=self.run_sync();self.assertNotEqual(result.returncode,0)
        self.assertIn('fixture reason',result.stderr)
        line=self.kmsg()[0]
        self.assertTrue(line.startswith('<28>wootc-esp-sync: '),line);self.assertIn('fixture reason',line)
        for line in self.kmsg():self.assertLessEqual(len(line),330)
    def test_a_kernel_log_that_cannot_be_written_changes_nothing(self):
        self.env['WOOTC_KMSG']=str(self.root/'absent/kmsg');self.refusing_controller()
        self.assertNotEqual(self.run_sync().returncode,0)
        self.assertIn('boot.0',(self.esp/'EFI/fedora/grub.cfg').read_text())
    def test_a_sync_that_works_leaves_the_kernel_log_alone(self):
        self.assertEqual(self.run_sync().returncode,0);self.assertFalse((self.root/'kmsg').exists())

if __name__=='__main__':unittest.main()
