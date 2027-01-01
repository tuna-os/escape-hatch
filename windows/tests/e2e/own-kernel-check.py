#!/usr/bin/env python3
"""Hold the own-kernel boot (#717, lib/own-kernel.sh) to its claims.

usage: own-kernel-check.py split <observation> <directory> <label>
       own-kernel-check.py entry <grub.cfg>...
       own-kernel-check.py probe <in> <out>
       own-kernel-check.py cleared <facts> <sync journal> <observation>
       own-kernel-check.py default <grub.cfg>...
       own-kernel-check.py boot <facts>
       own-kernel-check.py spare <grub.cfg>...
       own-kernel-check.py select <in> <out>
       own-kernel-check.py drop <in> <out>

"split": writes each wootc menu of an ESP observation (lines "CFG <path>
<base64>") to <directory>, and prints "<path on the ESP><TAB><file>". A menu
of another system is left out.
"entry": each menu has exactly one own-kernel entry, with its fixed id, and
makes it the default, by that id. Not by title: Fedora's GRUB matches the ids up
to the first space of the value first, and a title is an entry's id, so
"Bluefin (own kernel, experimental)" starts the entry "Bluefin". The first
default line stays entry 0 (the fallback).
"probe": copies a menu and adds two lines at the end, which make GRUB print the
config file it read and the default it saw. Every other byte stays.
"cleared": the sync said that it cleared the try of the booted kernel, and the
grubenv of the observation (line "ENV <base64>") has no try on record.
"default": the first default line of each menu is entry 0.
"boot": what the booted Linux printed about itself (key=value lines) shows
the image's own kernel, its module tree and a module that loaded. For another
kernel, the first problem says by that argument whether GRUB read the edited
menu.
"spare", "select", "drop": the native system after "Replace Windows". "spare":
each menu has the one own-kernel entry, and the default is the native entry,
not it. "select": makes it the default for the next boot, and adds the probe
lines. "drop": the menu without the entry and the
probe lines, the native entry the default.
Exit 0 passes; exit 3 prints each violated claim; exit 4 ("boot") means that
only the module claim could not be tested; exit 2 is a usage error.
"""
import base64
import binascii
from pathlib import Path
import re
import sys

# The title finds the entry; the group is what stands between it and "{".
ENTRY = re.compile(rb"^menuentry '[^'\n]* \(own kernel, experimental\)'([^\n]*) \{$", re.M)
# The id that wootc-cfs-boot gives it, and that `default` names.
ENTRY_ID = b'wootc-own-kernel'
# The indented line of the hook that makes the own kernel the default.
OWN_DEFAULT = re.compile(rb'^[ \t]+set default=' + ENTRY_ID + rb'$', re.M)
# At the end of the menu, where no later line changes the default.
PROBE = (b'echo "wootc-e2e-grub: config=${config_file}"\n'
         b'echo "wootc-e2e-grub: default=${default}"\n')
# Column 0 only: the hooks of the menu have indented ones of their own.
DEFAULT = re.compile(rb'^set default=(.*)$', re.M)
# The entry with the empty line before it, as wootc-cfs-boot appends it.
OWN_BLOCK = re.compile(rb"\nmenuentry '[^'\n]* \(own kernel, experimental\)'[^\n]*\{\n.*?^\}\n", re.M | re.S)


def split(observation, directory, label):
    found = 0
    for line in Path(observation).read_text(encoding='utf-8', errors='replace').splitlines():
        fields = line.split()
        if len(fields) != 3 or fields[0] != 'CFG':
            continue
        try:
            data = base64.b64decode(fields[2], validate=True)
        except binascii.Error:
            return [f'{fields[1]}: unreadable copy']
        if not data.startswith(b'# wootc'):
            continue
        target = Path(directory) / f"own-kernel-{label}-{fields[1].replace('/', '-')}"
        target.write_bytes(data)
        print(f'{fields[1]}\t{target}')
        found += 1
    return [] if found else ['the ESP has no wootc grub.cfg']


def default_problems(name, data):
    values = DEFAULT.findall(data)
    if values != [b'0']:
        return [f"{name}: the default is {[v.decode('utf-8', 'replace') for v in values]}, not 0"]
    return []


def own_entry_problems(name, data):
    found = ENTRY.findall(data)
    if len(found) != 1:
        return [f'{name}: {len(found)} own-kernel entries, not 1']
    if found[0] != b' --id ' + ENTRY_ID:
        return [f"{name}: the own-kernel entry does not have the id {ENTRY_ID.decode()}"]
    return []


