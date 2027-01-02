#!/usr/bin/env python3
"""A fake host for "Move this computer to a new system": one script installed
under the names flatpak-spawn, pkexec, bootc, systemctl and (at
<app-path>/libexec/) bootc-rebase, dispatching on the name it runs as.

The app runs the real command lines (flatpak-spawn --host pkexec
<app-path>/libexec/bootc-rebase …); only the programs are fake.

    FAKE_HOST_BOOTC    bootc (default: needs root, prints a booted image),
                       package (bootc installed, nothing booted),
                       missing (no bootc on the host)
    FAKE_HOST_BOOTED   the booted image (default ghcr.io/ublue-os/bluefin:stable)
    FAKE_HOST_STAGED   the image of a staged deployment (default none)
    FAKE_HOST_PREVIOUS the image of the rollback deployment (default none)
    FAKE_HOST_ROLLBACK exit status of `bootc rollback` (default 0)
    FAKE_HOST_PKEXEC   ok (default) | dismiss
    FAKE_HOST_SOURCE   what bootc-rebase detects without a booted deployment:
                       unknown (default) | package (a Fedora/Ubuntu/Arch host)
    FAKE_HOST_READY    the package host readiness: ready (default) | refused
    FAKE_HOST_SCAN     yes (default) | no | fail
    FAKE_HOST_PREFLIGHT  what `bootc-rebase preflight --json` answers: ready
                       (default) | warning | refused | failed (exits 1) |
                       garbage (prints no report)
    FAKE_HOST_CHANGES  what the move changes: any of base,desktop,hardware
    FAKE_HOST_REBASE   ok (default) | fail | unsigned
    FAKE_HOST_REBOOT   exit status of systemctl reboot (default 0)
    FAKE_HOST_WAY_BACK what `bootc-rebase status` reports: none (default),
                       named (a package host switched: Ubuntu 24.04 LTS),
                       unnamed (a rollback entry, no source name),
                       composefs (changed from ostree to composefs),
                       composefs-staged (the same, before the restart)
    FAKE_HOST_STATUS   how `bootc-rebase status` behaves: ok (default) | fail
                       (exits 1) | boot-txn (an unfinished boot transaction on
                       stderr) | boot-txn-settled (a complete one)
    FAKE_HOST_UNDO     ok (default) | fail | entry-missing | files-missing
                       (the two refusals of `undo` before it changes anything)
    FAKE_HOST_REBASE_ROLLBACK  ok (default) | fail | entry-missing |
                       boot-unreadable | firmware-lost | removed | no-uefi |
                       already-old (the refusals of `bootc-rebase rollback`
                       before it changes the boot order; fail is the
                       efibootmgr error)
    FAKE_HOST_COMMIT   ok (default) | fail
    FAKE_HOST_PLAN     what `bootc-rebase commit --plan-json` answers: ok
                       (default) | unnamed (no old system name) | refused
                       (exits 1) | old (a tool without the flag) | garbage |
                       partial (a field is missing) | mistyped | failed
                       (a full plan, but exit 1) | error (exits 1 with only
                       the reason on stderr)
    FAKE_HOST_DROP_STATE  what `rebase --drop-state` finds on a package host: ok
                       (default, /state and /composefs) | refused | empty
    FAKE_HOST_LEFTOVER a path: while that file exists, a package move fails
                       as a retry does over a partial install; --drop-state
                       removes it
    FAKE_HOST_DELAY    seconds between output lines (default 0)
    FAKE_HOST_LOG      every invocation's argv is appended here as JSON
"""

import json
import os
import sys
import time

NAMES = ("flatpak-spawn", "pkexec", "bootc", "systemctl")
REBASE = "bootc-rebase"
HARDWARE = "PCI 0000:01:00.0 (display, driver nvidia)"
DEFAULT_BOOTED = "ghcr.io/ublue-os/bluefin:stable"


