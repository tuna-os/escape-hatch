#!/usr/bin/env python3
"""Make the OpenCore config.plist of the Intel VM E2E from dockur's own.

dockur/macos takes /custom.plist in place of its assets/config.plist. The E2E
changes two values and nothing else:

* NVRAM boot-args gets ``serial=3``, so the macOS kernel log goes to the serial
  port that the harness records (decision D18 on #141). OpenCore deletes and
  writes boot-args at each start, so the value holds without SIP changes.
* PlatformInfo Generic SpoofVendor is false, so the SMBIOS vendor is
  "Apple Inc." and not "Acidanthera". A real Mac reports Apple, and the x86_64
  bootstrap checks this vendor before it installs.

With ``--recovery-only`` it also sets Misc Security ScanPolicy to scan only
HFS+ volumes, for the repair pass of a prime (prime/repair-launch.sh). The
macOS 13 Recovery image is HFS+ ("disk image (Apple_HFS : 4)" in its DMG
table) and the installed macOS is APFS, so OpenCore can start only Recovery.

Usage: make-custom-plist.py [--recovery-only] DOCKUR_CONFIG_PLIST OUT_PLIST
"""

import plistlib
import sys

APPLE_NVRAM = "7C436110-AB2A-4BBB-A880-FE41995C9F82"
# OpenCore ScanPolicy bits: OC_SCAN_FILE_SYSTEM_LOCK | OC_SCAN_ALLOW_FS_HFS.
# No OC_SCAN_DEVICE_LOCK, so every device type is scanned; APFS is not.
SCAN_HFS_ONLY = 0x00000001 | 0x00000200


def main(src: str, dst: str, recovery_only: bool = False) -> int:
    with open(src, "rb") as handle:
        config = plistlib.load(handle)

    nvram = config["NVRAM"]["Add"][APPLE_NVRAM]
    args = nvram["boot-args"].split()
    if "serial=3" not in args:
        args.append("serial=3")
    nvram["boot-args"] = " ".join(args)
    if "boot-args" not in config["NVRAM"]["Delete"].get(APPLE_NVRAM, []):
        print("OpenCore does not rewrite boot-args at each start", file=sys.stderr)
        return 1

    generic = config["PlatformInfo"]["Generic"]
    if "SpoofVendor" not in generic:
        print("no PlatformInfo Generic SpoofVendor in the dockur config", file=sys.stderr)
        return 1
    generic["SpoofVendor"] = False

    if recovery_only:
        security = config["Misc"]["Security"]
        if "ScanPolicy" not in security:
            print("no Misc Security ScanPolicy in the dockur config", file=sys.stderr)
            return 1
        security["ScanPolicy"] = SCAN_HFS_ONLY

    with open(dst, "wb") as handle:
        plistlib.dump(config, handle)
    return 0


if __name__ == "__main__":
    args = sys.argv[1:]
    recovery = bool(args) and args[0] == "--recovery-only"
    if recovery:
        args = args[1:]
    if len(args) != 2:
        print(__doc__, file=sys.stderr)
        raise SystemExit(2)
    raise SystemExit(main(args[0], args[1], recovery))
