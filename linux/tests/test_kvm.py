"""Can this computer run the Try-first VM (ADR 0004)? Fake hosts: a file
stands for /dev/kvm and a function for its ioctl."""

import errno

import pytest

from tunaos_media_writer import kvm, strings


def answers(version):
    return lambda fd, request: version


def fails(code):
    def ioctl(fd, request):
        raise OSError(code, "fake")

    return ioctl


@pytest.fixture
def device(tmp_path):
    path = tmp_path / "kvm"
    path.write_bytes(b"")
    return str(path)


def test_a_host_with_kvm_can_try(device):
    result = kvm.preflight(device, answers(12))
    assert result.usable
    assert result.problem is None
    assert result.reason == ""
    assert result.choices == ()


def assert_falls_back(result, problem):
    assert not result.usable
    assert result.problem is problem
    assert result.reason == strings.TRY_VM_PROBLEMS[problem.value]
    assert result.choices == ("keep", "replace", "usb")


def test_a_host_without_the_device_falls_back(tmp_path):
    assert_falls_back(kvm.preflight(str(tmp_path / "kvm"), answers(12)), kvm.Problem.MISSING)


def test_a_device_the_person_may_not_open_falls_back(device, monkeypatch):
    def refuse(path, flags):
        raise PermissionError(errno.EACCES, "fake", path)

    # Not chmod: the tests can run as root, which opens any file.
    monkeypatch.setattr(kvm.os, "open", refuse)
    assert_falls_back(kvm.preflight(device, answers(12)), kvm.Problem.DENIED)


def open_fails(monkeypatch, code):
    def fail(path, flags):
        raise OSError(code, "fake", path)

    monkeypatch.setattr(kvm.os, "open", fail)


# systemd makes /dev/kvm before any driver: with virtualization off in the
# firmware the node is there and opening it finds no device.
@pytest.mark.parametrize("code", [errno.ENODEV, errno.ENXIO])
def test_a_device_file_with_no_driver_behind_it_is_missing(device, monkeypatch, code):
    open_fails(monkeypatch, code)
    assert_falls_back(kvm.preflight(device, answers(12)), kvm.Problem.MISSING)


def test_any_other_open_error_is_broken(device, monkeypatch):
    open_fails(monkeypatch, errno.EIO)
    assert_falls_back(kvm.preflight(device, answers(12)), kvm.Problem.BROKEN)


@pytest.mark.parametrize("ioctl", [answers(11), fails(errno.ENOTTY)])
def test_a_device_that_is_not_working_kvm_falls_back(device, ioctl):
    assert_falls_back(kvm.preflight(device, ioctl), kvm.Problem.BROKEN)


def test_a_plain_file_is_not_kvm(device):
    # The real ioctl, which an ordinary file refuses.
    assert_falls_back(kvm.preflight(device), kvm.Problem.BROKEN)


def test_every_problem_has_its_own_reason():
    reasons = [strings.TRY_VM_PROBLEMS[problem.value] for problem in kvm.Problem]
    assert len(set(reasons)) == len(reasons)
