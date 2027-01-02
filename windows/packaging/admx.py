#!/usr/bin/env python3
"""Write the Group Policy templates (ADMX and en-US ADML) for one brand.

The templates set the machine policy the engine reads from
HKLM\\SOFTWARE\\Policies\\<policyKey> (app/managed_policy.go). The value names
here, in the engine and in docs/group-policy.md are one set.

    python3 packaging/admx.py --brand tunaos --out build/policy
    -> build/policy/TunaOSMediaWriter.admx
       build/policy/en-US/TunaOSMediaWriter.adml
"""
import argparse
import json
from pathlib import Path
import re
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
NS = 'http://schemas.microsoft.com/GroupPolicy/2006/07/PolicyDefinitions'
XSD = 'http://www.w3.org/2001/XMLSchema'
XSI = 'http://www.w3.org/2001/XMLSchema-instance'
POLICY_KEY = re.compile(r'[A-Za-z0-9]+(?:\\[A-Za-z0-9]+)*')
MIN_DISK_GB, MAX_DISK_GB, DEFAULT_DISK_GB = 20, 2048, 40


def read_brand(root, brand):
    if not re.fullmatch(r'[a-z][a-z0-9-]*', brand):
        raise ValueError('brand ID must be a lowercase slug')
    config = json.loads((root / 'app/branding' / brand / 'brand.json').read_text(encoding='utf-8'))
    key, product = config.get('policyKey', ''), config.get('productName', '')
    if not POLICY_KEY.fullmatch(key):
        raise ValueError(f'{brand}: policyKey must look like Vendor\\Product')
    if not product.strip():
        raise ValueError(f'{brand}: missing productName')
    return key, product


def template_name(policy_key):
    """File and namespace name: the policy key without its separators."""
    return policy_key.replace('\\', '')


def strings_for(product):
    """Display text and help, in plain English. Keys are ADML string IDs."""
    return {
        'Category': product,
        'Supported': f'{product}, every release that reads Group Policy',
        'DisableMigrate': 'Turn off moving this computer to Linux',
        'DisableMigrate_Help': (
            f'If you enable this policy, {product} cannot move this computer to Linux. '
            'The app shows that mode as "Turned off by your organization." '
            'The engine also refuses every install request.\n\n'
            'If you disable or do not configure this policy, users can move the computer.'),
        'DisableWriteMedia': 'Turn off writing USB installers',
        'DisableWriteMedia_Help': (
            f'If you enable this policy, {product} cannot write a USB installer. '
            'The app shows that mode as "Turned off by your organization." '
            'It also refuses links that ask it to write an installer.\n\n'
            'If you disable or do not configure this policy, users can write USB installers.'),
        'AllowedImages': 'Allow only these Linux images',
        'AllowedImages_Help': (
            'Type one entry on each line. An entry is a catalog ID, such as "bluefin", '
            'its Bootables listing, such as "ublue-os/bluefin", '
            'or an exact image reference, such as "ghcr.io/ublue-os/bluefin:stable".\n\n'
            'If you enable this policy and add entries, the app offers only the matching images. '
            'It hides the custom image field. The engine refuses every other image.\n\n'
            'If you disable this policy, or enable it with no entries, every offered image stays available.'),
        'DefaultImage': 'Preselect a Linux image',
        'DefaultImage_Help': (
            'Type a catalog ID, a Bootables listing or an exact image reference. '
            'The app selects that image first. '
            'The app ignores this value when the image is not offered or not allowed.'),
        'DiskSizeGB': 'Set the Linux disk size',
        'DiskSizeGB_Help': (
            f'Type the size of the Linux disk in GB, from {MIN_DISK_GB} to {MAX_DISK_GB}. '
            'The app hides the size control and uses this size. '
            'The engine refuses an install that asks for another size.\n\n'
            'The engine ignores a value outside the range.'),
        'BootstrapPublicKey': 'Trust bootstrap configs signed by this key',
        'BootstrapPublicKey_Help': (
            'Type an Ed25519 public key as 64 hexadecimal characters. '
            '"assess --config" checks the signature file beside a bootstrap config against this key. '
            'A file that is not verified is never trusted: the plan shows it as "confirm-each". '
            '"install --config" installs from a bootstrap config only for mode try, or switch-keep without BitLocker, with confirm-each, and asks a person to confirm. It is unproven on real hardware. '
            'Switch-replace and unattended are not supported. '
            'A signature file that does not match the file is refused.\n\n'
            'Type only the public key. Never type a private key.\n\n'
            'If you disable or do not configure this policy, or the value is not 64 hexadecimal characters, '
            'no signature is trusted.'),
        'ManagedInstall': 'Move this computer to Linux without user input',
        'ManagedInstall_Help': (
            'This policy gives the settings for the "install --managed" command. '
            'The command takes the image, user name, host name and restart choice from this policy. '
            'Command-line flags cannot change them.\n\n'
            'Image: a catalog ID, a Bootables listing or an exact image reference. It must pass "Allow only these Linux images".\n'
            'User name: the first Linux user name. Use up to 32 lowercase letters, digits, - or _. '
            'Do not use a system name such as root.\n'
            'Host name: the Linux host name. Leave it empty to use the default.\n'
            'Password file: the full path of a file that holds the first password on its first line. '
            'Only SYSTEM and Administrators may read the file, and one of them must own it. '
            'Do not type a password in this policy: every user can read policy values.\n'
            'Restart: "defer" arms the move for the next restart. "now" restarts at once.\n\n'
            'The command runs only in the signed-in user\'s session with administrator rights. '
            'It refuses the SYSTEM account.'),
        'RebootDefer': 'defer (move at the next restart)',
        'RebootNow': 'now (restart at once)',
    }