def entry_problems(name, data):
    problems = own_entry_problems(name, data) + default_problems(name, data)
    if not OWN_DEFAULT.search(data):
        problems.append(f'{name}: the own-kernel entry is not the default')
    return problems


def spare_problems(name, data):
    problems = own_entry_problems(name, data)
    if DEFAULT.findall(data) != [b'wootc-native'] or OWN_DEFAULT.search(data):
        problems.append(f'{name}: the native entry is not the only default')
    return problems


def select(source, target):
    data = Path(source).read_bytes().replace(PROBE, b'')
    Path(target).write_bytes(DEFAULT.sub(b'set default=' + ENTRY_ID, data) + PROBE)
    return []


def drop(source, target):
    data = OWN_BLOCK.sub(b'', Path(source).read_bytes().replace(PROBE, b''))
    Path(target).write_bytes(DEFAULT.sub(b'set default=wootc-native', data))
    return []


def probe(source, target):
    data = Path(source).read_bytes().replace(PROBE, b'')
    Path(target).write_bytes(data + PROBE)
    return []


def booted_kernel(cmdline):
    """The name of the kernel file that GRUB says it loaded."""
    image = re.search(r'(?:^| )BOOT_IMAGE=(\S+)', cmdline)
    return image[1].rsplit('/', 1)[-1] if image else ''


def facts_values(facts):
    values = {}
    for line in Path(facts).read_text(encoding='utf-8', errors='replace').splitlines():
        key, separator, value = line.partition('=')
        if separator:
            values.setdefault(key, value.strip())
    return values


def cleared(facts, journal, observation):
    kernel = booted_kernel(facts_values(facts).get('cmdline', ''))
    problems = []
    said = Path(journal).read_text(encoding='utf-8', errors='replace')
    if not kernel or not re.search(rf'own-kernel-try cleared: {re.escape(kernel)}$', said, re.M):
        problems.append(f"the sync did not clear a try of '{kernel}': GRUB recorded none, or the sync kept it")
    text = Path(observation).read_text(encoding='utf-8', errors='replace')
    env = re.search(r'^ENV (\S+)$', text, re.M)
    if not env:
        problems.append('the ESP has no EFI/wootc/grubenv')
    elif re.search(rb'^wootc_own_try=.', base64.b64decode(env[1]), re.M):
        problems.append('EFI/wootc/grubenv still has a try on record')
    return problems


def boot(facts):
    """Return (problems, whether a module was there to load)."""
    values = facts_values(facts)
    problems = []
    kernel = booted_kernel(values.get('cmdline', ''))
    if not re.match(r'bootc_composefs-.+-vmlinuz', kernel):
        problems.append(f"the kernel file is '{kernel}', not the image's own (bootc_composefs-*-vmlinuz)")
    release = values.get('release', '')
    if not release or values.get('modules_dir') != 'present':
        problems.append(f"no /usr/lib/modules/{release or '<unknown>'} in the booted root")
    module = values.get('module', '')
    if module:
        if f'/modules/{release}/' not in values.get('module_file', ''):
            problems.append(f"{module} is not a module of kernel {release}: {values.get('module_file')}")
        if values.get('modprobe_exit') != '0' or values.get('module_loaded') != 'yes':
            problems.append(f"{module} did not load (modprobe exit {values.get('modprobe_exit')})")
    return problems, bool(module)


def main(argv):
    operation, args = (argv[1], argv[2:]) if len(argv) > 1 else ('', [])
    untested = False
    if operation == 'split' and len(args) == 3:
        problems = split(*args)
    elif operation in ('entry', 'default', 'spare') and args:
        check = {'entry': entry_problems, 'default': default_problems, 'spare': spare_problems}[operation]
        problems = [p for name in args for p in check(name, Path(name).read_bytes())]
    elif operation in ('probe', 'select', 'drop') and len(args) == 2:
        problems = {'probe': probe, 'select': select, 'drop': drop}[operation](*args)
    elif operation == 'cleared' and len(args) == 3:
        problems = cleared(*args)
    elif operation == 'boot' and len(args) == 1:
        problems, tested = boot(args[0])
        untested = not tested
    else:
        print(__doc__, file=sys.stderr)
        return 2
    for problem in problems:
        print(problem, file=sys.stderr)
    if problems:
        return 3
    return 4 if untested else 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
