"""The diagnostic report (#1136): people attach it to public issues, so no
planted secret or personal value may be in it."""

import pwd
import shlex
import time

import pytest
from gi.repository import Gio

from tunaos_media_writer import VERSION, diagnostics, protocol
from tunaos_media_writer.flow import DriveDestination, FileDestination, Flow, Source, Stage, Step
from tunaos_media_writer.migrate import Failure, MigrateFlow, MigrateStep, PlanResult, ScanResult
from tunaos_media_writer.modes import Mode
from tunaos_media_writer.protocol import Drive

# The account and the computer that run the app.
LOCAL = diagnostics.Names(users=("jdoe-local",), full=("Quentin Xavier",), hosts=("quentins-box.lan",))

# (a line of the log, what must not be in the report)
PLANTED = [
    ("password: hunter2 and more", "hunter2"),
    ('{"passwordHash": "abc123secret"}', "abc123secret"),
    ("shadow has $6$saltsalt$hashhashhash", "hashhashhash"),
    ("recovery 111111-222222-333333-444444-555555-666666-777777-888888", "333333-444444"),
    ("Authorization: Bearer abcdefgh12345678", "abcdefgh12345678"),
    ("pushed with ghp_ABCDEFGHIJKLMNOPQRSTUVWX", "ghp_ABCDEF"),
    ("run --token s3cr3tvalue now", "s3cr3tvalue"),
    ("-----BEGIN OPENSSH PRIVATE KEY-----\nb3BlbnNzaC1rZXk\n-----END OPENSSH PRIVATE KEY-----", "b3BlbnNzaC1rZXk"),
    ("SSID: Xavier Family WiFi", "Family WiFi"),
    ("psk=correcthorse", "correcthorse"),
    ("mail quentin@example.org today", "quentin@example.org"),
    ("GET https://bob:pw9999@example.org/a", "pw9999"),
    ("GET https://example.org/blob?sig=SIGNED123&x=1", "SIGNED123"),
    ("link 52:54:00:ab:cd:ef up", "52:54:00:ab:cd:ef"),
    ("address 192.168.44.17 and fe80::1c2b:3d4e:5f60:7a8b", "192.168.44.17"),
    ("address fe80::1c2b:3d4e:5f60:7a8b", "3d4e:5f60"),
    ("root=UUID=0f8fad5b-d9cb-469f-a165-70867728950e", "0f8fad5b"),
    ("machine 0123456789abcdef0123456789abcdef", "0123456789abcdef0123456789abcdef"),
    ("ID_SERIAL_SHORT=4C5300012345", "4C5300012345"),
    ("Serial Number: WD-WX12345", "WX12345"),
    ("$ helper write --device '/dev/sdb|32015679488|4C530001SER'", "4C530001SER"),
    ("open /dev/disk/by-id/usb-SanDisk_Ultra_9999SER-0:0", "9999SER"),
    ('"mounted":["/run/media/pathonly/Tax Returns 2025"]', "Tax Returns"),
    ('mounted /run/media/pathonly/STICK\nand pathonly again', "pathonly"),
    ("reading /var/home/homeonly/Documents/My Divorce.iso", "Divorce"),
    ("reading /home/homeonly/a.iso\nowner homeonly", "homeonly"),
    ("cache /home/other1/.cache/tunaos-media-writer/a.iso", "other1"),
    ("Hostname set to <loghost7>.", "loghost7"),
    ("Jan 01 10:00:00 syslogbox systemd[1]: started", "syslogbox"),
    ("session opened for user loguser9(uid=1000)", "loguser9"),
    ("full name: Zelda Quux", "Zelda"),
    ("jdoe-local logged in", "jdoe-local"),
    ("Quentin said hello", "Quentin"),
    ("on quentins-box now", "quentins-box"),
    # Other accounts, as the move tool prints them (--de-migrate).
    ("  maria: no kde config to stash.", "maria"),
    ("  maria: stashed 3 path(s) into /var/lib/x", "maria"),
    ("  maria: no previous gnome stash to restore (first switch to it).", "maria"),
    ("  maria: restored 2 previously-stashed kde path(s).", "maria"),
    ("Error: stashing kde config for maria: denied", "maria"),
    ("Error: restoring gnome config for maria: denied", "maria"),
    ("Error: running pre-switch hooks for maria: denied", "maria"),
    ("Error: running post-switch hooks for maria: denied", "maria"),
    ("source human account `maria` already exists in the target image", "maria"),
    # File and volume names hold colons and apostrophes.
    ("open '/run/user/1000/doc/ab12/Case: Jane Roe.json'", "Jane Roe"),
    ("open /run/user/1000/doc/ab12/Jane's papers.json", "papers"),
    ("--out '/home/someone/Downloads/Case: Jane Roe/x.iso'", "Jane Roe"),
    ("""--out '/home/someone/Downloads/Divorce - Jane'"'"'s papers/x.iso'""", "papers"),
    ("mounted /run/media/someone/Case: Jane Roe", "Jane Roe"),
    ("""mounted '/run/media/someone/Jane'"'"'s papers'""", "papers"),
    ("--device '/dev/sdb|320|AB'\"'\"'CD9999'", "CD9999"),
    # Short disk ids.
    ("root=UUID=ABCD-1234 rw", "ABCD-1234"),
    ("UUID=0123456789ABCDEF /mnt ntfs", "0123456789ABCDEF"),
    ("PARTUUID=1234abcd-01", "1234abcd-01"),
    ('/dev/sda1: UUID="ABCD-1234" TYPE="vfat"', "ABCD-1234"),
    ('{"uuid": "ABCD-1234"}', "ABCD-1234"),
    ("[var] dedicated (ext4, UUID=abcd-ef01, options=rw)", "abcd-ef01"),
    ("grub: search --fs-uuid --set=root ABCD-1234", "ABCD-1234"),
    (r"dev-disk-by\x2duuid-ABCD\x2d1234.device: timed out", "1234.device"),
    # The account lists of the move tool; the names go everywhere.
    ("Source-only accounts carried verbatim: maria, pedro\nmaria again", "maria"),
    ("Source-only accounts carried verbatim: maria, pedro\npedro again", "pedro"),
    ("[etc] 2 added account(s) use this system's id for their group: maria, pedro", "maria"),
    ("[etc] 2 added account(s) use this system's id for their group: maria, pedro\npedro again", "pedro"),
    # Paths relative to /var, and files in hidden folders.
    ("    home/maria/Documents/Divorce.pdf", "maria"),
    ("    home/maria/Documents/Divorce.pdf", "Divorce"),
    ("    home/jdoe-local/Documents/Divorce.pdf", "Divorce"),
    ("error: copying 'home/maria/Divorce.pdf'", "Divorce"),
    ("reading /home/maria/.local/share/Trash/files/Divorce.pdf", "Divorce"),
    ("reading /var/roothome/Divorce.pdf", "Divorce"),
    ("reading /root/Divorce.pdf", "Divorce"),
    # Every listing of the /var verification.
    ("  1 path(s) missing from the live /var:\n    srv/share/Divorce.pdf", "Divorce"),
    ("  2 path(s) different size (informational):\n    lib/a\n    mnt/disk/Divorce.pdf", "Divorce"),
    ("  41 path(s) different file type (informational):\n    Divorce\n    … and 40 more", "Divorce"),
    # Wi-Fi names in file names.
    ("failed to preserve carried path /etc/NetworkManager/system-connections/Smiths.nmconnection", "Smiths"),
    ("    /etc/NetworkManager/system-connections/Xavier's: Family.nmconnection", "Family"),
    ("    NetworkManager/system-connections/Smiths.nmconnection\njoined Smiths", "Smiths"),
    ("    /etc/sysconfig/network-scripts/ifcfg-Smiths", "Smiths"),
    ("    lib/iwd/Smiths.psk", "Smiths"),
    # Files named after an account.
    ("    /etc/sudoers.d/maria", "maria"),
    ("open /var/lib/AccountsService/users/maria: denied", "maria"),
    ("open /var/spool/cron/maria: denied", "maria"),
    ("open /var/lib/systemd/linger/maria: denied", "maria"),
    # A token that is a value, not the cause of a failure.
    ("token: s3cr3t", "s3cr3t"),
    ("auth token:s3cr3t", "s3cr3t"),
    ('token=Get "s3cr3t"', "s3cr3t"),
    ('{"token": "s3cr3t"}', "s3cr3t"),
    # The drive that replaced the chosen one.
    ('error: The USB drive changed. Choose it again.: identity "NEW5300012345" != "OLDSER99"', "NEW5300012345"),
    (r'identity "NEW\"QUOTE777" != "OLD\"QUOTE888"', "QUOTE777"),
    # The paths that the move tool prints while it copies /var.
    ("copying file /var/srv/share/Divorce.pdf: No space left on device (os error 28)", "Divorce"),
    ('  Warning: skipping special file at "/var/srv/Jane Roe/app.sock"', "Jane Roe"),
    ('Warning: skipping special file at "/var/data/a \\"b\\": Roe.sock"', "Roe"),
    ("copying directory /var/srv/Jane Roe: Permission denied (os error 13)", "Jane Roe"),
    ("copying symlink /var/opt/Divorce: File exists (os error 17)", "Divorce"),
    ("reading directory /var/Divorce papers: Input/output error (os error 5)", "Divorce"),
    ("reading the type of /var/srv/a; Divorce: x.pdf: Input/output error (os error 5)", "Divorce"),
    ("failed to open src for xattr copy: /var/srv/Divorce.pdf: it is not a regular file", "Divorce"),
    ("failed to create dst for xattr copy: /ostree/deploy/default/var/srv/Divorce.pdf: denied", "Divorce"),
    ("failed to set ownership on the copy of /var/srv/Divorce.pdf", "Divorce"),
    ("    1: failed to set times on the copy of /var/srv/Divorce.pdf", "Divorce"),
    ("Warning: failed to set xattr 'user.a' on the copy of /var/srv/Divorce.pdf: denied (os error 1)", "Divorce"),
    ("Warning: failed to set xattr 'user.a' on /sysroot/var/srv/Divorce.pdf: denied (os error 1)", "Divorce"),
    ("reading /var/srv/Divorce: Permission denied (os error 13)", "Divorce"),
    ("deleting /sysroot/state/os/default/var/srv/Divorce: Directory not empty (os error 39)", "Divorce"),
    ("measuring /sysroot/state/os/default/var/srv/Divorce", "Divorce"),
    # Several failed copies share one line.
    ("1 more error(s) in the same copy: copying file /var/srv/a: Full (os error 28); "
     "copying file /var/srv/Divorce: Full (os error 28): copying file /var/srv/b: Full (os error 28)", "Divorce"),
    ("1 more error(s) in the same copy: copying file /var/srv/a: Full (os error 28): "
     "copying file /var/srv/Divorce: Full (os error 28)", "Divorce"),
    # What setfiles prints when it labels the new /var.
    ("setfiles: Could not set context for /target/ostree/deploy/default/var/srv/Jane Roe/Divorce.pdf:  "
     "Invalid argument", "Jane Roe"),
    ("Error: setfiles in the target image failed (exit 255): setfiles: Could not set context for "
     "/target/ostree/deploy/default/var/srv/Divorce.pdf:  Operation not permitted", "Divorce"),
    # Any other tool, and any other text before the path.
    ("cp: cannot stat '/var/Jane Roe/a': denied", "Jane Roe"),
    ("odd /sysroot/var/lib/libvirt/images/Divorce.qcow2 is busy", "Divorce"),
    ("see /var/log/Divorce.log", "Divorce"),
    ("see /var/tmpDivorce/a", "Divorce"),
    # The package move prints each top folder of /var.
    ("[var] carried /var/Divorce -> /sysroot/ostree/deploy/default/var/Divorce (12 files, 3 MB, 20 ms)",
     "Divorce"),
    ("[var] carried /var/Jane -> Roe -> /sysroot/ostree/deploy/default/var/Jane -> Roe (1 files, 0 MB, 2 ms)",
     "Roe"),
    ("[package-data] /var/Divorce: 1200 files, 300 MB, still copying…", "Divorce"),
    ("[package-data] /var/Jane Roe: 1200 files, 300 MB, still copying…", "Jane Roe"),
    ("Error: carrying /var/Divorce to /sysroot/ostree/deploy/default/var/Divorce: copying directory "
     "/var/Divorce: No space left on device (os error 28)", "Divorce"),
    ("    0: carrying /var/Jane Roe to /sysroot/ostree/deploy/default/var/Jane Roe", "Jane Roe"),
    ("carrying /var/a: Roe to /sysroot/var/a: Roe: Permission denied (os error 13)", "Roe"),
]


