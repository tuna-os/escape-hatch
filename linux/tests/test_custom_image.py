"""A typed image with the repository that must have signed it: the form
check, the source, and the check and build against the fake helper."""

import os
import shlex

import pytest

from test_controller import controller, first_drive, loaded, notices
from tunaos_media_writer import protocol, strings
from tunaos_media_writer.catalog import Catalog
from tunaos_media_writer.custom_image import default_signer, full_reference, valid_image, valid_signer
from tunaos_media_writer.flow import DriveDestination, FileDestination, Flow, Notice, Source, Step

IMAGE = "ghcr.io/fake/own-os"
SIGNER = "fake/own-os"
DIGEST = "sha256:" + "a" * 64


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for name in ("FAKE_HELPER_BUILD_SIGNER", "FAKE_HELPER_DIGEST"):
        monkeypatch.delenv(name, raising=False)


BAD_IMAGES = [
    "", "own-os", "fake/own-os", "ghcr.io/own-os", "docker.io/fake/own-os", "ghcr.io.example/fake/own-os",
    "https://ghcr.io/fake/own-os", "docker://ghcr.io/fake/own-os", "-ghcr.io/fake/own-os", "--out=x",
    "ghcr.io/fake/own-os ", " ghcr.io/fake/own-os", "ghcr.io/fake/own os", "ghcr.io/fake/own-os\n",
    "ghcr.io/fake/own-os:", "ghcr.io/fake/own-os:-x", "ghcr.io/Fake/own-os", "ghcr.io/fake/../own-os",
    "ghcr.io/fake//own-os", "ghcr.io/fake/own-os@" + DIGEST, "ghcr.io/fake/own-os:latest@" + DIGEST,
    "ghcr.io/fake/own-os:" + "t" * 129,
]
BAD_SIGNERS = [
    "", "fake", "fake/", "/own-os", "-fake/own-os", "--key/x", "fake/own-os ", "fake/own os", "fake/own-os\n",
    "fake/own-os/x", "fake/..", "fa--ke/own-os", "fake/own-os@", "fake/own-os@-x", "fake/own-os@a..b",
    "fake/own-os@a/b", "fake/own-os@main.lock", "https://github.com/fake/own-os",
    "fake/own-os@main:cosign.pub",  # a key signer stays command line only
]


@pytest.mark.parametrize("image", [IMAGE, IMAGE + ":latest", "quay.io/fake/own-os:v1.0_x", "ghcr.io/a/b/c.d-e:X"])
def test_valid_image(image):
    assert valid_image(image)


@pytest.mark.parametrize("signer", [SIGNER, "Fake/Own.OS_x", "fake/own-os@testing", "fake/own-os@v1.x"])
def test_valid_signer(signer):
    assert valid_signer(signer)


@pytest.mark.parametrize("image", BAD_IMAGES)
def test_malformed_image(image):
    assert not valid_image(image) and default_signer(image) == ""


@pytest.mark.parametrize("signer", BAD_SIGNERS)
def test_malformed_signer(signer):
    assert not valid_signer(signer)


@pytest.mark.parametrize("image,signer", [
    (IMAGE, SIGNER), (IMAGE + ":v1", SIGNER),
    ("quay.io/fake/own-os", ""), ("ghcr.io/fake/images/own-os", ""),
    ("ghcr.io/fa_ke/own-os", ""),  # not a GitHub owner name
])
def test_default_signer(image, signer):
    assert default_signer(image) == signer


def test_full_reference():
    assert full_reference(IMAGE) == IMAGE + ":latest"
    assert full_reference(IMAGE + ":v1") == IMAGE + ":v1"


def signature(image=IMAGE + ":latest", signed_by=SIGNER, digest=DIGEST):
    return protocol.Signature(image=image, signed_by=signed_by, platform_digest=digest)


def test_source_from_image():
    source = Source.from_image(signature(), SIGNER + "@testing")
    assert source.build_args() == ["--image", IMAGE + ":latest", "--signed-by", SIGNER + "@testing"]
    assert source.signed_by == SIGNER and source.platform_digest == DIGEST
    assert source.save_name == "own-os.iso" and not source.from_tunaos and not source.ready_made
    long = Source.from_image(signature(image="ghcr.io/fake/" + "x" * 300 + ":latest"), SIGNER)
    assert len(long.save_name) < 200 and long.save_name.endswith(".iso")


def test_key_differs_for_each_image_signer_and_digest():
    sources = [
        Source.from_image(signature(), SIGNER),
        Source.from_image(signature(image=IMAGE + ":v1"), SIGNER),
        Source.from_image(signature(), SIGNER + "@testing"),
        Source.from_image(signature(signed_by="other/repo"), "other/repo"),
        Source.from_image(signature(digest="sha256:" + "b" * 64), SIGNER),
    ]
    assert len({s.key for s in sources}) == len(sources)


