"""The diagnostic report (#1136): people attach it to public issues, so no
planted secret or personal value may be in it."""

import pytest
from gi.repository import Gio

from tunaos_media_writer import VERSION, diagnostics, protocol
from tunaos_media_writer.flow import Flow, Source, Stage, Step
from tunaos_media_writer.migrate import Failure, MigrateFlow, MigrateStep, PlanResult, ScanResult
from tunaos_media_writer.modes import Mode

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