def write_failure(line: str) -> Flow:
    flow = Flow()
    flow.step, flow.stage = Step.ERROR, Stage.WRITING
    flow.source = Source(label="x", save_name="x.iso", target_id="yellowfin:gnome:linux/amd64",
                         ref="ghcr.io/tuna-os/yellowfin:gnome")
    flow.error = protocol.Error("device-changed", f"It failed. {line}")
    return flow


def report(flow=None, migrate=None, lines=(), mode=Mode.WRITE):
    return diagnostics.report(mode, flow or Flow(), migrate or MigrateFlow(), list(lines), names=LOCAL)


@pytest.mark.parametrize("line,secret", PLANTED)
def test_a_planted_value_in_the_log_or_an_error_is_not_in_the_report(line, secret):
    assert secret not in report(lines=line.split("\n"))
    assert secret not in report(write_failure(line))


def test_all_planted_values_at_once():
    text = report(lines="\n".join(line for line, _secret in PLANTED).split("\n"))
    assert [secret for _line, secret in PLANTED if secret in text] == []


def test_the_results_of_a_move_are_scrubbed_and_kept():
    migrate = MigrateFlow()
    migrate.step, migrate.failure = MigrateStep.FAILED, Failure.NETWORK
    migrate.error = "Error: no route\npassword: hunter2"
    migrate.scan = ScanResult(False, ("user 'scanuser' has a uid clash",), error="mail a@b.org",
                              hardware=("GPU: too old",))
    migrate.plan = PlanResult("Route: ostree -> composefs\ntoken=plansecret", False, detail="/home/planuser/x")
    text = report(migrate=migrate, mode=Mode.MIGRATE)
    for secret in ("hunter2", "scanuser", "a@b.org", "plansecret", "planuser"):
        assert secret not in text
    for useful in ("Mode: move", "failed", "network", "no route", "GPU: too old", "Route: ostree -> composefs"):
        assert useful in text


