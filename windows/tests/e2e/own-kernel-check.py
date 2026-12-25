#!/usr/bin/env python3
"""Hold the own-kernel boot (#717, lib/own-kernel.sh) to its claims.

usage: own-kernel-check.py split <observation> <directory> <label>
       own-kernel-check.py entry <grub.cfg>...
       own-kernel-check.py select <in.cfg> <out.cfg> own|0
       own-kernel-check.py default <grub.cfg>...
       own-kernel-check.py boot <facts>

"split": writes each wootc menu of an ESP observation (lines "CFG <path>
<base64>") to <directory>, and prints "<path on the ESP><TAB><file>". A menu
of another system is left out.
"entry": each menu has exactly one own-kernel entry, with its fixed id, and
starts entry 0.
"select": copies a menu with another default: the own-kernel entry, by its
fixed id, or 0. Not by title: Fedora's GRUB matches the ids up to the first
space of the value first, and a title is an entry's id, so
"Bluefin (own kernel, experimental)" starts the entry "Bluefin". "own" also
appends the harmless argument wootc.e2e_menu=own to the linux line of the first
menu entry (the normal default), and adds two lines at the end, which make GRUB
print the config file it read and the default it saw; 0 removes all of this
again. Every other byte stays.
"default": each menu starts entry 0.
"boot": what the booted Linux printed about itself (key=value lines) shows
the image's own kernel, its module tree and a module that loaded. For another
kernel, the first problem says by that argument whether GRUB read the edited
menu.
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
# At the end of the menu, where no later line changes the default.
PROBE = (b'echo "wootc-e2e-grub: config=${config_file}"\n'
         b'echo "wootc-e2e-grub: default=${default}"\n')
# Column 0 only: the graduate hook of the menu has an indented one of its own.
DEFAULT = re.compile(rb'^set default=(.*)$', re.M)
MARKER = b'wootc.e2e_menu=own'
# The linux line of the first menu entry; group 2 is the marker, if it is there.
FIRST_LINUX = re.compile(
    rb'\A((?:(?!menuentry ).*\n)*menuentry .*\n(?:(?!\}).*\n)*?[ \t]*linux [^\n]*?)( '
    + re.escape(MARKER) + rb')?(?=\n)')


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
    return own_entry_problems(name, data) + default_problems(name, data)


def select(source, target, choice):
    data = Path(source).read_bytes().replace(PROBE, b'')
    value = b'0'
    if choice == 'own':
        problems = own_entry_problems(source, data)
        if problems:
            return problems
        value = ENTRY_ID
    data, count = DEFAULT.subn(lambda _: b'set default=' + value, data)
    if count != 1:
        return [f'{source}: {count} default lines, not 1']
    suffix = b' ' + MARKER if choice == 'own' else b''
    data, count = FIRST_LINUX.subn(lambda match: match[1] + suffix, data)
    if count != 1:
        return [f'{source}: the first menu entry has no linux line']
    if choice == 'own':
        data += PROBE
    Path(target).write_bytes(data)
    return []


def boot(facts):
    """Return (problems, whether a module was there to load)."""
    values = {}
    for line in Path(facts).read_text(encoding='utf-8', errors='replace').splitlines():
        key, separator, value = line.partition('=')
        if separator:
            values.setdefault(key, value.strip())
    problems = []
    image = re.search(r'(?:^| )BOOT_IMAGE=(\S+)', values.get('cmdline', ''))
    kernel = image[1].rsplit('/', 1)[-1] if image else ''
    if not re.match(r'bootc_composefs-.+-vmlinuz', kernel):
        edited = MARKER.decode() in values.get('cmdline', '').split()
        case = ('GRUB read the edited menu but started the normal entry' if edited
                else 'GRUB did not read the edited menu')
        problems.append(f"{case}: the kernel file is '{kernel}', not the image's own (bootc_composefs-*-vmlinuz)")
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
    elif operation in ('entry', 'default') and args:
        check = entry_problems if operation == 'entry' else default_problems
        problems = [p for name in args for p in check(name, Path(name).read_bytes())]
    elif operation == 'select' and len(args) == 3 and args[2] in ('own', '0'):
        problems = select(*args)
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
