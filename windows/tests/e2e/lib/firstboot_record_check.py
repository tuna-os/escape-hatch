"""Compare the persisted Phase-2 first-boot record with this running boot.

run-e2e.sh runs this file in the guest through QGA (`python3 -c`). The
product collector is re-run now, and every identity field must agree with
what the first boot recorded. writtenAt is the measurement time; failedUnits
is reported, not identity, but no wootc unit may have failed at either
reading.

One field may change legitimately between the two readings: converting a
bridged folder to native storage (wootc-convert-dir, stage 4) retires its
bind mount and leaves ~/.config/wootc/converted-<folder>. The migration
suite converts ~/Music before this check (probe 44889931801), so the bridge
is compared with the converted folders taken out of the first-boot record,
never ignored.

The record names the first boot of the installation, and it is written once.
An image may restart itself during that boot (#265: Bazzite's hardware setup
adds kernel arguments and reboots; wootc-boot-hold brings it back to Linux).
The running boot is then the second one, so bootId is compared with the
oldest boot in this installed system's journal. Without a restart that is the
running boot.

That restart can also stop the first boot before it is measured: the collector
waits for the sysroot lock, which `rpm-ostree kargs` holds. The unit then
measures the next boot (docs/firstboot-evidence.md). The journal of the unit
says which boot reported first, and only that boot is accepted instead.
"""
import importlib.util
import json
import pathlib
import pwd
import subprocess
import sys

HOST = pathlib.Path("/run/initramfs/wootc-host")
HELPER = pathlib.Path("/var/usrlocal/lib/wootc/wootc_firstboot_evidence.py")
UNIT = "wootc-firstboot-evidence.service"
# What wootc-firstboot-evidence logs when it has published a record, and when
# it publishes the record of an earlier boot instead of measuring this one.
REPORTED = "Phase-2 first-boot health reported"
RESUMED = "first-boot evidence already recorded; completing its publication"


def converted_marker(binding):
    home = pathlib.Path(pwd.getpwnam(binding["user"]).pw_dir)
    folder = pathlib.PurePosixPath(binding["target"]).name
    return (home / ".config/wootc" / ("converted-" + folder)).is_file()


def bridge_after_conversions(bridge, converted=converted_marker):
    """The first-boot bridge minus bindings converted since that boot."""
    kept = [binding for binding in bridge.get("bindings", []) if not converted(binding)]
    expected = dict(bridge)
    expected["bindings"] = kept
    expected["boundFolders"] = len(kept)
    expected["matchedUsers"] = len({binding["user"] for binding in kept})
    return expected


def dashed(boot_id):
    """journalctl prints boot IDs without dashes; the record has them."""
    raw = boot_id.replace("-", "").lower()
    if len(raw) != 32 or any(c not in "0123456789abcdef" for c in raw):
        raise ValueError("not a boot ID: %r" % boot_id)
    return "-".join((raw[:8], raw[8:12], raw[12:16], raw[16:20], raw[20:]))


def first_boot_id(listing):
    """The oldest boot in `journalctl --list-boots -o json` output."""
    boots = json.loads(listing)
    if not isinstance(boots, list) or not boots:
        raise ValueError("journal lists no boots")
    oldest = min(boots, key=lambda boot: int(boot.get("index", 0)))
    return dashed(str(oldest["boot_id"]))


def read_first_boot_id():
    listing = subprocess.run(["journalctl", "--list-boots", "-o", "json", "--no-pager"],
                             capture_output=True, text=True, check=True, timeout=60).stdout
    return first_boot_id(listing)


def recorded_boot_id(first_boot, journal):
    """The boot the record must name, from the unit's `journalctl -o json`.

    That is the first boot, unless a later boot was the first to report and it
    did not take over a record that was already there.
    """
    resumed = set()
    for line in journal.splitlines():
        entry = json.loads(line)
        message = entry.get("MESSAGE")
        if not isinstance(message, str):
            continue
        if RESUMED in message:
            resumed.add(entry["_BOOT_ID"])
        elif REPORTED in message:
            return first_boot if entry["_BOOT_ID"] in resumed else dashed(entry["_BOOT_ID"])
    return first_boot


def read_recorded_boot_id():
    journal = subprocess.run(["journalctl", "-u", UNIT, "-o", "json", "--output-fields=MESSAGE", "--no-pager"],
                             capture_output=True, text=True, check=True, timeout=60).stdout
    return recorded_boot_id(read_first_boot_id(), journal)


def shown(value):
    """One value for the failure line, short enough for a CI annotation."""
    text = json.dumps(value, sort_keys=True)
    return text if len(text) <= 160 else text[:160] + "..."


def compare(persisted, current, converted=converted_marker, first_boot=None):
    problems, differing = [], []
    for key in current:
        if key in ("writtenAt", "failedUnits"):
            continue
        wanted, found = persisted.get(key), current[key]
        if key == "bootId" and first_boot:
            if wanted != first_boot:
                problems.append("persisted firstboot record does not name this installation's first measured boot: "
                                "recorded %s, expected %s" % (shown(wanted), shown(first_boot)))
            continue
        if key == "bridge" and isinstance(wanted, dict):
            wanted = bridge_after_conversions(wanted, converted)
        if wanted != found:
            differing.append("%s (recorded %s, now %s)" % (key, shown(wanted), shown(found)))
    if differing:
        problems.append("persisted firstboot record differs from current boot: " + ", ".join(differing))
    for record, where in ((persisted, "recorded boot"), (current, "running boot")):
        failed = [unit for unit in record.get("failedUnits", []) if unit.startswith("wootc-")]
        if failed:
            problems.append("wootc units failed: %s (in the %s)" % (", ".join(failed), where))
    if problems:
        raise ValueError("; ".join(problems))


def main():
    sys.path.insert(0, str(HELPER.parent))
    spec = importlib.util.spec_from_file_location("firstboot_observer", HELPER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    current = module.collect(HOST)
    path = HOST / "wootc/install/installed-linux-boot.json"
    with path.open(encoding="utf-8-sig") as stream:
        raw = stream.read(65537)
    if len(raw) > 65536:
        raise ValueError("oversized firstboot record")
    persisted = json.loads(raw)
    first_boot = read_recorded_boot_id()
    compare(persisted, current, first_boot=first_boot)
    state = json.loads((HOST / "wootc/state.json").read_text(encoding="utf-8-sig"))
    if state.get("state") != "healthy":
        raise ValueError("firstboot state is not healthy")
    if not (HOST / "wootc/install/installed-linux-boot.complete").is_file():
        raise ValueError("firstboot publication did not complete")
    print(json.dumps({"persisted": persisted, "current": current, "firstBootId": first_boot}, indent=2))


if __name__ == "__main__":
    main()