def install(root: str) -> str:
    """Create the fake host under root: bin/ (put it first on PATH) and an
    app/ tree. Returns the path of a .flatpak-info naming app/ as app-path."""
    script = os.path.abspath(__file__)
    bin_dir = os.path.join(root, "bin")
    libexec = os.path.join(root, "app", "libexec")
    os.makedirs(bin_dir, exist_ok=True)
    os.makedirs(libexec, exist_ok=True)
    for name in NAMES:
        os.symlink(script, os.path.join(bin_dir, name))
    os.symlink(script, os.path.join(libexec, REBASE))
    info = os.path.join(root, "flatpak-info")
    with open(info, "w", encoding="utf-8") as fh:
        fh.write(f"[Application]\nname=org.tunaos.MediaWriter\n\n[Instance]\napp-path={root}/app\n")
    return info


def _say(stream, line: str) -> None:
    print(line, file=stream, flush=True)
    delay = float(os.environ.get("FAKE_HOST_DELAY", "0"))
    if delay:
        time.sleep(delay)


def _root() -> bool:
    return os.environ.get("FAKE_HOST_ROOT") == "1"


def flatpak_spawn(args):
    if args[:1] != ["--host"]:
        _say(sys.stderr, "fake flatpak-spawn: only --host is supported")
        return 1
    os.execvp(args[1], args[1:])


def pkexec(args):
    if os.environ.get("FAKE_HOST_PKEXEC") == "dismiss":
        _say(sys.stderr, "Error executing command as another user: Request dismissed")
        return 126
    os.environ["FAKE_HOST_ROOT"] = "1"
    try:
        os.execvp(args[0], args)
    except FileNotFoundError:
        _say(sys.stderr, f"Cannot run program {args[0]}: No such file or directory")
        return 127


def bootc(args):
    mode = os.environ.get("FAKE_HOST_BOOTC", "bootc")
    if mode == "missing":
        raise FileNotFoundError  # as if there were no bootc
    if args == ["rollback"]:
        if not _root():
            _say(sys.stderr, "ERROR Rollback: This command must be executed as the root user")
            return 1
        return int(os.environ.get("FAKE_HOST_ROLLBACK", "0"))
    if args != ["status", "--json"]:
        return 2
    if mode == "package":
        print(json.dumps({"apiVersion": "org.containers.bootc/v1", "kind": "BootcHost",
                          "status": {"booted": None, "staged": None, "rollback": None}}))
        return 0
    if not _root():
        _say(sys.stderr, "ERROR Status: Initializing storage: This command must be executed as the root user")
        return 1
    image = os.environ.get("FAKE_HOST_BOOTED", DEFAULT_BOOTED)
    def entry(ref):
        return {"image": {"image": {"image": ref, "transport": "registry"}, "imageDigest": "sha256:" + "0" * 64}}

    booted = entry(image)
    if os.environ.get("FAKE_HOST_WAY_BACK") == "composefs":  # the new system runs
        booted["composefs"] = {"verity": "0"}

    staged = os.environ.get("FAKE_HOST_STAGED")
    previous = os.environ.get("FAKE_HOST_PREVIOUS")
    print(json.dumps({
        "apiVersion": "org.containers.bootc/v1", "kind": "BootcHost",
        "status": {"booted": booted, "staged": entry(staged) if staged else None,
                   "rollback": entry(previous) if previous else None, "rollbackQueued": False},
    }))
    return 0


