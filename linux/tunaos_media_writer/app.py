"""Application entry point."""

from __future__ import annotations

import os
import sys
import threading
from collections.abc import Callable

from gi.repository import Gio, GLib

from . import APP_ID, VERSION, funnel, launch, strings, try_vm_controller
from .controller import Controller
from .flow import Flow
from .helper import HelperMissing, find_helper
from .host import Host
from .migrate import MigrateFlow
from .migrate_controller import MigrateController
from .modes import Modes
from .policy import Policy, load
from .router import Router
from .rules import Rules
from .udisks import UDisks
from .window import Adw, MainWindow, about, install_css


def work_dir() -> str:
    """Where the ISO for a USB write is built; inside the Flatpak this is
    ~/.var/app/org.tunaos.MediaWriter/cache."""
    return os.path.join(GLib.get_user_cache_dir(), "tunaos-media-writer")


class Application(Adw.Application):
    def __init__(self, load_policy: Callable[[], Policy] = load, counts: funnel.Funnel | None = None,
                 try_vm_enabled: bool = False) -> None:
        """load_policy: tests pass their own, to never read the host's /etc.
        counts: tests pass their own, with a local endpoint.
        try_vm_enabled: the opt-in "Try first" window; TUNAOS_TRY_VM=1 turns it on too."""
        # Unique (the GApplication default): launching again while the app
        # runs, e.g. a second link from the browser, forwards that command
        # line to the running instance's do_command_line.
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE)
        GLib.set_application_name(strings.APP_NAME)
        self.add_main_option(
            "fake-helper", 0, GLib.OptionFlags.NONE, GLib.OptionArg.FILENAME,
            "Test mode: run this executable instead of tunaos-media-helper and skip udisks2", "PATH",
        )
        self.add_main_option(
            "base-url", 0, GLib.OptionFlags.NONE, GLib.OptionArg.STRING,
            "Catalog base URL passed to the helper (default: the helper's)", "URL",
        )
        self.add_main_option(
            "target", 0, GLib.OptionFlags.NONE, GLib.OptionArg.STRING,
            "Open on this catalog target, e.g. yellowfin:gnome:linux/amd64", "ID",
        )
        self.add_main_option(
            "migrate", 0, GLib.OptionFlags.NONE, GLib.OptionArg.STRING,
            "Move this computer to this system, e.g. ohio or ghcr.io/tuna-os/ohio:stable", "IMAGE",
        )
        self.add_main_option(
            GLib.OPTION_REMAINING, 0, GLib.OptionFlags.NONE, GLib.OptionArg.STRING_ARRAY,
            "", f"[{launch.SCHEME}://{launch.ACTION}?target=ID | "
                f"{launch.SCHEME}://{launch.ACTION}?bootables=OWNER/ID | "
                f"{launch.SCHEME}://{launch.ACTION}?system=ID | "
                f"{launch.SCHEME}://{launch.MIGRATE_ACTION}?image=ID]",
        )
        self._load_policy = load_policy
        self.counts = counts
        self.try_vm_enabled = try_vm_enabled or try_vm_controller.enabled_by_environment()
        self.router: Router | None = None
        self.fake_helper: str | None = None
        self.base_url: str | None = None
        self.flow: Flow | None = None
        self.window: MainWindow | None = None
        self.controller: Controller | None = None
        self.modes: Modes | None = None
        self.migrate_flow: MigrateFlow | None = None
        self.migrate_controller: MigrateController | None = None

    def do_handle_local_options(self, options: GLib.VariantDict) -> int:
        fake = options.lookup_value("fake-helper", None)
        if fake is not None:
            self.fake_helper = os.path.abspath(fake.get_bytestring().decode())
        base = options.lookup_value("base-url", None)
        if base is not None:
            self.base_url = base.get_string()
        return -1

    def do_command_line(self, command_line: Gio.ApplicationCommandLine) -> int:
        options = command_line.get_options_dict()
        self.activate()
        target = options.lookup_value("target", None)
        if target is not None:
            self.router.open_target(target.get_string())
        migrate = options.lookup_value("migrate", None)
        if migrate is not None:
            self.router.open_migrate(migrate.get_string())
        uris = options.lookup_value(GLib.OPTION_REMAINING, None)
        for uri in uris.unpack() if uris is not None else []:
            self.router.open_uri(uri)
        return 0

    def do_startup(self) -> None:
        Adw.Application.do_startup(self)
        install_css()
        action = Gio.SimpleAction.new("about", None)
        action.connect("activate", lambda *_: about(self.get_active_window(), VERSION))
        self.add_action(action)
        quit_action = Gio.SimpleAction.new("quit", None)
        quit_action.connect("activate", lambda *_: self.quit())
        self.add_action(quit_action)
        self.set_accels_for_action("app.quit", ["<Control>q"])
        self.set_accels_for_action("window.close", ["<Control>w"])

    def do_activate(self) -> None:
        if self.window is not None:
            self.window.present()
            return
        rules = Rules()
        self.flow = flow = Flow(rules=rules)
        if self.fake_helper:
            argv, udisks = [self.fake_helper], None
        else:
            try:
                argv = [find_helper()]
            except HelperMissing:
                argv = ["tunaos-media-helper"]  # spawning fails → "installation is incomplete"
            udisks = UDisks.connect()
        self.controller = Controller(flow, argv, udisks, work_dir(), self.base_url)
        self.modes = Modes(rules, flow.turned_off)
        self.migrate_flow = MigrateFlow(rules=rules, state_path=os.path.join(
            GLib.get_user_state_dir(), "tunaos-media-writer", "move-unfinished"))
        self.migrate_controller = MigrateController(self.migrate_flow, Host(), helper_argv=argv)
        if self.counts is None:
            # Test mode never counts.
            self.counts = funnel.Funnel(
                os.path.join(GLib.get_user_config_dir(), "tunaos-media-writer", "funnel"),
                "" if self.fake_helper else funnel.ENDPOINT)
        funnel.watch(self.counts, flow, self.migrate_flow)
        self.window = MainWindow(self, flow, self.controller, self.modes, self.migrate_flow, self.migrate_controller,
                                 self.counts, try_vm_enabled=self.try_vm_enabled)
        self.router = Router(rules, flow, self.controller, self.modes, self.migrate_flow, self.migrate_controller)
        if not self.fake_helper:
            rules.when_loaded(self.migrate_controller.find_way_back)
        self.window.present()
        self.counts.send("app_open")
        if self.counts.should_ask:
            self.window.ask_to_count()
        threading.Thread(target=self._read_policy, args=(rules,), daemon=True).start()

    def _read_policy(self, rules: Rules) -> None:
        """Off the main thread: load() waits for commands on the host."""
        try:
            policy = self._load_policy()
        except Exception as exc:  # noqa: BLE001 - whatever it is, do not widen what is allowed
            print(f"policy: {exc}", file=sys.stderr)
            policy = Policy(disable_migrate=True, disable_write_media=True, unreadable=True)
        GLib.idle_add(lambda: rules.load(policy) or GLib.SOURCE_REMOVE)

    def do_shutdown(self) -> None:
        if self.controller is not None:
            self.controller.shutdown()
        if self.migrate_controller is not None:
            self.migrate_controller.shutdown()
        if self.window is not None and self.window.try_vm is not None:
            self.window.try_vm.shutdown()
        Adw.Application.do_shutdown(self)


def main(argv: list[str] | None = None) -> int:
    return Application().run(sys.argv if argv is None else argv)