def test_the_useful_fields_survive():
    flow = write_failure("")
    text = report(flow, lines=["$ tunaos-media-helper write", "error (device-changed): changed", "[exit 1]",
                               "Created symlink getty@tty1.service", "sha256:" + "ab" * 32])
    for useful in (VERSION, "Mode: write", "Step: error", "Stage: writing", "device-changed",
                   "yellowfin:gnome:linux/amd64", "ghcr.io/tuna-os/yellowfin:gnome", "[exit 1]",
                   "getty@tty1.service", "ab" * 32, "Architecture: "):
        assert useful in text


@pytest.mark.parametrize("in_flatpak,path", [(False, "etc/os-release"), (True, "run/host/os-release")])
def test_the_system_is_the_hosts(tmp_path, in_flatpak, path):
    (tmp_path / path).parent.mkdir(parents=True)
    (tmp_path / path).write_text('NAME="Fedora Linux"\nID=fedora\nVERSION_ID="44"\n', encoding="utf-8")
    if in_flatpak:
        (tmp_path / ".flatpak-info").touch()
    text = diagnostics.report(Mode.WRITE, Flow(), MigrateFlow(), [], names=LOCAL, root=str(tmp_path))
    assert "System: fedora 44" in text
    assert f"Flatpak: {'yes' if in_flatpak else 'no'}" in text