def sub(parent, tag, **attrs):
    return ET.SubElement(parent, tag, {k.rstrip('_'): str(v) for k, v in attrs.items()})


def root_element(tag):
    return ET.Element(tag, {'xmlns:xsd': XSD, 'xmlns:xsi': XSI, 'revision': '1.0',
                            'schemaVersion': '1.0', 'xmlns': NS})


def policy(policies, name, key, value_name=None, presentation=False):
    attrs = dict(name=name, class_='Machine', displayName=f'$(string.{name})',
                 explainText=f'$(string.{name}_Help)', key=key)
    if presentation:
        attrs['presentation'] = f'$(presentation.{name})'
    if value_name:
        attrs['valueName'] = value_name
    element = sub(policies, 'policy', **attrs)
    sub(element, 'parentCategory', ref='Category')
    sub(element, 'supportedOn', ref='Supported')
    return element


def on_off(element):
    sub(sub(element, 'enabledValue'), 'decimal', value=1)
    sub(sub(element, 'disabledValue'), 'decimal', value=0)


def build_admx(policy_key):
    name = template_name(policy_key)
    key = 'SOFTWARE\\Policies\\' + policy_key
    admx = root_element('policyDefinitions')
    spaces = sub(admx, 'policyNamespaces')
    sub(spaces, 'target', prefix=name.lower(), namespace=f'{name}.Policies')
    sub(admx, 'resources', minRequiredRevision='1.0')
    sub(sub(sub(admx, 'supportedOn'), 'definitions'), 'definition', name='Supported', displayName='$(string.Supported)')
    sub(sub(admx, 'categories'), 'category', name='Category', displayName='$(string.Category)')
    policies = sub(admx, 'policies')

    for flag in ('DisableMigrate', 'DisableWriteMedia'):
        on_off(policy(policies, flag, key, flag))

    allowed = policy(policies, 'AllowedImages', key, presentation=True)
    sub(sub(allowed, 'elements'), 'list', id='AllowedImagesList', key=key + '\\AllowedImages', valuePrefix='')

    default = policy(policies, 'DefaultImage', key, presentation=True)
    sub(sub(default, 'elements'), 'text', id='DefaultImage', valueName='DefaultImage', required='true', maxLength=512)

    size = policy(policies, 'DiskSizeGB', key, presentation=True)
    sub(sub(size, 'elements'), 'decimal', id='DiskSizeGB', valueName='DiskSizeGB', required='true',
        minValue=MIN_DISK_GB, maxValue=MAX_DISK_GB)

    bootstrap = policy(policies, 'BootstrapPublicKey', key, presentation=True)
    sub(sub(bootstrap, 'elements'), 'text', id='BootstrapPublicKey', valueName='BootstrapPublicKey', required='true', maxLength=64)

    managed_key = key + '\\ManagedInstall'
    managed = policy(policies, 'ManagedInstall', managed_key, 'Enabled', presentation=True)
    on_off(managed)
    elements = sub(managed, 'elements')
    sub(elements, 'text', id='Image', valueName='Image', required='true', maxLength=512)
    sub(elements, 'text', id='Username', valueName='Username', required='true', maxLength=32)
    sub(elements, 'text', id='Hostname', valueName='Hostname', maxLength=63)
    sub(elements, 'text', id='PasswordFile', valueName='PasswordFile', maxLength=260)
    reboot = sub(elements, 'enum', id='RebootPolicy', valueName='RebootPolicy', required='true')
    for label, value in (('RebootDefer', 'defer'), ('RebootNow', 'now')):
        item = sub(reboot, 'item', displayName=f'$(string.{label})')
        sub(sub(item, 'value'), 'string').text = value
    return admx


