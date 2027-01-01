"""Opt-in counts of the steps that people reach (docs/funnel.md). No GTK.

Off until the person says yes. A request names the step and nothing else,
and a failure is ignored: counting never gets in the way.
"""

from __future__ import annotations

import os
import threading
import urllib.request

from .flow import Flow, Stage, Step
from .migrate import MigrateFlow, MigrateStep

# The GoatCounter account that bootables.org counts into (its site/funnel.js).
ENDPOINT = "https://bootables.goatcounter.com/count"
# GoatCounter drops a User-Agent without a space and a slash, and the ones of
# HTTP libraries such as Python's own.
USER_AGENT = "Escape Hatch/app"
# The app_ prefix keeps these apart from the counts of the website.
EVENTS = (
    "app_open",
    "app_image_chosen",
    "app_download_started",
    "app_download_finished",
    "app_preflight_pass",
    "app_preflight_fail",
    "app_keep_chosen",
    "app_move_finished",
    "app_move_failed",
)
_TIMEOUT = 5


class Funnel:
    def __init__(self, path: str, endpoint: str = ENDPOINT) -> None:
        """path: the file of the person's choice. endpoint "": never send."""
        self._path = path
        self._endpoint = endpoint
        self._sent: set[str] = set()  # each step once per run
        self._threads: list[threading.Thread] = []
        try:
            with open(path, encoding="ascii") as fh:
                self.enabled = fh.read(16).strip() == "yes"
        except (OSError, ValueError):
            self.enabled = False

    @property
    def available(self) -> bool:
        return bool(self._endpoint)

    @property
    def should_ask(self) -> bool:
        """No choice is stored yet."""
        return self.available and not os.path.lexists(self._path)

    def set_enabled(self, enabled: bool) -> None:
        self.enabled = enabled
        try:
            os.makedirs(os.path.dirname(self._path), exist_ok=True)
            with open(self._path, "w", encoding="ascii") as fh:
                fh.write("yes\n" if enabled else "no\n")
        except OSError:
            if not enabled:
                try:
                    os.remove(self._path)  # an old "yes" must not stay
                except OSError:
                    pass

    def send(self, name: str) -> None:
        if not (self.enabled and self.available) or name not in EVENTS or name in self._sent:
            return
        self._sent.add(name)
        thread = threading.Thread(target=self._request, args=(name,), daemon=True)
        self._threads.append(thread)
        thread.start()

    def _request(self, name: str) -> None:
        if not self.enabled:
            return
        try:
            request = urllib.request.Request(f"{self._endpoint}?p=funnel/{name}&e=true",
                                             headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(request, timeout=_TIMEOUT):
                pass
        except Exception:  # noqa: BLE001 - no queue and no retry
            pass

    def wait(self) -> None:
        """For tests: until the requests so far have ended."""
        for thread in self._threads:
            thread.join(_TIMEOUT + 1)


def watch(funnel: Funnel, flow: Flow, migrate: MigrateFlow) -> None:
    """Count the steps that the two flows reach. Only a change counts: a step
    that was reached before the person said yes is not sent later."""
    chosen = None
    downloading = False
    moved_to = migrate.step

    def written(flow: Flow) -> None:
        nonlocal chosen, downloading
        if flow.step is Step.CHOOSE:
            chosen = None
        elif flow.source != chosen:
            chosen = flow.source
            if flow.step is Step.DESTINATION:
                funnel.send("app_image_chosen")
        if downloading:
            after = flow.step is Step.PROGRESS and flow.stage not in (Stage.DOWNLOADING, Stage.CANCELLING)
            if after or flow.step is Step.DONE:
                funnel.send("app_download_finished")
            downloading = flow.step is Step.PROGRESS and not after
        elif flow.step is Step.PROGRESS and flow.stage is Stage.DOWNLOADING:
            downloading = True
            funnel.send("app_download_started")

    def moved(migrate: MigrateFlow) -> None:
        nonlocal moved_to
        before, moved_to = moved_to, migrate.step
        if before is moved_to:
            return
        if moved_to is MigrateStep.CHECKING:
            funnel.send("app_image_chosen")
        elif moved_to is MigrateStep.REVIEW and before is MigrateStep.CHECKING:
            passed = (not migrate.refused and migrate.scan is not None and migrate.scan.compatible is True
                      and migrate.plan is not None and migrate.plan.ok)
            funnel.send("app_preflight_pass" if passed else "app_preflight_fail")
        elif moved_to is MigrateStep.RUNNING:
            funnel.send("app_keep_chosen")  # every move of this app keeps the old system
        elif moved_to is MigrateStep.DONE:
            funnel.send("app_move_finished")
        elif moved_to is MigrateStep.FAILED:
            funnel.send("app_move_failed")

    flow.connect(written)
    migrate.connect(moved)
