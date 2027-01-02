#!/usr/bin/env python3
"""Generate every brand's Group Policy templates and check them against the engine."""
import importlib.util
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location('admx', ROOT / 'packaging/admx.py')
admx = importlib.util.module_from_spec(spec)
spec.loader.exec_module(admx)

NS = {'p': admx.NS}
# The registry value names app/managed_policy.go reads.
ENGINE_SOURCE = (ROOT / 'app/managed_policy.go').read_text(encoding='utf-8')
ENGINE_NAMES = set(re.findall(r'^\s*policy[A-Za-z]+\s*=\s*"([A-Za-z]+)"', ENGINE_SOURCE, re.M))
ROOT_VALUES = {'DisableMigrate', 'DisableWriteMedia', 'DefaultImage', 'DiskSizeGB', 'BootstrapPublicKey'}
MANAGED_VALUES = {'Enabled', 'Image', 'Username', 'Hostname', 'PasswordFile', 'RebootPolicy'}


def brands():
    return sorted(p.parent.name for p in (ROOT / 'app/branding').glob('*/brand.json'))


class GroupPolicyTemplates(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.out = Path(self.tmp.name)

    def generate(self, brand):
        admx_path, adml_path = admx.generate(ROOT, brand, self.out / brand)
        return ET.parse(admx_path).getroot(), ET.parse(adml_path).getroot(), admx_path, adml_path

    def test_engine_value_names_are_the_template_set(self):
        self.assertEqual(ENGINE_NAMES, ROOT_VALUES | MANAGED_VALUES | {'AllowedImages', 'ManagedInstall'})

    def test_every_brand_template_is_well_formed_and_names_every_policy_value(self):
        for brand in brands():
            with self.subTest(brand=brand):
                config = json.loads((ROOT / 'app/branding' / brand / 'brand.json').read_text(encoding='utf-8'))
                key = 'SOFTWARE\\Policies\\' + config['policyKey']
                name = config['policyKey'].replace('\\', '')
                tree, strings, admx_path, adml_path = self.generate(brand)
                self.assertEqual(admx_path.name, name + '.admx')
                self.assertEqual(adml_path.relative_to(self.out / brand).as_posix(), f'en-US/{name}.adml')

                policies = tree.findall('p:policies/p:policy', NS)
                self.assertEqual({p.get('name') for p in policies},
                                 {'DisableMigrate', 'DisableWriteMedia', 'AllowedImages', 'DefaultImage', 'DiskSizeGB', 'BootstrapPublicKey', 'ManagedInstall'})
                for item in policies:
                    self.assertEqual(item.get('class'), 'Machine')
                    self.assertIn(item.get('key'), (key, key + '\\ManagedInstall'))

                value_names = {p.get('valueName') for p in policies if p.get('key') == key and p.get('valueName')}
                value_names |= {e.get('valueName') for p in policies if p.get('key') == key
                                for e in p.iter() if e.get('valueName') and e is not p}
                self.assertEqual(value_names, ROOT_VALUES)

                managed = next(p for p in policies if p.get('name') == 'ManagedInstall')
                self.assertEqual(managed.get('key'), key + '\\ManagedInstall')
                managed_names = {managed.get('valueName')} | {e.get('valueName') for e in managed.iter() if e.get('valueName') and e is not managed}
                self.assertEqual(managed_names, MANAGED_VALUES)
                reboot = [s.text for s in managed.iterfind('.//p:enum/p:item/p:value/p:string', NS)]
                self.assertEqual(reboot, ['defer', 'now'])

                allowed = tree.find('.//p:list', NS)
                self.assertEqual(allowed.get('key'), key + '\\AllowedImages')
                size = tree.find('.//p:decimal[@id="DiskSizeGB"]', NS)
                self.assertEqual((size.get('minValue'), size.get('maxValue')), ('20', '2048'))

                # Every $(string.X) and $(presentation.X) resolves in the ADML.
                text = admx_path.read_text(encoding='utf-8')
                string_ids = {s.get('id') for s in strings.iterfind('.//p:stringTable/p:string', NS)}
                presentation_ids = {s.get('id') for s in strings.iterfind('.//p:presentationTable/p:presentation', NS)}
                self.assertLessEqual(set(re.findall(r'\$\(string\.([A-Za-z_]+)\)', text)), string_ids)
                self.assertLessEqual(set(re.findall(r'\$\(presentation\.([A-Za-z_]+)\)', text)), presentation_ids)
                category = strings.find('.//p:string[@id="Category"]', NS).text
                self.assertEqual(category, config['productName'])
                # No template may invite a secret into the registry.
                self.assertNotIn('valueName="Password"', text)

    def test_cli_writes_both_files_and_refuses_a_bad_policy_key(self):
        result = subprocess.run([sys.executable, str(ROOT / 'packaging/admx.py'), '--brand', 'tunaos', '--out', str(self.out)],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.out / 'TunaOSMediaWriter.admx').is_file())
        self.assertTrue((self.out / 'en-US/TunaOSMediaWriter.adml').is_file())

        fake = self.out / 'root'
        shutil.copytree(ROOT / 'app/branding/wootc', fake / 'app/branding/bad')
        config = json.loads((fake / 'app/branding/bad/brand.json').read_text(encoding='utf-8'))
        config['policyKey'] = '..\\Evil Key'
        (fake / 'app/branding/bad/brand.json').write_text(json.dumps(config), encoding='utf-8')
        result = subprocess.run([sys.executable, str(ROOT / 'packaging/admx.py'), '--root', str(fake), '--brand', 'bad',
                                 '--out', str(self.out / 'bad')], capture_output=True, text=True)
        self.assertEqual(result.returncode, 1)
        self.assertIn('policyKey', result.stderr)


if __name__ == '__main__':
    unittest.main()