def test_the_saved_file_is_the_previewed_text(tmp_path):
    text = report(lines=["password: hunter2", "Zoë"])
    diagnostics.save(Gio.File.new_for_path(str(tmp_path / "report.txt")), text)
    assert (tmp_path / "report.txt").read_bytes() == text.encode()


@pytest.mark.parametrize("line", [
    'error (network): token: Get "https://ghcr.io/token": dial tcp: lookup ghcr.io: no such host',
    "Requesting bearer token: invalid status code from registry 403 (Forbidden)",
    "unable to retrieve auth token: invalid username/password: unauthorized",
])
def test_the_cause_of_a_failed_token_request_survives(line):
    assert line in report(lines=[line])


def test_the_cause_survives_when_the_url_query_goes():
    line = 'token: Get "https://ghcr.io/token?scope=x": dial tcp: lookup ghcr.io: no such host'
    assert line.replace("scope=x", "<redacted>") in report(lines=[line])


@pytest.mark.parametrize("path", [
    "/mnt/data/Case: Jane Roe.json",
    "/home/someone/.private/Jane's papers.json",
    "/run/user/1000/doc/ab12/Jane's: papers.json",
])
def test_a_chosen_file_is_removed_and_the_rest_of_its_line_stays(path):
    flow = write_failure("")
    flow.step, flow.source = Step.DESTINATION, Source(label="x", save_name="x.iso", target_id="t")
    flow.remember_request(path, "Jane Roe.iso")
    flow.start(FileDestination(path + ".iso"))
    command = shlex.join(["helper", "build", "--request", path, "--out", path + ".iso", "--resume"])
    text = report(flow, lines=[f"$ {command}", f"open {path}: permission denied",
                               "cache /home/someone/.cache/tunaos-media-writer/Jane Roe.iso"])
    assert "Jane" not in text and "papers" not in text
    assert "--resume" in text
    assert ": permission denied" in text