def bootc_rebase(args):
    _say(sys.stderr, "Warning: could not open log file /var/log/bootc-rebase.log: Permission denied (os error 13)"
         if not _root() else "[boot-txn] none")
    if args == ["status"]:
        return _status()
    if args == ["undo", "--reboot"]:
        if not _root():
            _say(sys.stderr, "Error: This command must be run as root (e.g., using sudo).")
            return 1
        undo = os.environ.get("FAKE_HOST_UNDO")
        if undo == "fail":
            _say(sys.stderr, "Error: efibootmgr failed")
            return 1
        if undo == "entry-missing":
            _say(sys.stderr, "Error: package rollback entry is missing below /boot; re-run the migration or restore the saved entry")
            return 1
        if undo == "files-missing":
            _say(sys.stderr, "Error: the previous system cannot start: /boot/bootc-migrate-rollback/vmlinuz is missing")
            return 1
        _say(sys.stdout, "Package-host rollback entry is now the default; the bootc deployment was not removed.")
        return 0
    if args == ["commit", "--apply", "--yes"]:
        if not _root():
            _say(sys.stderr, "Error: This command must be run as root (e.g., using sudo).")
            return 1
        if os.environ.get("FAKE_HOST_COMMIT") == "fail":
            _say(sys.stderr, "Error: commit refused: /sysroot is not mounted")
            return 1
        _say(sys.stdout, "Commit complete: 4 old-system path(s) deleted, 3.1 GiB reclaimed.")
        return 0
    if args == ["commit", "--plan-json"]:
        return _commit_plan()
    if args == ["rollback", "--reboot"]:
        if not _root():
            _say(sys.stderr, "Error: This command must be run as root (e.g., using sudo).")
            return 1
        refusal = {
            "fail": "efibootmgr failed",
            "entry-missing": "No OSTree boot entry (loader/entries/ostree-*.conf) found in /boot, "
                             "/sysroot/boot or the old system's own /boot partition.",
            "boot-unreadable": "cannot read the old system's /boot partition UUID=boot: wrong fs type",
            "firmware-lost": "the firmware did not keep the new Fedora boot entry; the boot order is unchanged",
            "no-uefi": "rollback requires UEFI firmware.",
            "already-old": "already booted on OSTree — nothing to rollback.",
            "removed": "/sysroot/ostree not found — commit has already removed the OSTree deployment. "
                       "Rollback is not possible after commit.",
        }.get(os.environ.get("FAKE_HOST_REBASE_ROLLBACK", ""))
        if refusal is None and os.environ.get("FAKE_HOST_UNDO") == "fail":
            refusal = "efibootmgr failed"
        if refusal:
            _say(sys.stderr, f"Error: {refusal}")
            return 1
        _say(sys.stdout, "Successfully set UEFI BootOrder to: 0001,0000")
        return 0
    if args == ["preflight", "--json"]:
        return _preflight()
    if args[:2] == ["scan", "--json"] and len(args) == 3:
        return _scan(args[2])
    package = os.environ.get("FAKE_HOST_SOURCE", "unknown") == "package"
    if args[:2] == ["rebase", "--target-image"] and len(args) >= 3 and args[3:] == ["--plan-json"]:
        if not package:
            _say(sys.stderr, "Error: Not booted into a bootc deployment, and no rpm, dpkg or pacman database was found.")
            return 1
        _say(sys.stdout, "Source: package-managed host (rpm database), not a bootc deployment")
        _say(sys.stdout, json.dumps({"from": "package", "to": "ostree", "strategy": "PackageInstall",
                                     "implemented": True, "phases": [], "bootloader": "Grub"}, indent=2))
        return 0
    if package and args[:2] == ["rebase", "--target-image"] and len(args) >= 3:
        return _package_rebase(args[2], args[3:])
    if args[:2] == ["rebase", "--target-image"] and len(args) >= 3:
        return _bootc_rebase(args[2], args[3:])
    return 2


def _commit_plan():
    """`commit --plan-json`: one JSON object on stdout; a refusal exits 1."""
    mode = os.environ.get("FAKE_HOST_PLAN", "ok")
    if not _root():
        _say(sys.stderr, "Error: This command must be run as root (e.g., using sudo).")
        return 1
    if mode == "old":
        _say(sys.stderr, "error: unexpected argument '--plan-json' found")
        return 2
    if mode == "error":
        _say(sys.stderr, "Error: measuring /sysroot/var\n\nCaused by:\n    Input/output error (os error 5)")
        return 1
    _say(sys.stdout, "Warning: {this line} is not the plan")
    if mode == "garbage":
        _say(sys.stdout, "{not a plan")
        return 0
    plan = {"old_system": None if mode == "unnamed" else "Ubuntu 24.04 LTS", "refusal": None,
            "delete": [{"path": "/usr", "bytes": 3_000_000_000}, {"path": "/srv", "bytes": 100_000_000}],
            "keep": [{"path": "/var", "reason": "/var/home uses it"}],
            "firmware": ["delete firmware entry Boot0003 'Ubuntu'"], "total_bytes": 3_100_000_000}
    if mode == "refused":
        plan.update(old_system=None, refusal="/sysroot is not mounted", delete=[], keep=[], total_bytes=0)
    if mode == "partial":
        del plan["keep"]
    if mode == "mistyped":
        plan["total_bytes"] = "3100000000"
    _say(sys.stdout, json.dumps(plan))
    if mode in ("refused", "failed"):
        _say(sys.stderr, "Error: commit refused")
        return 1
    return 0


