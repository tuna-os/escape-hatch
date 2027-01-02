"""Runs the host commands of "Move this computer to a new system" and feeds the
results into MigrateFlow. The window only calls the public methods here.

- probe: `bootc status --json`, unprivileged first; bootc needs root on a
  booted bootc system, so a failure is retried through pkexec. A host
  without bootc fails both without a password prompt. A host with no booted
  deployment then asks `bootc-rebase rebase --target-image IMAGE
  --plan-json` (unprivileged, offline) whether it is a package host.
  The NVIDIA graphics cards come from /sys, without a command.
- check: `bootc-rebase scan --json IMAGE` (a package host: `rebase
  --target-image IMAGE --dry-run`, its readiness report) and `bootc-rebase
  rebase --target-image IMAGE --plan`, unprivileged, side by side. A bootc
  host also runs `bootc-rebase preflight --json`; the review waits for it.
- migrate: `pkexec bootc-rebase rebase --target-image IMAGE`, output
  streamed line by line, with the flags that the review settled
  (MigrateFlow.move_flags).
- The plan and the move name the backend of the picked system
  (`--target-backend`). The tool cannot tell it from the image: without the
  flag it turns every bootc host into a composefs one.
- listings: `tunaos-media-helper moves` (the app's own helper, not a host
  command), beside the probe. It gives the Bootables name, look and Preview
  mark of the offers; without it the list is as bundled.
- drop state: after a failed move on a package host, `bootc-rebase rebase
  --target-image IMAGE --drop-state --dry-run` (unprivileged) lists what a
  retry removes. Once the person typed the phrase in the app's dialog, the
  move runs again through pkexec with `--drop-state`, and the phrase goes to
  the tool's stdin: the one run that does not read /dev/null.
- reboot: `systemctl reboot`.
- way back: on a booted bootc system, `bootc-rebase status` (unprivileged:
  it reads report files) says whether a package host switched to it and
  left a "Previous system". Going back runs `pkexec bootc-rebase undo
  --reboot`, which makes that entry the default and restarts. Removing it
  first runs `pkexec bootc-rebase commit --plan-json` and shows that plan,
  then runs `pkexec bootc-rebase commit --apply --yes`. After a change from
  ostree to composefs, going back runs `rollback --reboot` instead. After
  a move from ostree to ostree, the previous deployment of `bootc status
  --json` is the way back: going back runs `pkexec bootc rollback`, which
  makes it the next start, and then `systemctl reboot`.
  `bootc-rebase status` also shows a move that has not started yet, on a
  bootc host and on a package host. When it fails, or reports unfinished
  work on stderr, the app does not promise that the old system starts.
"""

from __future__ import annotations

import signal
from typing import Callable

from gi.repository import GLib

from . import protocol, strings
from .helper import HelperProcess, LineProcess
from .host import PKEXEC_DISMISSED, PKEXEC_NOT_AUTHORIZED, Host
from .migrate import (
    BOOTC_ROLLBACK,
    CATALOG_PATH,
    Failure,
    HostKind,
    MigrateFlow,
    MigrateStep,
    DROP_STATE_CONFIRMATION,
    DropStatePlan,
    Offer,
    PlanResult,
    RemovalPlan,
    ScanResult,
    booted_composefs,
    booted_image,
    drop_state_confirmed,
    failure_reason,
    last_line,
    load_offers,
    nvidia_gpus,
    package_source,
    parse_bootc_way_back,
    parse_drop_state_plan,
    parse_host_report,
    parse_package_readiness,
    parse_removal_plan,
    parse_scan,
    parse_way_back,
    plan_implemented,
    plan_route,
    reports_move_not_started,
    reports_unfinished_work,
    scan_progress,
    stages_another_system,
)


# `bootc-rebase undo` refuses with these before it changes anything; the texts
# come from `run_undo` in bootc-migrate-core/src/package_rollback.rs.
UNDO_ENTRY_REFUSALS = ("package rollback entry is missing", "the previous system cannot start")

# `bootc-rebase rollback` refuses with these before it changes the boot order;
# the texts come from `verify_rollback_prerequisites`, `device_has_ostree_entry`
# and `run_rollback` in bootc-migrate-core/src/migration/rollback.rs.
ROLLBACK_ENTRY_REFUSALS = (
    "No OSTree boot entry",
    "cannot read the old system's /boot partition",
    "the firmware did not keep the new Fedora boot entry",
)
ROLLBACK_REMOVED_REFUSALS = ("/sysroot/ostree not found",)
ROLLBACK_NEEDS_UEFI_REFUSALS = ("rollback requires",)
ROLLBACK_ALREADY_OLD_REFUSALS = ("already booted on OSTree",)