def test_system_accounts_of_a_list_are_not_learned():
    text = report(lines=["Source-only accounts carried verbatim: disk, docker, systemd-oom, maria",
                         "the disk is full; docker stopped"])
    assert "the disk is full; docker stopped" in text and "maria" not in text


@pytest.mark.parametrize("line,kept", [
    ("Error: copying /var into the OSTree stateroot: copying file /var/srv/share/Divorce: x.pdf: "
     "No space left on device (os error 28)",
     "Error: copying /var into the OSTree stateroot: copying file /var/srv/<redacted>: "
     "No space left on device (os error 28)"),
    ("1 more error(s) in the same copy: copying file /var/lib/a b: Full (os error 28); "
     "copying symlink /var/c: it is not a regular file: copying file /var/srv/d: Full (os error 28)",
     "1 more error(s) in the same copy: copying file /var/lib/<redacted>: Full (os error 28); "
     "copying symlink /var/<redacted>: it is not a regular file: copying file /var/srv/<redacted>: "
     "Full (os error 28)"),
    ('Warning: skipping special file at "/var/srv/Jane Roe/app.sock"',
     'Warning: skipping special file at "/var/srv/<redacted>'),
    ("[phase4] copying /var with 4 workers", "[phase4] copying /var with 4 workers"),
])
def test_a_failed_copy_keeps_the_top_folder_and_the_cause(line, kept):
    assert f"\n{kept}\n" in report(lines=[line])


_DEPLOY = "/sysroot/ostree/deploy/default/var"