def test_image_during_a_job_does_not_speak_of_a_link():
    flow = Flow()
    flow.catalog_loaded(Catalog([], [], []))
    source = Source.from_image(signature(), SIGNER)
    flow.open_bootables(source)
    flow.start(FileDestination("/x.iso"))
    flow.open_bootables(source)
    assert flow.take_notice() is Notice.IMAGE_BUSY


def command(ctl, subcommand):
    """The helper's arguments of the last run of subcommand, from the log."""
    lines = [line for line in ctl.details if line.startswith("$ ") and subcommand in shlex.split(line)]
    args = shlex.split(lines[-1])
    return args[args.index(subcommand):]


def checked(fake_env, run_until, image=IMAGE, signer=SIGNER):
    flow, ctl = loaded(fake_env, run_until)
    ctl.open_image(image, signer)
    run_until(lambda: flow.step is Step.DESTINATION)
    return flow, ctl


def save(flow, ctl, run_until, out):
    ctl.start(FileDestination(str(out)))
    run_until(lambda: flow.step is not Step.PROGRESS)


@pytest.mark.parametrize("image,signer", [
    (IMAGE, default_signer(IMAGE)),
    (IMAGE + ":v1", SIGNER + "@testing"),
    (IMAGE, "Fake/Own-OS"),  # GitHub names have no case
    ("quay.io/fake/own-os", SIGNER),
    ("ghcr.io/fake/images/own-os:v1", SIGNER),
])
def test_check_then_build(fake_env, run_until, image, signer):
    flow, ctl = loaded(fake_env, run_until)
    seen = notices(flow)
    ctl.open_image(image, signer)
    assert seen == [Notice.IMAGE_CHECKING] and flow.step is Step.CHOOSE and flow.source is None
    run_until(lambda: flow.step is Step.DESTINATION)
    assert command(ctl, "check-image") == ["check-image", "--image", image, "--signed-by", signer]
    assert flow.source.image == full_reference(image) and flow.source.signer == signer
    assert flow.source.platform_digest and flow.destination is None
    out = fake_env / "own.iso"
    save(flow, ctl, run_until, out)
    assert flow.step is Step.DONE and out.exists(), (flow.error, ctl.details)
    assert command(ctl, "build") == ["build", "--image", full_reference(image), "--signed-by", signer,
                                     "--out", str(out)]


@pytest.mark.parametrize("image,signer", [
    *((image, SIGNER) for image in BAD_IMAGES), *((IMAGE, signer) for signer in BAD_SIGNERS),
    ("quay.io/fake/own-os", default_signer("quay.io/fake/own-os")),
    ("ghcr.io/fake/images/own-os", default_signer("ghcr.io/fake/images/own-os")),
])
def test_malformed_input_never_starts_the_helper(tmp_path, monkeypatch, image, signer):
    flow, ctl = controller(tmp_path)
    flow.catalog_loaded(Catalog([], [], []))
    monkeypatch.setattr(ctl, "_spawn", lambda *_args, **_kwargs: pytest.fail("the helper started"))
    ctl.open_image(image, signer)
    assert flow.take_notice() is Notice.IMAGE_REFUSED and flow.source is None and flow.step is Step.CHOOSE
    assert flow.link_message == (strings.IMAGE_SIGNER_FORM if valid_image(image) else strings.IMAGE_FORM)


@pytest.mark.parametrize("image,signer,reason", [
    ("ghcr.io/fake/unsigned-os", "fake/unsigned-os", "unsigned"),
    (IMAGE, "someone/else", "other-signer"),
])
def test_refused_image_selects_nothing(fake_env, run_until, image, signer, reason):
    flow, ctl = loaded(fake_env, run_until)
    seen = notices(flow)
    ctl.open_image(image, signer)
    run_until(lambda: Notice.IMAGE_REFUSED in seen)
    assert flow.step is Step.CHOOSE and flow.source is None
    assert reason in flow.link_message and signer in flow.link_message  # the helper's sentence