def _preflight():
    """`preflight --json`: the HostReport of an ostree host."""
    mode = os.environ.get("FAKE_HOST_PREFLIGHT", "ready")
    if mode == "failed":
        _say(sys.stderr, "Error: unrecognized subcommand 'preflight'")
        return 1
    if mode == "garbage":
        _say(sys.stdout, "not a report")
        return 0
    report = {"host": "ostree", "distro": "Bluefin", "root_fs": "btrfs", "luks": False, "lvm": False,
              "esp": "/boot/efi", "decision": mode, "refusals": [], "warnings": []}
    if mode == "warning":
        report.update(luks=None, lvm=None, esp="unknown",
                      warnings=["whether /sysroot is on LUKS or LVM could not be read",
                                "`ostree admin status` failed, so a pending update cannot be ruled out"])
    if mode == "refused":
        report.update(refusals=["staged deployment; complete or undeploy it first"])
    _say(sys.stdout, json.dumps(report, indent=2))
    return 0


def _changes():
    return set(filter(None, os.environ.get("FAKE_HOST_CHANGES", "").split(",")))


def _progress():
    for percent in (0, 50, 100):
        _say(sys.stderr, f"[scan] {percent}%")


def _scan(image):
    """`scan --json`: the document on stdout, everything else on stderr."""
    mode = os.environ.get("FAKE_HOST_SCAN", "yes")
    _say(sys.stderr, f"Scanning target image {image}...")
    if mode == "fail":
        _say(sys.stderr, "Error: failed to fetch manifest: 404 Not Found")
        return 1
    _progress()
    changes = _changes()
    findings = [{"severity": "note", "subject": "CPU microcode", "detail": "fine"}]
    if "hardware" in changes:
        findings.append({"severity": "blocking", "subject": HARDWARE, "detail": "no driver in the target kernel"})
    _say(sys.stdout, json.dumps({
        "compatible": mode != "no",
        "issues": ["no usr/lib/ostree/prepare-root.conf found — not an ostree/bootc image"] if mode == "no" else [],
        "base_change": "base" if "base" in changes else "none",
        "desktop_change": {"from": "gnome", "to": "kde"} if "desktop" in changes else None,
        "hardware": {"target_kernel": "6.12", "devices_checked": 9, "findings": findings},
    }, indent=2))
    return 0