@pytest.mark.parametrize("line,kept", [
    (f"[var] carried /var/Jane Roe -> {_DEPLOY}/Jane Roe (12 files, 3 MB, 20 ms)",
     f"[var] carried /var/<redacted> -> {_DEPLOY}/<redacted> (12 files, 3 MB, 20 ms)"),
    (f"[var] carried /var/srv -> {_DEPLOY}/srv (12 files, 3 MB, 20 ms)",
     f"[var] carried /var/srv -> {_DEPLOY}/srv (12 files, 3 MB, 20 ms)"),
    (f"[var] carried /opt -> {_DEPLOY}/opt (1 files, 0 MB, 2 ms)",
     f"[var] carried /opt -> {_DEPLOY}/opt (1 files, 0 MB, 2 ms)"),
    ("[package-data] /var/lib/flatpak: 1200 files, 300 MB, still copying…",
     "[package-data] /var/lib/<redacted>: 1200 files, 300 MB, still copying…"),
    (f"Error: carrying /var/Jane Roe to {_DEPLOY}/Jane Roe: copying directory /var/Jane Roe: "
     "No space left on device (os error 28)",
     f"Error: carrying /var/<redacted> to {_DEPLOY}/<redacted>: copying directory /var/<redacted>: "
     "No space left on device (os error 28)"),
    (f"carrying /var/srv to {_DEPLOY}/srv: Permission denied (os error 13)",
     f"carrying /var/srv to {_DEPLOY}/srv: Permission denied (os error 13)"),
    (f"carrying /var/log to {_DEPLOY}/log: copying file /var/log/Jane Roe: Full (os error 28)",
     f"carrying /var/log to {_DEPLOY}/log: copying file /var/log/<redacted>: Full (os error 28)"),
    ("setfiles: Could not set context for /target/ostree/deploy/default/var/srv/a b:  Invalid argument",
     "setfiles: Could not set context for /target/ostree/deploy/default/var/srv/<redacted>"),
])
def test_the_package_move_keeps_the_top_folder_and_the_counts(line, kept):
    assert f"\n{kept}\n" in report(lines=[line])


@pytest.mark.parametrize("line", [
    "Logging re-base output to /var/log/bootc-rebase.log",
    "reading the snapshot in /var/log/bootc-migrate/snapshot.json",
    "state in /var/lib/bootc-rebase/report.json",
    "scratch /var/tmp/bootc-1/x",
    "[var] live /var copied to /sysroot/ostree/deploy/default/var (3 files, 0 MB, 1s)",
    "linking /opt of the new deployment to /var/opt",
])
def test_the_paths_that_maintainers_need_survive(line):
    assert f"\n{line}\n" in report(lines=[line])


def test_the_var_listing_keeps_its_counts_and_top_folders():
    text = report(lines=["  41 path(s) missing from the live /var:", "    lib/app/Divorce", "    … and 40 more",
                         "=== Kept ==="])
    for useful in ("41 path(s) missing", "    lib/<redacted>\n", "… and 40 more", "=== Kept ==="):
        assert useful in text


@pytest.mark.parametrize("path", ["/mnt/data/Jane Roe.json", "/mnt/data/Jane's \"Roe\".json"])
def test_a_request_file_that_was_rejected_is_removed(path):
    flow = Flow()
    flow.remember_request(path)
    error = OSError(2, "No such file or directory", path)
    text = report(flow, lines=[f"{path}: bad JSON", f"{path}: {error}"])
    assert "Jane" not in text and "Roe" not in text
    assert ": bad JSON" in text


def test_the_files_and_drives_of_earlier_attempts_are_removed():
    flow = Flow()
    source = Source(label="x", save_name="x.iso", target_id="t")
    drive = Drive("/dev/sdb|320|SER'777", "/dev/sdb", "Stick", 320)
    for destination in (FileDestination("/mnt/data/Jane Roe.iso"), DriveDestination(drive, "Stick"),
                        FileDestination("/mnt/data/other.iso")):
        flow.step, flow.source = Step.DESTINATION, source
        flow.start(destination)
    text = report(flow, lines=["--out '/mnt/data/Jane Roe.iso'", "drive SER'777 is gone"])
    assert "Jane" not in text and "SER" not in text


def test_the_serial_of_the_chosen_drive_is_removed():
    flow = write_failure("")
    flow.step, flow.source = Step.DESTINATION, Source(label="x", save_name="x.iso", target_id="t")
    flow.start(DriveDestination(Drive("/dev/sdb|320|SER'777", "/dev/sdb", "Stick", 320), "Stick"))
    assert "SER" not in report(flow, lines=["drive SER'777 is gone"])


def test_the_other_accounts_of_this_computer_are_known(monkeypatch):
    other = pwd.struct_passwd(("otheracct", "x", 1001, 1001, "Wilhelmina Zed,,,", "/var/home/otherdir", "/bin/sh"))
    monkeypatch.setattr(pwd, "getpwall", lambda: [other])
    names = diagnostics.local_names()
    text = diagnostics.scrub("otheracct otherdir Wilhelmina", names)
    assert text == "<redacted> <redacted> <redacted>"