@pytest.mark.parametrize("change", [
    {"image": "ghcr.io/fake/other-os:latest"}, {"signed_by": "someone/else"}, {"signed_by": ""},
    {"method": "key"}, {"platform_digest": ""}, None,
])
def test_check_that_does_not_match_the_question_selects_nothing(fake_env, run_until, monkeypatch, change):
    """Exit 0 alone is not a pass: the event must answer what was asked."""
    fields = {"image": IMAGE + ":latest", "signed_by": SIGNER, "platform_digest": DIGEST}
    event = protocol.Signature(**{**fields, **change}) if change is not None else None
    real = protocol.parse_event

    def parse(line):
        parsed = real(line)
        return event if isinstance(parsed, protocol.Signature) else parsed

    monkeypatch.setattr(protocol, "parse_event", parse)
    flow, ctl = loaded(fake_env, run_until)
    seen = notices(flow)
    ctl.open_image(IMAGE, SIGNER)
    run_until(lambda: Notice.IMAGE_REFUSED in seen)
    assert flow.source is None and flow.link_message == strings.IMAGE_CHECK_FAILED.format(signer=SIGNER)


@pytest.mark.parametrize("name,value", [
    ("FAKE_HELPER_BUILD_SIGNER", "someone/else"), ("FAKE_HELPER_BUILD_SIGNER", "none"), ("FAKE_HELPER_DIGEST", DIGEST),
])
def test_image_that_changed_after_the_check_is_not_written(fake_env, run_until, monkeypatch, name, value):
    flow, ctl = checked(fake_env, run_until)
    monkeypatch.setenv(name, value)
    choice = first_drive(ctl, run_until)
    ctl.start(DriveDestination(choice.drive, choice.label))
    run_until(lambda: flow.step is not Step.PROGRESS)
    assert flow.step is Step.ERROR and flow.error.kind == "image-changed", ctl.details
    assert not any(" write --iso" in line for line in ctl.details)
    assert not os.path.exists(choice.drive.path) and not os.path.exists(ctl.iso_path_for(flow.source))
    # The same for a file that the user saves.
    flow.retry()
    out = fake_env / "own.iso"
    save(flow, ctl, run_until, out)
    assert flow.step is Step.ERROR and flow.error.kind == "image-changed" and not out.exists()


def write_to_stick(flow, ctl, run_until, choice):
    ctl.start(DriveDestination(choice.drive, choice.label))
    run_until(lambda: flow.step is not Step.PROGRESS)
    assert flow.step is Step.DONE, (flow.error, ctl.details)
    reused = any(line.startswith("reusing ") for line in ctl.details)
    flow.start_over()
    return reused


def test_built_image_is_reused_only_for_the_same_signer_and_digest(fake_env, run_until, monkeypatch):
    flow, ctl = checked(fake_env, run_until)
    choice = first_drive(ctl, run_until)
    assert not write_to_stick(flow, ctl, run_until, choice)

    def again(signer):
        ctl.open_image(IMAGE, signer)
        run_until(lambda: flow.step is Step.DESTINATION)
        return write_to_stick(flow, ctl, run_until, choice)

    assert again(SIGNER)
    assert not again(SIGNER + "@testing")
    monkeypatch.setenv("FAKE_HELPER_DIGEST", DIGEST)
    assert not again(SIGNER + "@testing")


def test_image_during_a_job_is_refused(fake_env, run_until):
    flow, ctl = checked(fake_env, run_until)
    source = flow.source
    flow.start(FileDestination(str(fake_env / "x.iso")))
    ctl.details.clear()
    seen = notices(flow)
    ctl.open_image(IMAGE, SIGNER)
    assert seen == [Notice.IMAGE_BUSY] and flow.source is source and not ctl.details


def test_newer_check_replaces_an_older_one(fake_env, run_until, monkeypatch):
    monkeypatch.setenv("FAKE_HELPER_DELAY", "0.5")
    flow, ctl = loaded(fake_env, run_until)
    ctl.open_bootables("fake/known-os")
    ctl.open_image("quay.io/fake/own-os", SIGNER)
    ctl.open_image(IMAGE, SIGNER)
    run_until(lambda: flow.step is Step.DESTINATION)
    assert flow.source.image == IMAGE + ":latest"
    flow.back()
    ctl.open_image(IMAGE, SIGNER)
    ctl.open_bootables("fake/known-os")
    run_until(lambda: flow.step is Step.DESTINATION)
    assert flow.source.bootables == "fake/known-os" and not flow.source.image


def test_cancelled_check_selects_nothing(fake_env, run_until, monkeypatch):
    monkeypatch.setenv("FAKE_HELPER_DELAY", "0.3")
    flow, ctl = loaded(fake_env, run_until)
    seen = notices(flow)
    ctl.open_image(IMAGE, SIGNER)
    proc = ctl._bootables_check
    ctl.cancel_check()
    run_until(lambda: not proc.running)
    assert seen == [Notice.IMAGE_CHECKING] and flow.step is Step.CHOOSE and flow.source is None