def build_adml(product):
    adml = root_element('policyDefinitionResources')
    sub(adml, 'displayName').text = f'{product} Group Policy'
    sub(adml, 'description').text = f'Machine policy for {product}.'
    resources = sub(adml, 'resources')
    table = sub(resources, 'stringTable')
    for string_id, text in strings_for(product).items():
        sub(table, 'string', id=string_id).text = text
    presentations = sub(resources, 'presentationTable')
    sub(sub(presentations, 'presentation', id='AllowedImages'), 'listBox', refId='AllowedImagesList').text = 'Allowed images'
    box = sub(sub(presentations, 'presentation', id='DefaultImage'), 'textBox', refId='DefaultImage')
    sub(box, 'label').text = 'Image ID or reference'
    sub(sub(presentations, 'presentation', id='DiskSizeGB'), 'decimalTextBox', refId='DiskSizeGB',
        defaultValue=DEFAULT_DISK_GB, spinStep=10).text = 'Linux disk size (GB)'
    box = sub(sub(presentations, 'presentation', id='BootstrapPublicKey'), 'textBox', refId='BootstrapPublicKey')
    sub(box, 'label').text = 'Public key (64 hexadecimal characters)'
    managed = sub(presentations, 'presentation', id='ManagedInstall')
    for ref, label in (('Image', 'Image ID or reference'), ('Username', 'User name'),
                       ('Hostname', 'Host name (optional)'), ('PasswordFile', 'Password file (full path)')):
        sub(sub(managed, 'textBox', refId=ref), 'label').text = label
    sub(managed, 'dropdownList', refId='RebootPolicy', noSort='true', defaultItem=0).text = 'Restart'
    return adml


def write_xml(element, path):
    path.parent.mkdir(parents=True, exist_ok=True)
    ET.indent(element, space='  ')
    tree = ET.ElementTree(element)
    tree.write(path, encoding='utf-8', xml_declaration=True)
    with path.open('a', encoding='utf-8') as handle:
        handle.write('\n')


def generate(root, brand, out):
    """Write both templates; return their paths."""
    policy_key, product = read_brand(root, brand)
    name = template_name(policy_key)
    admx, adml = out / f'{name}.admx', out / 'en-US' / f'{name}.adml'
    write_xml(build_admx(policy_key), admx)
    write_xml(build_adml(product), adml)
    return admx, adml


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--root', type=Path, default=ROOT, help='checkout root (the windows/ directory)')
    parser.add_argument('--brand', required=True, help='brand ID under app/branding')
    parser.add_argument('--out', type=Path, required=True, help='output directory')
    args = parser.parse_args()
    try:
        for path in generate(args.root, args.brand, args.out):
            print(path)
    except (ValueError, OSError, KeyError) as error:
        parser.exit(1, f'admx: {error}\n')


if __name__ == '__main__':
    main()
