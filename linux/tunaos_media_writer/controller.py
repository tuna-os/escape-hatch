"""Runs helper subcommands and udisks2 calls and feeds the results into the
Flow. The window only calls the public methods here and renders Flow."""

from __future__ import annotations

import hashlib
import os
import shlex
import signal
from collections.abc import Callable
from dataclasses import dataclass

from gi.repository import Gio, GLib

from . import protocol, strings
from .catalog import Catalog
from .custom_image import full_reference, signer_repository, valid_image, valid_signer
from .flow import ARM, DriveDestination, FileDestination, Flow, Source, Stage, Step
from .helper import DEVICE_FD, HelperProcess
from .udisks import BlockInfo, UDisks

DRIVE_POLL_SECONDS = 2
_HOTPLUG_SETTLE_MS = 300
# Honoured by helpers built with `-tags testdevices` only (release helpers
# ignore it and never list loop devices); see tests/loop_e2e.py.
TEST_DEVICES_ENV = "TUNAOS_MEDIA_HELPER_TEST_DEVICES"


def test_device_paths() -> frozenset[str]:
    return frozenset(p for p in os.environ.get(TEST_DEVICES_ENV, "").split(",") if p)


@dataclass(frozen=True)
class DriveChoice:
    drive: protocol.Drive
    label: str
    summary: str = ""  # volume labels and what is on them; "" when unknown

    @property
    def size_bytes(self) -> int:
        return self.drive.size_bytes


def drive_label(drive: protocol.Drive, block: BlockInfo | None) -> str:
    if drive.name.strip():
        return drive.name.strip()
    if block is not None and block.display_name:
        return block.display_name
    return strings.DRIVE_FALLBACK_NAME


# Hidden by every file manager, so a user never put them there.
_SYSTEM_ITEMS = frozenset({"system volume information", "$recycle.bin", "lost+found"})


def top_level_items(mount_point: str) -> list[str] | None:
    """The names at the top of a mounted volume, folders first; None when
    it cannot be listed. Only names: no file is opened or read."""
    try:
        with os.scandir(mount_point) as entries:
            items = [(not entry.is_dir(follow_symlinks=False), entry.name.casefold(), entry.name)
                     for entry in entries
                     if not entry.name.startswith(".") and entry.name.casefold() not in _SYSTEM_ITEMS]
    except OSError:
        return None
    return [name for _is_file, _key, name in sorted(items)]


def drive_summary(labels, mount_points, list_items: Callable[[str], list[str] | None] = top_level_items) -> str:
    """What tells this stick apart: "KINGSTON — contains Photos 2019 and 1
    other item". "" when there is no label and nothing could be listed."""
    names = ", ".join(dict.fromkeys(label for label in labels if label))
    listed = [items for items in map(list_items, mount_points) if items is not None]
    items = [item for listing in listed for item in listing]
    if not listed:
        contents = ""
    elif not items:
        contents = strings.DRIVE_CONTAINS_NOTHING
    elif len(items) == 1:
        contents = strings.DRIVE_CONTAINS_ONE.format(first=items[0])
    else:
        contents = strings.drive_contains_more(items[0], len(items) - 1)
    if names and contents:
        return strings.DRIVE_SUMMARY.format(labels=names, contents=contents)
    return names or contents[:1].upper() + contents[1:]


def merge_drives(
    drives,
    lookup: Callable[[str], BlockInfo | None] | None,
    test_paths: frozenset[str] = frozenset(),
    list_items: Callable[[str], list[str] | None] = top_level_items,
) -> list[DriveChoice]:
    """The helper's safety-filtered list, cross-checked against udisks2.

    With udisks2 (lookup given) a drive is only offered when udisks2 knows
    its block device (that is how it gets opened) and does not flag it as a
    system device — except the file-backed test devices named in
    TEST_DEVICES_ENV, which udisks2 always flags as system (loop devices).

    Volume labels and mount points come from udisks2. Without it (test
    mode) the helper's mount points stand in, and their directory names for
    the labels: udisks2 names a mount directory after the volume label.
    """
    choices = []
    for drive in drives:
        if drive.system_disk:
            continue
        block = None
        if lookup is not None:
            block = lookup(drive.path)
            if block is None or (block.hint_system and drive.path not in test_paths):
                continue
        if block is not None:
            labels, mounts = block.labels, block.mount_points
        else:
            mounts = drive.mounted
            labels = tuple(os.path.basename(m.rstrip("/")) for m in mounts)
        summary = drive_summary(labels, mounts, list_items)
        choices.append(DriveChoice(drive, drive_label(drive, block), summary))
    return choices