def _bootc_rebase(image, rest):
    """A re-base from an ostree host. Like the real tool, it goes to composefs
    unless it is told the backend, and it refuses what nobody accepted."""
    backend = "composefs"
    if rest[:1] == ["--target-backend"]:
        backend, rest = rest[1], rest[2:]
    known = {"--plan", "--accept-cross-base", "--accept-hardware-gaps", "--de-migrate"}
    if not set(rest) <= known or backend not in ("ostree", "composefs"):
        return 2
    strategy = "CoreMigration" if backend == "composefs" else "OstreeDeploy"
    _say(sys.stdout, f"Route: ostree -> {backend} via {strategy} (implemented)")
    if "--plan" in rest:
        _say(sys.stdout, "Phases: preflight -> import -> deploy -> bootloader")
        _say(sys.stdout, "Bootloader policy: SystemdBoot")
        return 0
    if not _root():
        _say(sys.stderr, "Error: This command must be run as root (e.g., using sudo).")
        return 1
    _progress()
    if "hardware" in _changes() and "--accept-hardware-gaps" not in rest:
        _say(sys.stderr, "Error: refusing to migrate: hardware that works on this machine today is expected to stop")
        return 1
    if "base" in _changes() and "--accept-cross-base" not in rest:
        _say(sys.stderr, "Error: Cross-base re-base detected. Re-run with --accept-cross-base to proceed")
        return 1
    if os.environ.get("FAKE_HOST_REBASE") == "unsigned":
        _say(sys.stderr, f"Error: image {image} is not signed by a trusted signer")
        _say(sys.stderr, "")
        _say(sys.stderr, "Caused by:")
        _say(sys.stderr, "    no signature")
        return 1
    _say(sys.stdout, f"Pulling {image}")
    _say(sys.stderr, "phase 1/4: import")
    if os.environ.get("FAKE_HOST_REBASE") == "fail":
        _say(sys.stdout, "phase 2/4: deploy")
        _say(sys.stderr, "Error: deploy failed")
        _say(sys.stderr, "")
        _say(sys.stderr, "Caused by:")
        _say(sys.stderr, "    No space left on device (os error 28)")
        return 1
    _say(sys.stdout, "[deploy] bootc install to-existing-root")
    _say(sys.stdout, "[phase5] Rebuilding composefs initrd with systemd-boot support...")
    _say(sys.stdout, "Migration staged. Reboot to finish.")
    return 0


def _status():
    status = os.environ.get("FAKE_HOST_STATUS", "ok")
    if status == "fail":
        _say(sys.stderr, "Error: efibootmgr -v failed: no such image")
        return 1
    if status.startswith("boot-txn"):
        classification = "complete" if status == "boot-txn-settled" else "in-progress"
        _say(sys.stderr, f"[boot-txn] startup classification: {classification} "
                         "(phase Committed, target ghcr.io/x/y:z)")
    mode = os.environ.get("FAKE_HOST_WAY_BACK", "none")
    _say(sys.stdout, "Migration status")
    if mode == "none":
        _say(sys.stdout, "  Route: no migration has been staged here")
        return 0
    if mode in ("composefs", "composefs-staged"):
        _say(sys.stdout, "  Route: ostree -> composefs via CoreMigration")
        _say(sys.stdout, "  Target image: ghcr.io/projectbluefin/dakota:stable")
        if mode == "composefs-staged":
            _say(sys.stdout, "  State: staged, not booted yet. Reboot to start the new system.")
            _say(sys.stdout, "  Commit: not applicable (booted the OSTree side)")
        else:
            _say(sys.stdout, "  Commit: available — run `bootc-migrate commit`")
        return 0
    _say(sys.stdout, "  Route: package -> ostree via PackageInstall")
    if mode == "named":
        _say(sys.stdout, "  Migrated from: Ubuntu 24.04 LTS")
    _say(sys.stdout, "  Rollback entry: Previous system (Ubuntu 24.04 LTS)")
    _say(sys.stdout, "  Commit: available — run `bootc-rebase commit` when ready")
    return 0


DROP_STATE_PHRASE = "drop state"  # drop_state::CONFIRMATION of the engine


def _drop_state(dry_run):
    """`--drop-state`: the plan first; a real run then reads the typed phrase
    from stdin and removes the leftover only when it matches. Returns an exit
    status to stop with, or None to go on with the move."""
    leftover = os.environ.get("FAKE_HOST_LEFTOVER")
    mode = os.environ.get("FAKE_HOST_DROP_STATE", "ok")
    if mode == "refused":
        _say(sys.stdout, "Drop state refused: the boot transaction at /var/lib/bootc-rebase/boot-txn.json "
                         "is prepared and can still be resumed")
        _say(sys.stderr, "Error: --drop-state refused: the boot transaction is prepared")
        return 1
    if mode == "empty":
        _say(sys.stdout, "Drop state: no leftover state found; nothing to remove.")
        return 0 if dry_run else None
    _say(sys.stdout, "Drop state would permanently remove:")
    for path in ([leftover] if leftover else ["/state", "/composefs"]):
        _say(sys.stdout, f"  {path}")
    _say(sys.stdout, "Left untouched: /home, /var and the files of the running system.")
    if dry_run:
        return 0
    _say(sys.stdout, f"Type '{DROP_STATE_PHRASE}' to permanently remove the paths above: ")
    if sys.stdin.readline().strip().lower() != DROP_STATE_PHRASE:
        _say(sys.stderr, "Error: not confirmed: nothing was removed and the install did not start")
        return 1
    if leftover and os.path.exists(leftover):
        os.remove(leftover)
    return None