def _mentions(stderr: list[str], texts: tuple[str, ...]) -> bool:
    return any(text in line for line in stderr for text in texts)


def _denied(code: int, stderr: list[str]) -> bool:
    """pkexec refused: the password dialog was dismissed, or the user may
    not authenticate (127 is also pkexec's "program not found")."""
    return code == PKEXEC_DISMISSED or (
        code == PKEXEC_NOT_AUTHORIZED and any("Not authorized" in line for line in stderr))


class MigrateController:
    def __init__(self, flow: MigrateFlow, host: Host, catalog_path: str = CATALOG_PATH,
                 helper_argv: list[str] | None = None) -> None:
        self.flow = flow
        self.host = host
        self._catalog_path = catalog_path
        self._helper_argv = helper_argv
        self._listings: HelperProcess | None = None
        self._listed = False  # `moves` answered
        self.details: list[str] = []
        self._probed = False
        self._checks: list[LineProcess] = []
        self._check_generation = 0
        self._job: LineProcess | None = None
        self.planning_drop_state = False

    # -- plumbing ----------------------------------------------------
    def _run(self, argv: list[str], on_exit: Callable[[int, list[str], list[str]], None],
             on_progress: Callable[[int], None] | None = None) -> LineProcess | None:
        """Start argv; on_exit(code, stdout lines, stderr lines).
        on_progress(percent) runs for each scan progress line. Returns None
        (and logs why) when it could not be started."""
        out: list[str] = []
        err: list[str] = []

        def on_line(stream: str, line: str) -> None:
            percent = scan_progress(line) if stream == "stderr" else None
            if percent is None:
                (out if stream == "stdout" else err).append(line)
            elif on_progress is not None:
                on_progress(percent)

        def exited(code: int) -> None:
            self.details.extend(proc.log)
            on_exit(code, out, err)

        proc = LineProcess(argv, exited, on_line, null_stdin=True)
        try:
            proc.start()
        except GLib.Error as exc:
            self.details.append(f"$ {' '.join(argv)}\n{exc.message}")
            return None
        return proc

    def _rebase(self, *args: str) -> list[str]:
        return [self.host.rebase_binary(), *args]

    def _target(self, offer: Offer) -> tuple[str, ...]:
        """`rebase` with the image of this offer and the backend it needs."""
        backend = ("--target-backend", offer.backend) if offer.backend else ()
        return ("rebase", "--target-image", self.flow.effective_image_ref(offer), *backend)

    # -- link --------------------------------------------------------
    def open_link(self, image: str, switch: str) -> None:
        """A migrate link: leave the pages of another system, so that the
        list shows with the linked system marked."""
        while self.flow.step in (MigrateStep.CHECKING, MigrateStep.REVIEW, MigrateStep.CONFIRM, MigrateStep.FAILED):
            self.back()
        self.flow.set_link(image, switch)

    # -- probe -------------------------------------------------------
    def enter(self) -> None:
        """The Migrate mode was opened: probe the host once."""
        if not self._probed:
            self.probe()

    def probe(self) -> None:
        if self.flow.rules.migrate_off or self.flow.busy or self.flow.planning_removal:
            return
        self._probed = True
        self._fetch_listings()
        self.flow.probe_started()
        self._status(privileged=False)

    def find_way_back(self) -> None:
        """The opening page: is there an old system to go back to? Asks
        `bootc-rebase status` without a password and ignores any failure. No
        `bootc status` and no pkexec, so opening the app never prompts. Call it
        only once the policy allows a move."""
        if self._probed or self.flow.rules.migrate_off or self._way_back_blocked():
            return

        def on_exit(code: int, out: list[str], _err: list[str]) -> None:
            if code == 0 and not self._probed and not self.flow.rules.migrate_off and not self._way_back_blocked():
                self.flow.way_back_found(parse_way_back("\n".join(out)))

        self._run(self.host.argv(self._rebase("status")), on_exit)

    def _way_back_blocked(self) -> bool:
        return self.flow.probing or self.flow.busy or self.flow.planning_removal

    # -- listings ----------------------------------------------------
    @property
    def fetching_listings(self) -> bool:
        return self._listings is not None and self._listings.running

    def _fetch_listings(self) -> None:
        """Ask the helper for the Bootables listings; nothing waits for it.
        A failure leaves a line in the details, and the next probe asks again."""
        if self._helper_argv is None or self._listed or self.fetching_listings:
            return
        events: list[protocol.Moves] = []
        errors: list[protocol.Error] = []

        def on_event(event: protocol.Event) -> None:
            if isinstance(event, protocol.Moves):
                events.append(event)
            elif isinstance(event, protocol.Error):
                errors.append(event)

        def on_exit(code: int) -> None:
            if code == 0 and events:
                self._listed = True
                self.flow.set_listed(events[-1].listed)
            else:
                why = f": {errors[-1].kind}: {errors[-1].message}" if errors else ""
                self.details.append(f"moves: no listings from the helper (exit {code}){why}")

        proc = HelperProcess(self._helper_argv + ["moves"], on_event, on_exit)
        try:
            proc.start()
        except GLib.Error as exc:
            self.details.append(f"moves: {exc.message}")
            return
        self._listings = proc

    def _status(self, privileged: bool) -> None:
        def on_exit(code: int, out: list[str], err: list[str]) -> None:
            if code == 0:
                if stages_another_system("\n".join(out)):
                    self.flow.another_system_staged()
                booted = booted_image("\n".join(out))
                if booted is None:
                    self._probe_package()
                else:
                    self._probe_way_back(booted, booted_composefs("\n".join(out)), "\n".join(out))
            elif not privileged:
                self._status(privileged=True)
            elif _denied(code, err):
                self._finish_probe(None, denied=True)
            else:
                self._probe_package()

        proc = self._run(self.host.argv(["bootc", "status", "--json"], privileged), on_exit)
        if proc is None:
            if privileged:
                self._probe_package()
            else:
                self._status(privileged=True)

    def _load_offers(self) -> list[Offer]:
        try:
            return load_offers(self._catalog_path)
        except (OSError, ValueError) as exc:
            self.details.append(f"{self._catalog_path}: {exc}")
            return []

    def _probe_package(self) -> None:
        """No booted bootc deployment: ask bootc-rebase whether this is a
        package host. The route check is local; the image only names the
        target backend, so any ostree offer does."""
        offers = self._load_offers()
        probe = next((offer for offer in offers if offer.backend == "ostree"), None)
        if probe is None:
            self._finish_probe(None)
            return

        def on_exit(code: int, out: list[str], _err: list[str]) -> None:
            if code == 0 and package_source("\n".join(out)):
                self._probe_package_status(offers)
            else:
                self._finish_probe(None)

        if self._run(self.host.argv(self._rebase("rebase", "--target-image", probe.image_ref, "--plan-json")),
                     on_exit) is None:
            self._finish_probe(None)

    def _probe_package_status(self, offers: list[Offer]) -> None:
        """A package host: did a move install a system that does not run yet?"""

        def finish() -> None:
            self.flow.probed(None, offers, package_host=True, nvidia_gpus=self._nvidia_gpus())

        def on_exit(code: int, out: list[str], err: list[str]) -> None:
            self._check_status(code, err, HostKind.PACKAGE)
            if code == 0 and reports_move_not_started("\n".join(out), composefs=False, package_host=True):
                self.flow.another_system_staged()
            finish()

        if self._run(self.host.argv(self._rebase("status")), on_exit) is None:
            self.flow.another_system_staged()
            finish()

    def _probe_way_back(self, booted: str, composefs: bool, bootc_status: str) -> None:
        """A booted bootc system: did a move keep the old system beside it?
        Any failure means no way back is offered. bootc_status is the
        `bootc status --json` that found the booted system: when
        bootc-rebase knows of no way back, its previous deployment may be one,
        after a move from ostree to ostree."""

        def on_exit(code: int, out: list[str], err: list[str]) -> None:
            self._check_status(code, err, HostKind.BOOTC)
            status = "\n".join(out) if code == 0 else ""
            if reports_move_not_started(status, composefs=composefs, package_host=False):
                self.flow.another_system_staged()
            offers = self._load_offers()
            way_back = parse_way_back(status)
            if way_back is None and code == 0 and not composefs and not self.flow.unfinished:
                way_back = parse_bootc_way_back(bootc_status, offers)
            self._finish_probe(booted, way_back=way_back, offers=offers)

        if self._run(self.host.argv(self._rebase("status")), on_exit) is None:
            self.flow.another_system_staged()
            self._finish_probe(booted)

    def _check_status(self, code: int, stderr: list[str], host: HostKind) -> None:
        """A failed `status` leaves the state unknown. One that answers can
        still report unfinished work, on stderr."""
        if code != 0 or any(reports_unfinished_work(line, host) for line in stderr):
            self.flow.another_system_staged()

    def _finish_probe(self, booted: str | None, denied: bool = False, way_back=None,
                      offers: list[Offer] | None = None) -> None:
        if offers is None:
            offers = self._load_offers() if booted is not None else []
        self.flow.probed(booted, offers, permission_denied=denied, way_back=way_back,
                         nvidia_gpus=self._nvidia_gpus())

    def _nvidia_gpus(self) -> tuple[int, ...]:
        return nvidia_gpus(self.host.pci_devices)

    # -- check -------------------------------------------------------
    def select(self, offer: Offer) -> None:
        if self.flow.busy or self.flow.planning_removal:
            return
        if not self.flow.select(offer):
            return
        self._check_generation += 1
        generation = self._check_generation

        def current() -> bool:
            return generation == self._check_generation and self.flow.step is MigrateStep.CHECKING

        package = self.flow.host_kind is HostKind.PACKAGE

        def scanned(code: int, out: list[str], err: list[str]) -> None:
            if not current():
                return
            # The dry run prints its decision before the install's own dry
            # run, which may still stop without root; the decision counts.
            if package:
                result = parse_package_readiness("\n".join(out))
            else:
                result = parse_scan("\n".join(out)) if code == 0 else ScanResult(None)
            if result.compatible is None:
                result = ScanResult(None, error=last_line(err) or strings.MIGRATE_CHECK_FAILED)
            self.flow.scanned(result)

        def planned(code: int, out: list[str], err: list[str]) -> None:
            if not current():
                return
            text = "\n".join(out).strip()
            if code != 0:
                self.flow.planned(PlanResult(text, False, strings.MIGRATE_CHECK_FAILED, last_line(err)))
            elif not plan_implemented(text):
                self.flow.planned(PlanResult(text, False, strings.MIGRATE_ROUTE_NOT_READY))
            else:
                self.flow.planned(PlanResult(text, True, route=plan_route(text)))

        def preflighted(code: int, out: list[str], err: list[str]) -> None:
            if not current():
                return
            report = parse_host_report("\n".join(out)) if code == 0 else None
            error = "" if report else f"preflight (exit {code}): {last_line(err) or last_line(out)}"
            self.flow.preflighted(report, error)

        def progressed(percent: int) -> None:
            if current():
                self.flow.scan_progressed(percent)

        self._checks = []
        check = ((*self._target(offer), "--dry-run", *self.flow.move_flags) if package
                 else ("scan", "--json", self.flow.effective_image_ref(offer)))
        commands = [(check, scanned), ((*self._target(offer), "--plan"), planned)]
        if not package:
            self.flow.preflight_started()
            commands.append((("preflight", "--json"), preflighted))
        for args, done in commands:
            proc = self._run(self.host.argv(self._rebase(*args)), done, progressed)
            if proc is None:
                if not current():
                    return
                if done is scanned:
                    self.flow.scanned(ScanResult(None, error=strings.ERROR_HELPER_MISSING))
                elif done is planned:
                    self.flow.planned(PlanResult("", False, strings.ERROR_HELPER_MISSING))
                else:
                    self.flow.preflighted(None, strings.ERROR_HELPER_MISSING)
            else:
                self._checks.append(proc)

    def _stop_checks(self) -> None:
        self._check_generation += 1
        for proc in self._checks:
            proc.signal(signal.SIGTERM)
        self._checks = []

    def back(self) -> None:
        if self.flow.step in (MigrateStep.CHECKING, MigrateStep.REVIEW):
            self._stop_checks()
        self.flow.back()

    def retry(self) -> None:
        """After a failed move: check the same system again, then review."""
        offer = self.flow.selected
        self.flow.back()
        self.select(offer)

    # -- migrate -----------------------------------------------------
    def start(self, confirmation: str) -> None:
        if not self.flow.start(confirmation):
            return
        self._run_move(())

    def plan_drop_state(self, done: Callable[[DropStatePlan | None, str], None]) -> None:
        """Ask what removing the failed attempt would delete, without a
        password. done(plan, "") when there is something to remove, else
        done(None, why not)."""
        if not self.flow.can_drop_state or self.planning_drop_state:
            return
        self.planning_drop_state = True

        def answer(plan: DropStatePlan | None, problem: str) -> None:
            self.planning_drop_state = False
            done(plan, problem)

        def on_exit(_code: int, out: list[str], _err: list[str]) -> None:
            # The plan comes first; the dry run after it may still stop, and a
            # refusal exits non-zero. Only what it printed counts.
            plan = parse_drop_state_plan("\n".join(out))
            if plan is None:
                answer(None, strings.MIGRATE_DROP_STATE_UNREADABLE)
            elif plan.refusal is not None:
                answer(None, strings.MIGRATE_DROP_STATE_REFUSED.format(why=plan.refusal))
            elif not plan.paths:
                answer(None, strings.MIGRATE_DROP_STATE_NOTHING)
            else:
                answer(plan, "")

        args = (*self._target(self.flow.selected), "--drop-state", "--dry-run")
        if self._run(self.host.argv(self._rebase(*args)), on_exit) is None:  # _run logged why
            answer(None, strings.MIGRATE_DROP_STATE_REFUSED.format(why=self.details[-1]))

    def drop_state_and_retry(self, typed: str) -> None:
        """Run the move again with the leftover target state removed. Only
        after the person typed the phrase; the tool reads it from stdin and
        removes nothing without it."""
        if not (self.flow.can_drop_state and drop_state_confirmed(typed)):
            return
        self.flow.restart_dropping_state()
        self._run_move(("--drop-state",), stdin_text=DROP_STATE_CONFIRMATION + "\n")

    def _run_move(self, extra: tuple[str, ...], stdin_text: str | None = None) -> None:
        offer = self.flow.selected
        stderr: list[str] = []

        def on_line(stream: str, line: str) -> None:
            if stream == "stderr":
                stderr.append(line)
            self.flow.output(line)

        def on_exit(code: int) -> None:
            self._job = None
            self.details.extend(proc.log)
            if code == 0:
                self.flow.finished(True)
            elif code == PKEXEC_DISMISSED:
                self.flow.finished(False, last_line(stderr), Failure.PERMISSION)
            else:
                self.flow.finished(False, failure_reason(stderr))

        argv = self.host.argv(self._rebase(*self._target(offer), *self.flow.move_flags, *extra), privileged=True)
        proc = LineProcess(argv, on_exit, on_line, null_stdin=stdin_text is None, stdin_text=stdin_text)
        try:
            proc.start()
        except GLib.Error as exc:
            self.details.append(f"$ {' '.join(argv)}\n{exc.message}")
            self.flow.finished(False, exc.message, Failure.INCOMPLETE)
            return
        self._job = proc

    # -- way back ----------------------------------------------------
    def go_back(self) -> None:
        """Make the previous system the default and restart into it."""
        self.flow.go_back_started()
        way_back = self.flow.way_back_to
        if way_back.command == BOOTC_ROLLBACK:
            self._bootc_rollback(way_back.name)
            return
        failed = strings.MIGRATE_GO_BACK_FAILED if way_back.command == "undo" else strings.MIGRATE_ROLLBACK_FAILED

        def on_exit(code: int, _out: list[str], err: list[str]) -> None:
            if code == 0:
                self.flow.go_back_finished()  # the computer is restarting
                return
            if _denied(code, err):
                self.flow.go_back_failed(strings.MIGRATE_GO_BACK_PERMISSION, changed=False)
            elif way_back.command == "undo" and _mentions(err, UNDO_ENTRY_REFUSALS):
                self.flow.go_back_failed(strings.MIGRATE_GO_BACK_ENTRY_MISSING, changed=False)
            elif way_back.command == "rollback" and _mentions(err, ROLLBACK_ENTRY_REFUSALS):
                self.flow.go_back_failed(strings.MIGRATE_GO_BACK_ENTRY_MISSING, changed=False)
            elif way_back.command == "rollback" and _mentions(err, ROLLBACK_REMOVED_REFUSALS):
                self.flow.go_back_failed(strings.MIGRATE_GO_BACK_ALREADY_REMOVED, changed=False)
            elif way_back.command == "rollback" and _mentions(err, ROLLBACK_NEEDS_UEFI_REFUSALS):
                self.flow.go_back_failed(strings.MIGRATE_GO_BACK_NEEDS_UEFI, changed=False)
            elif way_back.command == "rollback" and _mentions(err, ROLLBACK_ALREADY_OLD_REFUSALS):
                self.flow.go_back_failed(strings.MIGRATE_GO_BACK_ALREADY_OLD, changed=False)
            else:
                self.flow.go_back_failed(failed)

        if self._run(self.host.argv(self._rebase(way_back.command, "--reboot"), privileged=True), on_exit) is None:
            self.flow.go_back_failed(failed, changed=False)

    def _bootc_rollback(self, name: str) -> None:
        """`bootc rollback` makes the previous deployment the next start and
        changes nothing else. Then the computer restarts, in a second step,
        so that a failure says which system starts next."""

        def restarted(code: int, _out: list[str], _err: list[str]) -> None:
            if code == 0:
                self.flow.go_back_finished()  # the computer is restarting
            else:
                self._rollback_not_restarted(name)

        def on_exit(code: int, _out: list[str], err: list[str]) -> None:
            if code == 0:
                if self._run(self.host.argv(["systemctl", "reboot"]), restarted) is None:
                    self._rollback_not_restarted(name)
            elif _denied(code, err):
                self.flow.go_back_failed(strings.MIGRATE_GO_BACK_PERMISSION, changed=False)
            else:
                self.flow.go_back_failed(strings.MIGRATE_BOOTC_ROLLBACK_FAILED, changed=False)

        if self._run(self.host.argv(["bootc", "rollback"], privileged=True), on_exit) is None:
            self.flow.go_back_failed(strings.MIGRATE_BOOTC_ROLLBACK_FAILED, changed=False)

    def _rollback_not_restarted(self, name: str) -> None:
        """The previous system is set to start next, and the restart did not run."""
        self.flow.go_back_not_restarted(strings.MIGRATE_BOOTC_ROLLBACK_NOT_RESTARTED.format(
            name=name or strings.MIGRATE_PREVIOUS_SYSTEM_PLAIN))

    def plan_removal(self, done: Callable[[RemovalPlan | None, str], None]) -> None:
        """Ask what removing the previous system would delete.
        done(plan, "") or done(None, why not); not called when the password
        prompt was refused."""
        self.flow.removal_plan_started()

        def answer(plan: RemovalPlan | None, problem: str) -> None:
            self.flow.removal_planned(plan)
            done(plan, problem)

        def on_exit(code: int, out: list[str], err: list[str]) -> None:
            # A refused plan exits non-zero and still prints the plan.
            plan = parse_removal_plan("\n".join(out))
            if plan is not None and plan.refusal is not None:
                answer(None, strings.MIGRATE_REMOVE_REFUSED.format(why=plan.refusal))
            elif plan is not None and code == 0:
                answer(plan, "")
            elif _denied(code, err):
                self.flow.removal_planned(None)
                self.flow.notify(strings.MIGRATE_REMOVE_PERMISSION)
            # 2 is a usage error: a tool that does not know the flag.
            elif code not in (0, 2) and (why := failure_reason(err)):
                answer(None, strings.MIGRATE_REMOVE_REFUSED.format(why=why))
            else:
                answer(None, strings.MIGRATE_REMOVE_PLAN_UNREADABLE)

        argv = self.host.argv(self._rebase("commit", "--plan-json"), privileged=True)
        if self._run(argv, on_exit) is None:  # _run logged why
            answer(None, strings.MIGRATE_REMOVE_REFUSED.format(why=self.details[-1]))

    def remove_previous(self, loss_accepted: bool, backup_answered: bool) -> None:
        """Delete the previous system for good. Only after a plan that was
        not refused, and both answers of the person."""
        if self.flow.removal_plan is None or not (loss_accepted and backup_answered):
            return
        self.flow.remove_started()
        self.flow.removal_plan = None

        def on_exit(code: int, _out: list[str], err: list[str]) -> None:
            if code == 0:
                self.flow.remove_finished(True, strings.MIGRATE_REMOVE_DONE)
            elif _denied(code, err):
                self.flow.remove_finished(False, strings.MIGRATE_REMOVE_PERMISSION, changed=False)
            else:
                self.flow.remove_finished(False, strings.MIGRATE_REMOVE_FAILED)

        argv = self.host.argv(self._rebase("commit", "--apply", "--yes"), privileged=True)
        if self._run(argv, on_exit) is None:
            self.flow.remove_finished(False, strings.MIGRATE_REMOVE_FAILED, changed=False)

    def reboot(self) -> None:
        def on_exit(code: int, _out: list[str], _err: list[str]) -> None:
            if code != 0:
                self.flow.notify(strings.MIGRATE_REBOOT_FAILED)

        if self._run(self.host.argv(["systemctl", "reboot"]), on_exit) is None:
            self.flow.notify(strings.MIGRATE_REBOOT_FAILED)

    def shutdown(self) -> None:
        # Only the read-only commands: a running migration is not interrupted.
        self._stop_checks()
        if self._listings is not None:
            self._listings.signal(signal.SIGTERM)