class Controller:
    def __init__(
        self,
        flow: Flow,
        helper_argv: list[str],
        udisks: UDisks | None,
        work_dir: str,
        base_url: str | None = None,
    ) -> None:
        self.flow = flow
        self._helper_argv = helper_argv
        self._udisks = udisks
        self._work_dir = work_dir
        self._base_url = base_url
        self.drives: list[DriveChoice] = []
        self.details: list[str] = []
        self._drive_listeners: list[Callable[[list[DriveChoice]], None]] = []
        self._drives_proc: HelperProcess | None = None
        self._drives_dirty = False
        self._watching = False
        self._poll_id = 0
        self._settle_id = 0
        self._job: HelperProcess | None = None
        self._bootables_check: HelperProcess | None = None
        self._listings_proc: HelperProcess | None = None
        self._open_cancellable: Gio.Cancellable | None = None
        self._built: tuple[str, str] | None = None  # (source key, iso path) kept for "Try again"
        if udisks is not None:
            udisks.watch(self._hotplug)

    # -- plumbing ----------------------------------------------------
    def _spawn(self, args, on_event, on_exit, pass_fd=None) -> HelperProcess | None:
        proc = HelperProcess(self._helper_argv + args, on_event, on_exit, pass_fd)
        try:
            proc.start()
        except GLib.Error as exc:
            if pass_fd is not None:
                os.close(pass_fd)
            self.details.append(f"$ {shlex.join(self._helper_argv + args)}\n{exc.message}")
            self.flow.fail("usage", strings.ERROR_HELPER_MISSING)
            return None
        return proc

    def _fail_from(self, proc: HelperProcess, error: protocol.Error | None, code: int) -> None:
        self.details.extend(proc.log)
        if code == protocol.EXIT_CANCELLED or (error is not None and error.kind == "cancelled"):
            self.flow.fail("cancelled", "")
        elif error is not None:
            self.flow.fail_with(error)
        else:
            self.flow.fail("engine", strings.ERROR_HELPER_CRASHED)

    # -- step 1: catalog ---------------------------------------------
    def load_catalog(self) -> None:
        state: dict = {}

        def on_event(event):
            if isinstance(event, protocol.CatalogEvent):
                state["catalog"] = Catalog.from_event(event.data)
            elif isinstance(event, protocol.Error):
                state["error"] = event

        def on_exit(code):
            if code == protocol.EXIT_OK and "catalog" in state:
                self.flow.catalog_loaded(state["catalog"])
            else:
                self._fail_from(proc, state.get("error"), code)

        args = ["catalog"] + (["--base-url", self._base_url] if self._base_url else [])
        proc = self._spawn(args, on_event, on_exit)

    def load_listings(self) -> None:
        """The systems of Bootables for the list on step 1. A failure (no
        network, an older helper) gives an empty list, never an error page."""
        if self._listings_proc is not None and self._listings_proc.running:
            return
        state: dict = {}

        def on_event(event):
            state[type(event)] = event

        def on_exit(code):
            self.details.extend(proc.log)
            found = state.get(protocol.Listings)
            self.flow.listings_loaded(found.listings if code == protocol.EXIT_OK and found is not None else ())

        proc = HelperProcess(self._helper_argv + ["listings", "--all-platforms"], on_event, on_exit)
        try:
            proc.start()
        except GLib.Error as exc:
            self.details.append(exc.message)
            self.flow.listings_loaded(())
            return
        self._listings_proc = proc

    # -- a Bootables link --------------------------------------------
    def open_listing_link(self, listing: str) -> None:
        """A tunaos-media-writer://build?bootables=OWNER/ID link: open the
        system's page. A system that the list does not have (or no list at
        all) is checked at once, so that the helper says why it refuses it."""
        if self.flow.rules.write_off:
            self.flow.turned_off()
            return
        if self.flow.step is Step.PROGRESS:
            self.flow.link_busy()
            return
        self.cancel_check()
        self.flow.open_listing(listing, self.open_bootables)

    def check_listing(self, listing: str) -> None:
        """Continue on a system's page."""
        item = self.flow.listed
        if item is not None and item.listing == listing:
            self.open_bootables(listing, self.flow.listing_checking, self.flow.platform_of(item))

    def open_bootables(self, listing: str, checking: Callable[[], None] | None = None, platform: str = "") -> None:
        """A Bootables listing: the helper
        reads the listing from the signed Bootables catalog and checks the
        image signature (`check-image --bootables`). Only then does the flow
        show step 2. Nothing is built or written here; a refusal selects
        nothing. A newer link replaces a check that still runs.

        `platform` is the kind of computer picked on the system's page. A
        link that opens no page cannot ask: an ARM computer then gets a stick
        for an ARM computer, any other the helper's default."""
        if self.flow.rules.write_off:
            self.flow.turned_off()
            return
        if not platform and self.flow.rules.platform == ARM:
            platform = ARM

        def checked(state) -> Source | None:
            listed, signed = state.get(protocol.Bootables), state.get(protocol.Signature)
            if (listed is not None and signed is not None
                    and listed.listing == listing and signed.image == listed.image and signed.signed_by):
                return Source.from_bootables(listed, signed, platform)
            return None

        args = ["check-image", "--bootables", listing, *(["--platform", platform] if platform else [])]
        self._check_link(args, checked, checking)

    def open_system(self, system_id: str) -> None:
        """A tunaos-media-writer://build?system=ID link: the helper reads the
        system from the signed Bootables catalog. Then it goes on like a
        Bootables link."""
        if self.flow.rules.write_off:
            self.flow.turned_off()
            return
        if self.flow.rules.limited:
            self.flow.not_allowed()
            return

        def checked(state) -> Source | None:
            system = state.get(protocol.System)
            return Source.from_system(system) if system is not None and system.id == system_id else None

        self._check_link(["system", "--id", system_id], checked)

    # -- an image that the user typed ----------------------------------
    def open_image(self, image: str, signer: str) -> None:
        """An image and the GitHub repository (OWNER/NAME[@BRANCH]) that must
        have signed it, both typed by the user. The helper checks the
        signature (`check-image --image --signed-by`). Then it goes on like
        a Bootables link. A field with the wrong form never reaches the
        helper."""
        if self.flow.step is Step.PROGRESS:
            self.flow.image_busy()
            return
        if self.flow.rules.write_off:
            self.flow.turned_off()
            return
        if not valid_image(image):
            self.flow.image_refused(strings.IMAGE_FORM)
            return
        if not valid_signer(signer):
            self.flow.image_refused(strings.IMAGE_SIGNER_FORM)
            return
        if self.flow.rules.limited and not self.flow.rules.allows(full_reference(image)):
            self.flow.image_refused(strings.IMAGE_NOT_ALLOWED)
            return
        repository = signer_repository(signer)

        def checked(state) -> Source | None:
            signed = state.get(protocol.Signature)
            if (signed is not None and signed.method == "keyless" and signed.image == full_reference(image)
                    and signed.signed_by.casefold() == repository.casefold() and signed.platform_digest):
                return Source.from_image(signed, signer)
            return None

        self._check(["check-image", "--image", image, "--signed-by", signer], checked, self.flow.image_checking,
                    self.flow.image_refused, strings.IMAGE_CHECK_FAILED.format(signer=repository))

    def cancel_check(self) -> None:
        """Stop the running check of a link or a typed image, if there is
        one. Its answer then changes nothing."""
        if self._bootables_check is not None:
            self._bootables_check.signal(signal.SIGTERM)
            self._bootables_check = None
            self.flow.check_cancelled()

    def _check_link(self, args: list[str], checked: Callable[[dict], Source | None],
                    checking: Callable[[], None] | None = None) -> None:
        if self.flow.step is Step.PROGRESS:
            self.flow.link_busy()
            return
        self._check(args, checked, checking or self.flow.bootables_checking, self.flow.bootables_refused,
                    strings.LINK_BOOTABLES_FAILED)

    def _check(self, args: list[str], checked: Callable[[dict], Source | None], checking: Callable[[], None],
               refused: Callable[[str], None], fallback: str) -> None:
        """Run a check that selects a source when it passes. A newer check
        replaces one that still runs."""
        self.cancel_check()
        state: dict = {}

        def on_event(event):
            state[type(event)] = event

        def on_exit(code):
            if self._bootables_check is not proc:
                return  # cancelled, or a newer check replaced this one
            self._bootables_check = None
            self.details.extend(proc.log)
            source = checked(state) if code == protocol.EXIT_OK else None
            if source is not None:
                self.flow.open_bootables(source)
                return
            error = state.get(protocol.Error)
            refused(error.message if error is not None and error.message else fallback)

        proc = self._spawn(args, on_event, on_exit)
        self._bootables_check = proc
        if proc is not None:
            self.flow.check_started()
            checking()

    def load_systems(self, on_done: Callable[[tuple[protocol.System, ...] | None, str], None]) -> None:
        """The systems that are not bootc images, for the list on step 1:
        on_done gets them, or None and why there are none."""
        state: dict = {}

        def on_event(event):
            state[type(event)] = event

        def on_exit(code):
            self.details.extend(proc.log)
            found, error = state.get(protocol.Systems), state.get(protocol.Error)
            if code == protocol.EXIT_OK and found is not None:
                on_done(found.systems, "")
            else:
                on_done(None, error.message if error is not None and error.message else strings.ERROR_HELPER_CRASHED)

        proc = HelperProcess(self._helper_argv + ["systems"], on_event, on_exit)
        try:
            proc.start()
        except GLib.Error as exc:
            self.details.append(exc.message)
            on_done(None, strings.ERROR_HELPER_MISSING)

    # -- step 2: drives ----------------------------------------------
    def connect_drives(self, listener: Callable[[list[DriveChoice]], None]) -> None:
        self._drive_listeners.append(listener)

    def watch_drives(self, active: bool) -> None:
        """Refresh while the destination step is visible: on udisks2 hotplug
        signals, and every DRIVE_POLL_SECONDS as a fallback."""
        if active == self._watching:
            return
        self._watching = active
        if active:
            self.refresh_drives()
            self._poll_id = GLib.timeout_add_seconds(DRIVE_POLL_SECONDS, self._poll)
        elif self._poll_id:
            GLib.source_remove(self._poll_id)
            self._poll_id = 0

    def _poll(self) -> bool:
        self.refresh_drives()
        return GLib.SOURCE_CONTINUE

    def _hotplug(self) -> None:
        if self._watching and not self._settle_id:
            self._settle_id = GLib.timeout_add(_HOTPLUG_SETTLE_MS, self._settled)

    def _settled(self) -> bool:
        self._settle_id = 0
        self.refresh_drives()
        return GLib.SOURCE_REMOVE

    def refresh_drives(self) -> None:
        if self._drives_proc is not None and self._drives_proc.running:
            self._drives_dirty = True
            return
        state: dict = {}

        def on_event(event):
            if isinstance(event, protocol.Drives):
                state["drives"] = event.drives

        def on_exit(code):
            self._drives_proc = None
            if code == protocol.EXIT_OK and "drives" in state:
                lookup = self._udisks.block_for_device if self._udisks is not None else None
                drives = merge_drives(state["drives"], lookup, test_device_paths())
                if drives != self.drives:
                    self.drives = drives
                    for listener in list(self._drive_listeners):
                        listener(drives)
            else:
                self.details.extend(proc.log[-20:])
            if self._drives_dirty:
                self._drives_dirty = False
                self.refresh_drives()

        os.makedirs(self._work_dir, exist_ok=True)
        proc = HelperProcess(self._helper_argv + ["drives", "--exclude", self._work_dir], on_event, on_exit)
        try:
            proc.start()
        except GLib.Error as exc:
            self.details.append(exc.message)
            return
        self._drives_proc = proc

    # -- step 3: build, then write -----------------------------------
    def iso_path_for(self, source: Source) -> str:
        if source.cell:
            # One cache file per cell, so a second stick needs no download.
            name = hashlib.sha256(source.cell.encode()).hexdigest()[:16] + ".img"
            return os.path.join(self._work_dir, "cells", name)
        return os.path.join(self._work_dir, source.save_name)

    def start(self, destination: DriveDestination | FileDestination) -> None:
        self.details.clear()
        if not self.flow.start(destination):
            return
        source = self.flow.source
        if isinstance(destination, FileDestination):
            self._build(destination.path)
            return
        if self._built and self._built[0] == source.key and os.path.exists(self._built[1]):
            self.details.append(f"reusing {self._built[1]}")
            self.flow.build_done(protocol.Done(path=self._built[1]))
            self._prepare_write(self._built[1])
            return
        self.discard_build()
        iso_path = self.iso_path_for(source)
        os.makedirs(os.path.dirname(iso_path), exist_ok=True)
        self._build(iso_path)

    def _build(self, out: str) -> None:
        state: dict = {}

        def on_event(event):
            if isinstance(event, protocol.Progress):
                self.flow.on_progress(event)
            elif isinstance(event, protocol.Done):
                state["done"] = event
            elif isinstance(event, protocol.Error):
                state["error"] = event
            elif isinstance(event, protocol.Signature):
                state["signature"] = event

        def on_exit(code):
            self._job = None
            if self.flow.stage is Stage.CANCELLING:
                self._remove_uncached(out)
                self.details.extend(proc.log)
                self.flow.cancelled()
                return
            if code != protocol.EXIT_OK or "done" not in state:
                self._remove_uncached(out)
                self._fail_from(proc, state.get("error"), code)
                return
            self.details.extend(proc.log)
            done = state["done"]
            source = self.flow.source
            if source.cell and source.digest and done.manifest != source.digest:
                self._remove_uncached(out)
                self.flow.fail("verify-mismatch", strings.CELL_DIGEST_CHANGED)
                return
            signed = state.get("signature")
            if source.bootables and (signed is None or signed.signed_by != source.signed_by):
                # The Bootables catalog changed after the link was checked:
                # nothing signed by another repository than the one shown.
                self._remove_uncached(out)
                self.flow.fail("image-mismatch", strings.BOOTABLES_SIGNER_CHANGED.format(signer=source.signed_by))
                return
            rules = self.flow.rules
            if source.bootables and rules.limited and not rules.allows(signed.image):
                # The listing now names another image than the allowed one.
                self._remove_uncached(out)
                self.flow.fail("image-mismatch", strings.IMAGE_NOT_ALLOWED)
                return
            if source.image and (signed is None or signed.signed_by != source.signed_by
                                 or signed.platform_digest != source.platform_digest):
                # The tag moved after the check: this is not the image that
                # the user agreed to.
                self._remove_uncached(out)
                self.flow.fail("image-changed", strings.IMAGE_CHANGED)
                return
            if source.system is not None and not done.verified:
                self._remove_uncached(out)
                self.flow.fail("verify-mismatch", strings.SYSTEM_NOT_CHECKED.format(name=source.label))
                return
            if source.cell:
                self.details.append(strings.CELL_FETCHED.format(manifest=done.manifest or done.sha256))
            iso = done.path or out
            if self.flow.writes_drive:
                self._built = (source.key, iso)
            self.flow.build_done(done)
            if self.flow.writes_drive:
                self._prepare_write(iso)

        source = self.flow.source
        if source.cell:
            args = ["medium", "--cell", source.cell, "--out", out]
            if os.path.dirname(os.path.abspath(out)) == self._cells_dir():
                args.append("--resume")
        elif source.system is not None:
            args = ["system", "--id", source.system.id, "--out", out]
        else:
            args = ["build", *source.build_args(), "--out", out]
        proc = self._spawn(args, on_event, on_exit)
        self._job = proc

    def _prepare_write(self, iso: str) -> None:
        drive = self.flow.destination.drive
        if self._udisks is None:
            # No udisks2 (the --fake-helper test mode): the helper opens the
            # device itself, which it can only do outside the sandbox.
            self._write(iso, None)
            return
        block = self._udisks.block_for_device(drive.path)
        if block is None:
            self.flow.fail("device-changed", strings.ERROR_DRIVE_GONE)
            return
        self._open_cancellable = Gio.Cancellable()

        def opened(fd, failure):
            self._open_cancellable = None
            if self.flow.stage is Stage.CANCELLING or (failure and failure.kind == "cancelled"):
                if fd is not None:
                    os.close(fd)
                self.flow.cancelled()
                return
            if failure is not None:
                self.details.append(failure.detail)
                self.flow.fail(failure.kind, failure.message)
                return
            self._write(iso, fd)

        self._udisks.open_for_writing(block, self._open_cancellable, opened)

    def _write(self, iso: str, fd: int | None) -> None:
        state: dict = {}
        self.flow.write_started()

        def on_event(event):
            if isinstance(event, protocol.Progress):
                self.flow.on_progress(event)
            elif isinstance(event, protocol.Done):
                state["done"] = event
            elif isinstance(event, protocol.Error):
                state["error"] = event

        def on_exit(code):
            self._job = None
            self.details.extend(proc.log)
            if self.flow.stage is Stage.CANCELLING:
                self.flow.cancelled()
            elif code == protocol.EXIT_OK and "done" in state:
                self.flow.write_done(state["done"])
            else:
                self._fail_from(proc, state.get("error"), code)

        args = ["write", "--iso", iso, "--device", self.flow.destination.drive.id]
        if fd is not None:
            args += ["--fd", str(DEVICE_FD)]
        proc = self._spawn(args, on_event, on_exit, pass_fd=fd)
        self._job = proc

    def cancel(self) -> None:
        if self.flow.step is not Step.PROGRESS or self.flow.stage is Stage.CANCELLING:
            return
        self.flow.cancel()
        if self._job is not None:
            self._job.signal(signal.SIGTERM)
        elif self._open_cancellable is not None:
            self._open_cancellable.cancel()

    # -- cleanup -----------------------------------------------------
    @staticmethod
    def _remove(path: str) -> None:
        try:
            os.unlink(path)
        except FileNotFoundError:
            pass

    def _cells_dir(self) -> str:
        return os.path.abspath(os.path.join(self._work_dir, "cells"))

    def _remove_uncached(self, path: str) -> None:
        # Cell cache files persist for reuse across sticks and sessions;
        # the engine repairs partial ones with --resume.
        if os.path.dirname(os.path.abspath(path)) == self._cells_dir():
            return
        self._remove(path)

    def discard_build(self) -> None:
        if self._built is not None:
            self._remove_uncached(self._built[1])
            self._built = None

    def shutdown(self) -> None:
        self.watch_drives(False)
        if self._job is not None:
            self._job.signal(signal.SIGTERM)
        if self._bootables_check is not None:
            self._bootables_check.signal(signal.SIGTERM)
        if self._listings_proc is not None:
            self._listings_proc.signal(signal.SIGTERM)
        self.discard_build()