@pytest.mark.parametrize("word", ["a" * 80_000, "a." * 40_000, "x@" * 40_000])
def test_a_very_long_word_does_not_stall_the_window(word):
    start = time.monotonic()
    diagnostics.scrub(word, LOCAL)
    assert time.monotonic() - start < 5


# What helper/cmd/tunaos-media-helper prints before a build: the whole
# request, as Go's MarshalIndent writes it.
REQUEST_LOG = r"""engine /app/bin/tunaos-media-engine (tacklebox v0.2.1)
request:
{
  "image": "tuna-os/yellowfin:gnome",
  "note": "for Wilma",
  "options": {
    "extraRun": [
      "echo 'wilma:sw0rdfish' | chpasswd",
      "useradd -c 'Wilma Flint' wflint"
    ],
    "label": "WILMA_STICK",
    "outputFilename": "Wilma \u0026 Fred.iso"
  }
}""".split("\n")
REQUEST_VALUES = ("Wilma", "sw0rdfish", "wflint", "Flint", "WILMA_STICK", "Fred", "yellowfin:gnome\",")


def test_the_request_that_the_helper_prints_is_removed():
    text = report(write_failure(""), lines=[*REQUEST_LOG, "the build failed", "[exit 1]"])
    assert [value for value in REQUEST_VALUES if value in text] == []
    for useful in ("engine /app/bin/tunaos-media-engine", "request:", "the build failed\n[exit 1]"):
        assert useful in text


def test_a_request_that_is_cut_off_is_removed_to_the_end():
    text = report(lines=REQUEST_LOG[:-2])
    assert [value for value in REQUEST_VALUES if value in text] == []


# folder of the chosen file, and what must not be in the report
FOLDERS = [
    ("/mnt/data/Jane Roe", "Jane Roe"),
    ("/var/mnt/disk/Jane's papers", "papers"),
    ("/mnt/Jane Roe 10.0.0.1", "Jane Roe"),
    ("/JaneRoe", "JaneRoe"),
    ("/var/srv/Jane Roe", "Jane Roe"),
]


def folder_lines(folder):
    return [f"The folder {folder} does not exist.",
            f"open {folder}/.tacklebox-trust-123/root.json: no",
            shlex.join(["write-medium", "--trust-root", f"{folder}/.sigstore-trusted-root-1.json"])]


@pytest.mark.parametrize("folder,secret", FOLDERS)
@pytest.mark.parametrize("picked", ["destination", "request"])
def test_the_folder_of_a_chosen_file_is_removed(folder, secret, picked):
    flow = write_failure("")
    flow.step, flow.source = Step.DESTINATION, Source(label="x", save_name="x.iso", target_id="t")
    if picked == "request":
        flow.remember_request(f"{folder}/x.json")
    else:
        flow.start(FileDestination(f"{folder}/x.iso"))
    flow.error = protocol.Error("storage", folder_lines(folder)[0])
    text = report(flow, lines=folder_lines(folder))
    assert secret not in text
    assert "does not exist." in text and "root.json: no" in text


def test_a_chosen_folder_in_a_home_does_not_keep_its_other_files():
    flow = Flow()
    flow.remember_request("/home/someone/x.json")
    text = report(flow, lines=["open /home/someone/Documents/Divorce.pdf"])
    assert "someone" not in text and "Divorce" not in text


def test_a_chosen_folder_in_var_does_not_keep_its_other_files():
    flow = Flow()
    flow.remember_request("/var/srv/share/x.json")
    text = report(flow, lines=["open /var/srv/share/Divorce.pdf",
                               "open /target/ostree/deploy/default/var/srv/share/Divorce.pdf"])
    assert "Divorce" not in text


@pytest.mark.parametrize("folder", ["/", "/tmp", "/mnt", "/var/tmp", "/run/media"])
def test_a_general_folder_is_not_removed_everywhere(folder):
    flow = Flow()
    flow.remember_request(f"{folder.rstrip('/')}/x.json")
    line = f"mounted at {folder} now"
    assert line in report(flow, lines=[line])