def _package_rebase(image, rest):
    """The package -> ostree route: --plan, the --dry-run readiness report,
    and the real run with its `=== Step N/8 · … ===` banners."""
    if rest[:2] != ["--target-backend", "ostree"]:
        _say(sys.stderr, "Error: no direct route from package to composefs")
        return 1
    rest = rest[2:]
    drop = "--drop-state" in rest
    rest = [arg for arg in rest if arg != "--drop-state"]
    if drop and "--dry-run" in rest:
        return _drop_state(dry_run=True)
    if rest == ["--plan"]:
        _say(sys.stdout, "Source: package-managed host (rpm database), not a bootc deployment")
        _say(sys.stdout, "Route: package -> ostree via PackageInstall (implemented)")
        return 0
    if rest == ["--dry-run", "--accept-cross-base"]:
        _say(sys.stdout, "=== Package host readiness ===")
        _say(sys.stdout, "  [ok] Boot mode: UEFI")
        if os.environ.get("FAKE_HOST_READY", "ready") == "refused":
            _say(sys.stdout, "  [REFUSED] Root filesystem: LVM root is not supported")
            _say(sys.stdout, "Package host decision: refused (see the REFUSED lines above)")
            _say(sys.stdout, "Dry run: nothing was changed.")
            return 0
        _say(sys.stdout, "  [WARNING] SELinux: disabled")
        if "hardware" in _changes():
            _say(sys.stdout, f"[BLOCKING] {HARDWARE}: no driver in the target kernel")
        _say(sys.stdout, "Package host decision: ready, with warnings")
        return 0
    if rest != ["--accept-cross-base"] + (["--accept-hardware-gaps"] if "hardware" in _changes() else []):
        return 2
    if not _root():
        _say(sys.stderr, "Error: This command must be run as root (e.g., using sudo).")
        return 1
    if drop and (stop := _drop_state(dry_run=False)) is not None:
        return stop
    leftover = os.environ.get("FAKE_HOST_LEFTOVER")
    if leftover and os.path.exists(leftover):
        _say(sys.stderr, "Error: /state/deploy is not empty; remove the partial install or use --drop-state")
        return 1
    _say(sys.stdout, "Route: package -> ostree via PackageInstall (implemented)")
    for n, title in enumerate(("Scan target image", f"Pull: {image}", "Boot snapshot: /boot",
                               "Deploy: bootc install to-existing-root (ostree)"), start=1):
        _say(sys.stdout, f"=== Step {n}/8 · {title} ===")
    if os.environ.get("FAKE_HOST_REBASE") == "fail":
        _say(sys.stderr, "Error: No space left on device (os error 28)")
        return 1
    _say(sys.stdout, "=== Step 8/8 · Bootloader: selecting the target entry ===")
    _say(sys.stdout, "Previous system entry staged.")
    return 0


def systemctl(args):
    return int(os.environ.get("FAKE_HOST_REBOOT", "0")) if args == ["reboot"] else 2


def main() -> int:
    name = os.path.basename(sys.argv[0])
    log = os.environ.get("FAKE_HOST_LOG")
    if log:
        with open(log, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"argv": [name, *sys.argv[1:]], "root": _root()}) + "\n")
    handler = {"flatpak-spawn": flatpak_spawn, "pkexec": pkexec, "bootc": bootc,
               "systemctl": systemctl, REBASE: bootc_rebase}[name]
    try:
        return handler(sys.argv[1:])
    except FileNotFoundError:
        _say(sys.stderr, f"{name}: command not found")
        return 127


if __name__ == "__main__":
    sys.exit(main())
