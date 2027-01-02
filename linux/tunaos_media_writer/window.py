"""The main window: a start page that picks a mode, then one
AdwNavigationView page per step of that mode, rendered from Flow (write a
USB installer) or MigrateFlow (move this computer to a new system)."""

from __future__ import annotations

from datetime import date
from typing import ClassVar

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")

from gi.repository import Adw, Gdk, Gio, GLib, Gtk, Pango  # noqa: E402

from . import APP_ID, diagnostics, go_back_sheet, help_request, listing as systems, logos, protocol, strings
from .catalog import Target, host_platform
from .controller import Controller, DriveChoice
from .custom_image import default_signer
from .flow import ARM, DriveDestination, FileDestination, Flow, Notice, Part, Source, Stage, Step, error_text, load_request
from .funnel import Funnel
from .migrate import (DROP_STATE_CONFIRMATION, RUN_STAGE_COUNT, WAY_BACK_STEPS, BackupState, DropStatePlan,
                      MigrateFlow, MigrateStep, Offer, RemovalPlan, Unavailable, drop_state_confirmed)
from .migrate_controller import MigrateController
from .modes import Mode, Modes
from .try_vm_controller import State as TryState, TryVmController

_CSS = b"""
.desktop-card { padding: 12px 18px; min-height: 64px; }
flowboxchild { padding: 0; border-radius: 12px; }
flowboxchild:selected { background: none; }
flowboxchild:selected .desktop-card { box-shadow: inset 0 0 0 2px @accent_bg_color; }
.done-page image.icon { color: @success_color; }
.logo { border-radius: 9px; }
.stage-mark { min-width: 16px; }
.tag { padding: 2px 8px; border-radius: 99px; background: alpha(@warning_bg_color, 0.2); color: @warning_color; }
.tag.good { background: alpha(@success_bg_color, 0.2); color: @success_color; }
"""

_PART_LABELS = {
    Part.DOWNLOAD: strings.PART_DOWNLOAD,
    Part.BUILD: strings.PART_BUILD,
    Part.WRITE: strings.PART_WRITE,
    Part.CHECK: strings.PART_CHECK,
}

_STAGE_LABELS = {
    Stage.PREPARING: strings.STAGE_PREPARING,
    Stage.DOWNLOADING: strings.STAGE_DOWNLOADING,
    Stage.WAITING_PERMISSION: strings.STAGE_WAITING_PERMISSION,
    Stage.WRITING: strings.STAGE_WRITING,
    Stage.VERIFYING: strings.STAGE_VERIFYING,
    Stage.CANCELLING: strings.STAGE_CANCELLING,
}

_STEP_PAGES = {
    Step.LOADING: ["choose"],
    Step.CHOOSE: ["choose"],  # "system" follows while a system's page is open
    Step.DESTINATION: ["choose", "destination"],
    Step.PROGRESS: ["progress"],
    Step.DONE: ["done"],
    Step.ERROR: ["error"],
}

_NOTICES = {
    Notice.CANCELLED: strings.CANCELLED,
    Notice.LINK_INVALID: strings.LINK_INVALID,
    Notice.LINK_UNKNOWN_TARGET: strings.LINK_UNKNOWN_TARGET,
    Notice.LINK_BUSY: strings.LINK_BUSY,
    Notice.LINK_CHECKING: strings.LINK_BOOTABLES_CHECKING,
    Notice.IMAGE_BUSY: strings.IMAGE_BUSY,
    Notice.IMAGE_CHECKING: strings.IMAGE_CHECKING,
    Notice.TURNED_OFF: strings.TURNED_OFF,
    Notice.NOT_ALLOWED: strings.IMAGE_NOT_ALLOWED,
}


def install_css() -> None:
    provider = Gtk.CssProvider()
    provider.load_from_data(_CSS, -1)
    Gtk.StyleContext.add_provider_for_display(
        Gdk.Display.get_default(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
    )


def _label(text: str = "", *classes: str, wrap: bool = True, xalign: float | None = None) -> Gtk.Label:
    label = Gtk.Label(label=text, wrap=wrap, justify=Gtk.Justification.CENTER)
    if xalign is not None:
        label.set_xalign(xalign)
        label.set_justify(Gtk.Justification.LEFT)
    for css in classes:
        label.add_css_class(css)
    return label


def _pill(text: str, *classes: str) -> Gtk.Button:
    button = Gtk.Button(label=text, halign=Gtk.Align.CENTER)
    button.add_css_class("pill")
    for css in classes:
        button.add_css_class(css)
    return button


def _page(tag: str, title: str, content: Gtk.Widget, can_pop: bool = True) -> tuple[Adw.NavigationPage, Adw.HeaderBar]:
    header = Adw.HeaderBar()
    view = Adw.ToolbarView(content=content)
    view.add_top_bar(header)
    page = Adw.NavigationPage(title=title, tag=tag, child=view, can_pop=can_pop)
    return page, header


def _scrolled(child: Gtk.Widget) -> Gtk.ScrolledWindow:
    clamp = Adw.Clamp(maximum_size=600, child=child)
    return Gtk.ScrolledWindow(child=clamp, hscrollbar_policy=Gtk.PolicyType.NEVER, vexpand=True)


def format_size(size: int) -> str:
    return GLib.format_size(size)


def _navigate(nav: Adw.NavigationView, pages: dict[str, Adw.NavigationPage], tags: list[str]) -> None:
    stack = nav.get_navigation_stack()
    current = [stack.get_item(i).get_tag() for i in range(stack.get_n_items())]
    if current == tags:
        return
    if current == tags[:-1]:
        nav.push(pages[tags[-1]])
    elif current[:-1] == tags:
        nav.pop()
    else:
        nav.replace([pages[t] for t in tags])


def _menu_button(*items: tuple[str, str]) -> Gtk.MenuButton:
    """The main menu: page-specific (label, action) items, then About."""
    menu = Gio.Menu()
    for label, action in items:
        menu.append(label, action)
    menu.append(strings.ABOUT, "app.about")
    return Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=menu, primary=True,
                          tooltip_text=strings.MAIN_MENU)


def _loading(title: str = "") -> Adw.StatusPage:
    """A loading state: an AdwSpinner in place of the status icon."""
    return Adw.StatusPage(title=title, paintable=Adw.SpinnerPaintable())


def _expander(title: str, child: Gtk.Widget) -> Gtk.Expander:
    return Gtk.Expander(label=title, child=child)


def _start_button(modes: Modes) -> Gtk.Button:
    button = Gtk.Button(icon_name="go-previous-symbolic", tooltip_text=strings.BACK_TO_START)
    button.connect("clicked", lambda *_: modes.set(Mode.START))
    return button


class MainWindow(Adw.ApplicationWindow):
    def __init__(self, app: Adw.Application, flow: Flow, controller: Controller, modes: Modes,
                 migrate_flow: MigrateFlow, migrate_controller: MigrateController, counts: Funnel,
                 try_vm_enabled: bool = False, try_vm: TryVmController | None = None) -> None:
        """try_vm_enabled: the opt-in "Try first" window (docs/adr/0004). Off, no screen changes."""
        # 360 x 294: the smallest size the GNOME HIG asks an app to fit.
        super().__init__(application=app, title=strings.APP_NAME, default_width=640, default_height=720,
                         width_request=360, height_request=294)
        self.flow = flow
        self.controller = controller
        self.modes = modes
        self.counts = counts
        self.try_vm = (try_vm or TryVmController()) if try_vm_enabled else None
        self.funnel_dialog: Adw.AlertDialog | None = None
        self.platform = host_platform()
        self._rendered_step: Step | None = None
        self._rendered_source: Source | None = None
        self._desktop_ids: list[str] = []
        self._base_ids: list[str] = []
        self._drive_rows: list[Gtk.Widget] = []
        self._pulse_id = 0
        self.confirm_dialog: Adw.AlertDialog | None = None
        self.details_dialog: Adw.Dialog | None = None
        self.report_dialog: Adw.Dialog | None = None
        self.quit_dialog: Adw.AlertDialog | None = None
        self.systems_dialog: Adw.Dialog | None = None
        self.system_rows: list[Adw.ActionRow] = []
        self.image_dialog: Adw.Dialog | None = None
        self._image_checking = False  # the check of the image dialog runs
        self._rendered_listings: tuple | None = None
        self._rendered_list: tuple | None = None  # what the list was filled from
        self._rendered_listing = ""  # the system page that was rendered last
        self._filter_ids: list[str] = [""]
        self._version_ids: list[str] = []
        self._platforms: tuple[str, ...] = ()
        self._filling = False  # the widgets change by code, not by the person
        self.listing_rows: list[tuple[str, Adw.ActionRow]] = []
        self._listing_logos: list[LogoTile] = []
        self._brand = ""
        self._brand_style = Gtk.CssProvider()
        Gtk.StyleContext.add_provider_for_display(
            Gdk.Display.get_default(), self._brand_style, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

        self.toasts = Adw.ToastOverlay()
        self.nav = Adw.NavigationView()
        self.mode_stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE)
        self.toasts.set_child(self.mode_stack)
        self.set_content(self.toasts)

        self.pages = {
            "choose": self._build_choose(),
            "system": self._build_system(),
            "destination": self._build_destination(),
            "progress": self._build_progress(),
            "done": self._build_done(),
            "error": self._build_error(),
        }
        for page in self.pages.values():
            self.nav.add(page)
        self.nav.replace([self.pages["choose"]])
        self.nav.connect("popped", self._on_popped)
        self.migrate = MigratePages(self, migrate_flow, migrate_controller, self.try_vm)
        self.mode_stack.add_named(self._build_start(), Mode.START.value)
        self.mode_stack.add_named(self.nav, Mode.WRITE.value)
        self.mode_stack.add_named(self.migrate.nav, Mode.MIGRATE.value)
        self.mode_stack.add_named(self._build_turned_off(), "off")
        self._quit_confirmed = False
        self.connect("close-request", self._on_close_request)
        self.connect("close-request", self._on_close_stop_try_vm)  # runs only when the window closes
        open_request = Gio.SimpleAction.new("open-request", None)
        open_request.connect("activate", lambda *_: self._open_request())
        self.add_action(open_request)
        self._own_image = Gio.SimpleAction.new("own-image", None)
        self._own_image.connect("activate", lambda *_: self.show_own_image())
        self.add_action(self._own_image)

        style = Adw.StyleManager.get_default()
        style.connect("notify::dark", lambda *_: self._restyle())
        style.connect("notify::high-contrast", lambda *_: self._restyle())
        flow.connect(self._render)
        controller.connect_drives(self._render_drives)
        modes.connect(self._render_mode)
        self._render_drives(controller.drives)
        self._render(flow)
        migrate_flow.connect(self._render_way_back_change)
        self.migrate.render_way_back(*self.start_way_back)
        self._render_mode(modes.mode)
        self._apply_policy()  # until the policy is here, no mode takes a click
        flow.rules.when_loaded(self._apply_policy)

    def _render_way_back_change(self, flow: MigrateFlow) -> None:
        self.migrate.render_way_back(*self.start_way_back)
        self._sensitize_mode_rows()

    def _sensitize_mode_rows(self) -> None:
        # No move to another mode while the old system is being changed or a probe runs.
        flow = self.migrate.flow
        idle = not (flow.busy or flow.planning_removal or flow.probing)
        for mode, row in self.mode_rows.items():
            row.set_sensitive(idle and self.modes.allows(mode))
        for mode, row in ((Mode.MIGRATE, self.move_row), (Mode.WRITE, self.migrate.other_computer_row)):
            row.set_sensitive(idle and self.modes.allows(mode))

    # -- the organization's policy -----------------------------------
    def _apply_policy(self) -> None:
        rules = self.flow.rules
        self._sensitize_mode_rows()
        for mode, row in self.mode_rows.items():
            allowed = self.modes.allows(mode)
            if rules.loaded and not allowed:
                row.set_subtitle(strings.TURNED_OFF)
        # The rows that lead from one list of systems to the other.
        for mode, row in ((Mode.MIGRATE, self.move_row), (Mode.WRITE, self.migrate.other_computer_row)):
            allowed = self.modes.allows(mode)
            if rules.loaded and not allowed:
                row.set_subtitle(strings.TURNED_OFF)
        self.systems_row.set_visible(not rules.limited)
        self._own_image.set_enabled(self.flow.step is Step.CHOOSE and self.flow.can_type_image)
        self._render_mode(self.modes.mode)

    # -- page construction -------------------------------------------
    def _build_start(self) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=24, margin_top=24, margin_bottom=24,
                      margin_start=12, margin_end=12)
        box.append(_label(strings.START_TITLE, "title-1"))
        # No golden path has passed its gate (docs/support-matrix.md). A notice only.
        box.append(_label(f"{strings.NOT_TESTED}. {strings.WARNING_PATH_UNTESTED}", "dim-label"))
        group = Adw.PreferencesGroup()
        self.mode_rows: dict[Mode, Adw.ActionRow] = {}
        for mode, title, subtitle, icon in (
            (Mode.MIGRATE, strings.MODE_MIGRATE, strings.MODE_MIGRATE_SUBTITLE, "computer-symbolic"),
            (Mode.WRITE, strings.MODE_WRITE, strings.MODE_WRITE_SUBTITLE, "media-removable-symbolic"),
        ):
            row = Adw.ActionRow(title=title, subtitle=subtitle, activatable=True)
            row.add_prefix(Gtk.Image(icon_name=icon, icon_size=Gtk.IconSize.LARGE))
            row.add_suffix(Gtk.Image(icon_name="go-next-symbolic"))
            row.connect("activated", lambda _row, m=mode: self.modes.set(m))
            group.add(row)
            self.mode_rows[mode] = row
        box.append(group)
        self.start_way_back = self.migrate.build_way_back()
        box.append(self.start_way_back[0])
        counting = Adw.PreferencesGroup(visible=self.counts.available)
        self.funnel_row = Adw.SwitchRow(title=strings.FUNNEL_SWITCH, subtitle=strings.FUNNEL_SWITCH_SUBTITLE,
                                        active=self.counts.enabled)
        self.funnel_row.connect("notify::active", self._on_counting_switched)
        counting.add(self.funnel_row)
        box.append(counting)
        header = Adw.HeaderBar()
        header.pack_end(_menu_button())
        view = Adw.ToolbarView(content=_scrolled(box))
        view.add_top_bar(header)
        return view

    def _on_counting_switched(self, row: Adw.SwitchRow, _param) -> None:
        if row.get_active() != self.counts.enabled:
            self.counts.set_enabled(row.get_active())

    def ask_to_count(self) -> None:
        """The first start: may the app count steps? Closing it means no."""
        dialog = Adw.AlertDialog(heading=strings.FUNNEL_HEADING, body=strings.FUNNEL_BODY)
        dialog.add_response("no", strings.FUNNEL_NO)
        dialog.add_response("yes", strings.FUNNEL_YES)
        dialog.set_default_response("no")
        dialog.set_close_response("no")

        def responded(_dialog, response):
            self.counts.set_enabled(response == "yes")
            self.funnel_row.set_active(self.counts.enabled)

        dialog.connect("response", responded)
        self.funnel_dialog = dialog
        dialog.present(self)

    def _build_turned_off(self) -> Gtk.Widget:
        status = Adw.StatusPage(icon_name="dialog-warning-symbolic", title=strings.APP_TURNED_OFF)
        view = Adw.ToolbarView(content=status)
        view.add_top_bar(Adw.HeaderBar())
        return view

    def _build_choose(self) -> Adw.NavigationPage:
        self.choose_stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE)

        self.choose_stack.add_named(_loading(strings.CATALOG_LOADING), "loading")

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18, margin_top=24, margin_bottom=24,
                      margin_start=12, margin_end=12)
        self.choose_title = _label(strings.CHOOSE_TITLE, "title-1")
        self.choose_description = _label(strings.CHOOSE_DESCRIPTION, "dim-label")
        box.append(self.choose_title)
        box.append(self.choose_description)
        self.filter_box = Gtk.Box(spacing=12)
        self.search_entry = Gtk.SearchEntry(placeholder_text=strings.PICK_SEARCH, hexpand=True)
        self.search_entry.connect("search-changed", lambda *_: self._fill_listings())
        self.desktop_drop = Gtk.DropDown(model=Gtk.StringList.new([strings.PICK_ANY_DESKTOP]),
                                         tooltip_text=strings.PICK_DESKTOP)
        self.desktop_drop.update_property([Gtk.AccessibleProperty.LABEL], [strings.PICK_DESKTOP])
        self.desktop_drop.connect("notify::selected", lambda *_: self._fill_listings())
        self.filter_box.append(self.search_entry)
        self.filter_box.append(self.desktop_drop)
        box.append(self.filter_box)

        self.this_computer = this_computer = Adw.PreferencesGroup(title=strings.FOR_THIS_COMPUTER)
        self.move_row = Adw.ActionRow(title=strings.MODE_MIGRATE, subtitle=strings.THIS_COMPUTER_ROW_SUBTITLE,
                                      activatable=True)
        self.move_row.add_prefix(Gtk.Image(icon_name="computer-symbolic"))
        self.move_row.add_suffix(Gtk.Image(icon_name="go-next-symbolic"))
        self.move_row.connect("activated", lambda *_: self.modes.set(Mode.MIGRATE))
        this_computer.add(self.move_row)
        box.append(this_computer)
        self.other_computer = Adw.PreferencesGroup(title=strings.FOR_OTHER_COMPUTER)
        box.append(self.other_computer)

        self.desktop_flow = Gtk.FlowBox(
            selection_mode=Gtk.SelectionMode.SINGLE, homogeneous=True, min_children_per_line=2,
            max_children_per_line=3, column_spacing=12, row_spacing=12, activate_on_single_click=True,
        )
        self.desktop_flow.connect("selected-children-changed", self._on_desktop_selected)
        box.append(self.desktop_flow)

        self.base_group = Adw.PreferencesGroup(title=strings.BASE_GROUP)
        # The subtitle says which test passed, or why the image is not tested.
        self.base_row = Adw.ComboRow(title=strings.BASE_ROW, model=Gtk.StringList(), subtitle_lines=0)
        self.base_row.connect("notify::selected", self._on_base_selected)
        self.base_group.add(self.base_row)
        box.append(self.base_group)

        self.results_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        box.append(self.results_box)

        self.others_group = others = Adw.PreferencesGroup()
        self.systems_row = Adw.ActionRow(title=strings.SYSTEMS_ROW, subtitle=strings.SYSTEMS_ROW_SUBTITLE,
                                         activatable=True)
        self.systems_row.add_suffix(Gtk.Image(icon_name="go-next-symbolic"))
        self.systems_row.connect("activated", lambda *_: self.show_systems())
        others.add(self.systems_row)
        box.append(others)
        self.source_link = Gtk.LinkButton(uri=strings.BOOTABLES_URL, label=strings.PICK_SOURCE,
                                          halign=Gtk.Align.CENTER)
        box.append(self.source_link)

        buttons = Gtk.Box(spacing=12, halign=Gtk.Align.CENTER, margin_top=12, margin_bottom=12)
        self.continue_button = _pill(strings.CONTINUE, "suggested-action")
        self.continue_button.connect("clicked", lambda *_: self._continue())
        buttons.append(self.continue_button)
        self.choose_stack.add_named(_scrolled(box), "content")
        self.choose_stack.add_named(
            Adw.StatusPage(icon_name="dialog-warning-symbolic", title=strings.NO_ALLOWED_IMAGES), "none-allowed")

        page, header = _page("choose", strings.APP_NAME, self.choose_stack, can_pop=False)
        self.choose_view: Adw.ToolbarView = page.get_child()
        self.choose_view.add_bottom_bar(buttons)
        self.choose_view.set_reveal_bottom_bars(False)
        header.pack_start(_start_button(self.modes))
        header.pack_end(_menu_button((strings.OPEN_REQUEST, "win.open-request"),
                                     (strings.IMAGE_OPEN, "win.own-image")))
        return page

    def _build_system(self) -> Adw.NavigationPage:
        """One system of the list: what it is, which version, and Continue."""
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18, margin_top=24, margin_bottom=24,
                      margin_start=12, margin_end=12)
        self.system_logo = LogoTile(None, 96)
        self.system_name = _label("", "title-1")
        self.system_summary = _label("", "dim-label")
        self.system_tag = _label("", "tag", "caption", wrap=False)
        self.system_tag.set_halign(Gtk.Align.CENTER)
        for widget in (self.system_logo, self.system_name, self.system_summary,
                       _label(strings.FOR_OTHER_COMPUTER, "caption", "dim-label"), self.system_tag):
            box.append(widget)

        self.system_facts = Adw.PreferencesGroup()
        self.version_row = Adw.ComboRow(title=strings.VERSION_LABEL, model=Gtk.StringList())
        self.version_row.connect("notify::selected", self._on_version_selected)
        self.system_facts.add(self.version_row)
        self.fact_values: dict[str, Gtk.Label] = {}
        # A choice when the system has both builds, else plain text.
        self.platform_row = Adw.ComboRow(title=strings.COMPUTER_TYPE_LABEL, model=Gtk.StringList())
        self.platform_row.connect("notify::selected", self._on_platform_selected)
        self.system_facts.add(self.platform_row)
        self.fact_rows: dict[str, Adw.ActionRow] = {}
        for key, title in (("platform", strings.COMPUTER_TYPE_LABEL), ("desktop", strings.PICK_DESKTOP),
                           ("base", strings.BASE_ROW)):
            row = Adw.ActionRow(title=title)
            self.fact_values[key] = _label("", "dim-label", wrap=False)
            row.add_suffix(self.fact_values[key])
            self.fact_rows[key] = row
            self.system_facts.add(row)
        box.append(self.system_facts)
        self.variant_note = _label("", "dim-label")
        box.append(self.variant_note)
        self.page_link = Gtk.LinkButton(label=strings.SEE_SCREENSHOTS, halign=Gtk.Align.CENTER,
                                        uri=strings.BOOTABLES_URL)
        box.append(self.page_link)

        self.checking_box = Gtk.Box(spacing=12, halign=Gtk.Align.CENTER)
        self.checking_box.append(Adw.Spinner())
        self.checking_box.append(_label(strings.CHECKING_SIGNATURE, "dim-label"))
        box.append(self.checking_box)
        self.system_continue = _pill(strings.CONTINUE, "suggested-action")
        self.system_continue.connect("clicked",
                                     lambda *_: self.controller.check_listing(self.flow.selected_listing))
        box.append(self.system_continue)
        page, _header = _page("system", strings.APP_NAME, _scrolled(box))
        return page

    def _build_destination(self) -> Adw.NavigationPage:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=24, margin_top=24, margin_bottom=24,
                      margin_start=12, margin_end=12)
        self.drives_group = Adw.PreferencesGroup(
            title=strings.DRIVES_GROUP, description=strings.DRIVES_GROUP_DESCRIPTION
        )
        self.no_drives_row = Adw.ActionRow(title=strings.NO_DRIVES_TITLE, subtitle=strings.NO_DRIVES_SUBTITLE)
        self.no_drives_row.add_prefix(Gtk.Image(icon_name="media-removable-symbolic"))
        self.no_drives_row.add_suffix(Adw.Spinner(valign=Gtk.Align.CENTER))
        self.drives_group.add(self.no_drives_row)
        box.append(self.drives_group)

        save_group = Adw.PreferencesGroup(title=strings.SAVE_GROUP)
        self.save_row = Adw.ActionRow(subtitle=strings.SAVE_ISO_SUBTITLE, activatable=True)
        self.save_row.add_prefix(Gtk.Image(icon_name="document-save-symbolic"))
        self.save_row.add_suffix(Gtk.Image(icon_name="go-next-symbolic"))
        self.save_row.connect("activated", lambda *_: self._choose_save_path())
        save_group.add(self.save_row)
        box.append(save_group)

        self.destination_title = Adw.WindowTitle(title=strings.DESTINATION_TITLE)
        page, header = _page("destination", strings.DESTINATION_TITLE, _scrolled(box))
        header.set_title_widget(self.destination_title)
        return page

    def _build_progress(self) -> Adw.NavigationPage:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, valign=Gtk.Align.CENTER,
                      margin_start=24, margin_end=24, margin_top=24, margin_bottom=24)
        self.stage_label = _label("", "title-1")
        self.source_label = _label("", "dim-label")
        self.progress_bar = Gtk.ProgressBar(margin_top=18)
        self.percent_label = _label("", "numeric", "dim-label")
        self.detail_label = _label("", "numeric")
        self.hint_label = _label("", "caption", "dim-label")
        # Wraps to a second line when the window is narrow or a translation is long.
        self.parts_box = Adw.WrapBox(child_spacing=18, line_spacing=6,
                                     halign=Gtk.Align.CENTER, margin_top=18)
        self.part_marks: dict[Part, Gtk.Stack] = {}
        self.part_items: dict[Part, Gtk.Box] = {}
        self.part_labels: dict[Part, Gtk.Label] = {}
        for part, text in _PART_LABELS.items():
            mark = Gtk.Stack()
            mark.add_css_class("stage-mark")
            # The marks are decoration: the label's accessible description
            # carries the state for a screen reader.
            for glyph, css, name in (("✓", "success", "done"), ("●", "accent", "now"), ("○", "dim-label", "todo")):
                glyph_label = Gtk.Label(label=glyph, accessible_role=Gtk.AccessibleRole.PRESENTATION)
                glyph_label.add_css_class(css)
                mark.add_named(glyph_label, name)
            label = _label(text, wrap=False)
            item = Gtk.Box(spacing=6)
            item.append(mark)
            item.append(label)
            self.parts_box.append(item)
            self.part_marks[part] = mark
            self.part_items[part] = item
            self.part_labels[part] = label
        self.cancel_button = _pill(strings.CANCEL)
        self.cancel_button.set_margin_top(18)
        self.cancel_button.connect("clicked", lambda *_: self.controller.cancel())
        for widget in (self.stage_label, self.source_label, self.progress_bar, self.percent_label,
                       self.detail_label, self.hint_label, self.parts_box, self.cancel_button):
            box.append(widget)
        page, _header = _page("progress", strings.APP_NAME, Adw.Clamp(maximum_size=480, child=box), can_pop=False)
        return page

    def _build_done(self) -> Adw.NavigationPage:
        buttons = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, halign=Gtk.Align.CENTER)
        self.docs_link = Gtk.LinkButton(uri=strings.INSTALL_DOCS_URL, label=strings.INSTALL_DOCS)
        self.show_file_button = _pill(strings.SHOW_IN_FILES)
        self.show_file_button.connect("clicked", lambda *_: self._show_in_files())
        start_over = _pill(strings.START_OVER, "suggested-action")
        start_over.connect("clicked", lambda *_: self.flow.start_over())
        for widget in (self.docs_link, self.show_file_button, start_over):
            buttons.append(widget)
        self.done_status = Adw.StatusPage(icon_name="object-select-symbolic", child=buttons)
        self.done_status.add_css_class("done-page")
        page, _header = _page("done", strings.APP_NAME, self.done_status, can_pop=False)
        return page

    def _build_error(self) -> Adw.NavigationPage:
        buttons = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, halign=Gtk.Align.CENTER)
        self.retry_button = _pill(strings.TRY_AGAIN)
        self.retry_button.connect("clicked", lambda *_: self.flow.retry())
        self.choose_another_button = _pill(strings.CHOOSE_ANOTHER, "suggested-action")
        self.choose_another_button.connect("clicked", lambda *_: self.flow.choose_another())
        details = _pill(strings.SHOW_DETAILS)
        details.connect("clicked", lambda *_: self.show_details())
        for widget in (self.choose_another_button, self.retry_button, details):
            buttons.append(widget)
        self.error_status = Adw.StatusPage(icon_name="dialog-error-symbolic", child=buttons)
        page, _header = _page("error", strings.APP_NAME, self.error_status, can_pop=False)
        return page

    # -- rendering ---------------------------------------------------
    def _render_mode(self, mode: Mode) -> None:
        self.mode_stack.set_visible_child_name("off" if self.flow.rules.app_off else mode.value)
        if mode is Mode.MIGRATE:
            self.migrate.controller.enter()
        self._apply_listing_brand()

    def _navigate(self, tags: list[str]) -> None:
        _navigate(self.nav, self.pages, tags)

    def _render(self, flow: Flow) -> None:
        step = flow.step
        entering = step is not self._rendered_step
        self._rendered_step = step
        if entering and step is Step.LOADING:
            self.controller.load_catalog()
            if not flow.listings:
                self.controller.load_listings()
        self.controller.watch_drives(step is Step.DESTINATION)
        self._own_image.set_enabled(step is Step.CHOOSE and flow.can_type_image)
        if step is not Step.CHOOSE:
            self._close_own_image()

        if step is Step.LOADING:
            self.choose_stack.set_visible_child_name("loading")
            self.choose_view.set_reveal_bottom_bars(False)
        elif step is Step.CHOOSE and (entering or flow.listings is not self._rendered_listings):
            self._fill_choose()
        elif step is Step.DESTINATION:
            self.destination_title.set_subtitle(flow.source.label if flow.source else "")
            if flow.source is not None and flow.source.cell:
                self.drives_group.set_description(
                    strings.CELL_IMAGE.format(digest=flow.source.cell_text))
            elif flow.source is not None and (flow.source.bootables or flow.source.image):
                self.drives_group.set_description(
                    strings.BOOTABLES_IMAGE.format(signer=flow.source.signed_by))
            elif flow.source is not None and flow.source.system is not None:
                system = flow.source.system
                about = strings.SYSTEM_IMAGE.format(name=system.name, place=system.place)
                self.drives_group.set_description(GLib.markup_escape_text(" ".join(filter(None, (about, system.note)))))
            else:
                self.drives_group.set_description(strings.DRIVES_GROUP_DESCRIPTION)
            if flow.source is not None and flow.source.untested:
                self.drives_group.set_description(GLib.markup_escape_text(
                    f"{strings.ERASE_UNTESTED} {strings.DRIVES_GROUP_DESCRIPTION}"))
            if flow.source is not None:
                self.save_row.set_title(flow.source.medium_text.save)
                if flow.source.may_lack_installer:
                    self.drives_group.set_description(f"{strings.TRY_ONLY} {self.drives_group.get_description()}")
            if flow.source != self._rendered_source:
                self._rendered_source = flow.source
                if self.systems_dialog is not None:
                    self.systems_dialog.force_close()  # a link picked another system
                    self.systems_dialog = None
                self._show_on_choose(flow.source)
                self._render_drives(self.controller.drives)  # which ones are large enough
                if self.confirm_dialog is not None:
                    # A link changed the system under an open "Erase?": that
                    # answer was for the previous one.
                    self.confirm_dialog.force_close()
                    self.confirm_dialog = None
        elif step is Step.PROGRESS:
            self._render_progress()
        elif step is Step.DONE and entering:
            self._render_done()
        elif step is Step.ERROR:
            self._render_error()
        self._set_pulsing(step is Step.PROGRESS and flow.fraction is None)
        tags = _STEP_PAGES[step]
        listed = flow.listed if step in (Step.CHOOSE, Step.DESTINATION) else None
        if listed is not None:
            self._render_system(listed)
            tags = ["choose", "system", *tags[1:]]
        opened = listed.listing if listed is not None and step is Step.CHOOSE else ""
        if opened and opened != self._rendered_listing:
            self._close_dialogs()  # a link opened this page under them
        self._rendered_listing = opened
        self._navigate(tags)
        self._apply_listing_brand()

        notice = flow.take_notice()
        if self.image_dialog is not None and self._render_own_image(notice):
            return
        if notice in (Notice.LINK_REFUSED, Notice.LINK_WITHHELD, Notice.IMAGE_REFUSED):
            # The helper's sentence: why the system, the listing or its image was refused.
            self.toasts.add_toast(Adw.Toast(title=GLib.markup_escape_text(flow.link_message), timeout=10))
        elif notice is not None:
            self.toasts.add_toast(Adw.Toast(title=_NOTICES[notice]))

    def _show_on_choose(self, source: Source | None) -> None:
        """Mirror a linked target on step 1, so Back shows what was picked
        (when step 1 offers it: a host-platform standard/generic target)."""
        catalog = self.flow.offered
        target = catalog.target(source.target_id) if catalog and source and source.target_id else None
        if target is None or target.desktop not in self._desktop_ids:
            return
        if catalog.target_for(target.base, target.desktop, self.platform) != target:
            return
        self.select_desktop(target.desktop)
        self.base_row.set_selected(self._base_ids.index(target.base))

    def _fill_choose(self) -> None:
        self._rendered_listings = self.flow.listings
        if self.flow.nothing_allowed(self.platform):
            self.choose_stack.set_visible_child_name("none-allowed")
            self.choose_view.set_reveal_bottom_bars(False)
            return
        if self.flow.listings is None and not self.flow.rules.limited:
            self.choose_stack.set_visible_child_name("loading")
            self.choose_view.set_reveal_bottom_bars(False)
            return
        listed = bool(self.flow.offered_listings)
        self.choose_title.set_label(strings.PICK_TITLE if listed else strings.CHOOSE_TITLE)
        self.choose_description.set_label(strings.PICK_SUBTITLE if listed else strings.CHOOSE_DESCRIPTION)
        # The cards are this computer's own kind; a system of the list says
        # on its page which kinds it has.
        self.other_computer.set_description(
            strings.OTHER_COMPUTER_LISTED if listed
            else strings.OTHER_COMPUTER_ARM if self.platform == ARM else strings.OTHER_COMPUTER_PC)
        for widget in (self.filter_box, self.results_box, self.source_link):
            widget.set_visible(listed)
        for widget in (self.desktop_flow, self.base_group):
            widget.set_visible(not listed)
        if listed:
            self._fill_filter()
            self._fill_listings()
        else:
            self.this_computer.set_visible(True)
            self.others_group.set_visible(True)
            self._fill_cards()
        self.choose_stack.set_visible_child_name("content")
        self.choose_view.set_reveal_bottom_bars(not listed)

    def _fill_cards(self) -> None:
        """The TunaOS desktops: what step 1 shows without a list of systems."""
        catalog = self.flow.offered
        if self.desktop_flow.get_child_at_index(0) is None and catalog is not None:
            if catalog.tested_on is not None:
                shown = GLib.DateTime.new_local(*catalog.tested_on.timetuple()[:3], 0, 0, 0).format("%-d %B %Y")
                self.base_group.set_description(strings.TESTED_ON.format(date=shown))
            desktops = catalog.desktops_for(self.platform)
            self._desktop_ids = [d.id for d in desktops]
            for desktop in desktops:
                card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
                card.add_css_class("card")
                card.add_css_class("desktop-card")
                card.append(_label(desktop.label, "heading", xalign=0))
                card.append(_label(desktop.description, "dim-label", xalign=0))
                if all(catalog.target_for(b.id, desktop.id, self.platform).untested
                       for b in catalog.bases_for(desktop.id, self.platform)):
                    tag = _label(strings.NOT_TESTED, "tag", "caption", xalign=0)
                    tag.set_halign(Gtk.Align.START)
                    card.append(tag)
                self.desktop_flow.append(card)
            default = catalog.default_desktop(self.platform)
            if default is None:
                self.continue_button.set_sensitive(False)
                self.toasts.add_toast(Adw.Toast(title=strings.NO_TARGETS_FOR_HOST))
            else:
                self.desktop_flow.select_child(self.desktop_flow.get_child_at_index(self._desktop_ids.index(default)))
            self._show_on_choose(self.flow.source)  # a link picked it before the cards were here

    def _fill_filter(self) -> None:
        found = systems.desktops(self.flow.offered_listings)
        ids = ["", *(desktop for desktop, _name in found)]
        if ids == self._filter_ids:
            return
        self._filling = True
        self._filter_ids = ids
        self.desktop_drop.set_model(Gtk.StringList.new([strings.PICK_ANY_DESKTOP, *(name for _id, name in found)]))
        self.desktop_drop.set_selected(0)
        self._filling = False

    def _fill_listings(self) -> None:
        listings = self.flow.offered_listings
        if self._filling or not listings:
            return
        search, index = self.search_entry.get_text().strip(), self.desktop_drop.get_selected()
        desktop = self._filter_ids[index] if index < len(self._filter_ids) else ""
        filtered = bool(search or desktop)
        self.this_computer.set_visible(not filtered)
        self.others_group.set_visible(not filtered)
        key = (listings, search, desktop, Adw.StyleManager.get_default().get_dark())
        if key == self._rendered_list:
            return
        self._rendered_list = key
        while (child := self.results_box.get_first_child()) is not None:
            self.results_box.remove(child)
        self.listing_rows, self._listing_logos = [], []
        start, families = systems.split_new_here(systems.families(listings, desktop, search), filtered)
        if start:
            self._add_systems(strings.NEW_HERE, strings.NEW_HERE_BODY, start)
        for family in families:
            self._add_systems(family.name, family.summary, family.systems)
        if not start and not families:
            self.results_box.append(_label(strings.PICK_NO_MATCH, "dim-label"))

    def _add_systems(self, title: str, description: str, found) -> None:
        group = Adw.PreferencesGroup(title=GLib.markup_escape_text(title),
                                     description=GLib.markup_escape_text(description))
        for versions in found:
            first = versions[0]
            row = Adw.ActionRow(title=GLib.markup_escape_text(first.name), activatable=True, subtitle_lines=0)
            row.set_subtitle(GLib.markup_escape_text("\n".join(filter(None, (first.summary, systems.facts(first))))))
            logo = LogoTile(self.migrate.logos, 32, first)
            row.add_prefix(logo)
            for shown, text, classes in ((first.recommended, strings.GOOD_FIRST_DESKTOP, ("good",)),
                                         (first.experimental, strings.PREVIEW, ())):
                if shown:
                    tag = _label(text, "caption", "tag", *classes, wrap=False)
                    tag.set_valign(Gtk.Align.CENTER)
                    row.add_suffix(tag)
            row.add_suffix(Gtk.Image(icon_name="go-next-symbolic"))
            row.connect("activated", lambda _row, i=first.listing: self._open_system_page(i))
            group.add(row)
            self.listing_rows.append((first.listing, row))
            self._listing_logos.append(logo)
        self.results_box.append(group)

    def _open_system_page(self, listing: str) -> None:
        if self.flow.step is Step.CHOOSE:
            self.controller.cancel_check()
            self.flow.select_listing(listing)

    def _render_system(self, item: protocol.Listing) -> None:
        versions = systems.versions(item.listing, self.flow.listings or ())
        names = [v.variant or strings.VERSION_STANDARD for v in versions]
        self._filling = True
        self._version_ids = [v.listing for v in versions]
        model = self.version_row.get_model()
        if [model.get_string(i) for i in range(model.get_n_items())] != names:
            self.version_row.set_model(Gtk.StringList.new(names))
        self.version_row.set_selected(self._version_ids.index(item.listing))
        self.version_row.set_visible(len(versions) > 1)
        self._filling = False
        self.pages["system"].set_title(item.name)
        self.system_logo.show_offer(item, self.migrate.logos)
        self.system_name.set_label(item.name)
        self.system_summary.set_label(item.summary)
        self.system_tag.set_label(strings.GOOD_FIRST_DESKTOP if item.recommended else strings.PREVIEW)
        self.system_tag.set_visible(item.recommended or item.experimental)
        if item.recommended:
            self.system_tag.add_css_class("good")
        else:
            self.system_tag.remove_css_class("good")
        platform = self.flow.platform_of(item)
        self._filling = True
        if self._platforms != item.platforms:
            self._platforms = item.platforms
            self.platform_row.set_model(Gtk.StringList.new([strings.PLATFORM_LABELS[p] for p in item.platforms]))
        self.platform_row.set_selected(item.platforms.index(platform))
        self._filling = False
        self.platform_row.set_visible(len(item.platforms) > 1)
        self.fact_rows["platform"].set_visible(len(item.platforms) == 1)
        self.fact_values["platform"].set_label(strings.PLATFORM_LABELS[platform])
        self.fact_values["desktop"].set_label(item.desktop_name)
        self.fact_values["base"].set_label(item.base)
        self.variant_note.set_label(item.variant_note)
        self.variant_note.set_visible(bool(item.variant_note))
        self.page_link.set_uri(systems.page(item))
        checking = self.flow.checking_listing
        self.system_facts.set_sensitive(not checking)
        self.checking_box.set_visible(checking)
        self.system_continue.set_visible(not checking)

    def _on_version_selected(self, *_args) -> None:
        index = self.version_row.get_selected()
        if not self._filling and index < len(self._version_ids) and self.flow.step is Step.CHOOSE:
            self.flow.select_listing(self._version_ids[index])

    def _on_platform_selected(self, *_args) -> None:
        index = self.platform_row.get_selected()
        if not self._filling and index < len(self._platforms) and self.flow.step is Step.CHOOSE:
            self.flow.select_platform(self._platforms[index])

    def _close_dialogs(self) -> None:
        if self.systems_dialog is not None:
            self.systems_dialog.force_close()
            self.systems_dialog = None
        if self.confirm_dialog is not None:
            self.confirm_dialog.force_close()
            self.confirm_dialog = None
        self._close_own_image()

    def _apply_listing_brand(self) -> None:
        """The picked system's colour is the window's accent, from its page on.
        High contrast keeps the person's own colours."""
        style = Adw.StyleManager.get_default()
        flow = self.flow
        picked = flow.selected_listing
        if flow.step is not Step.CHOOSE and flow.source is not None:
            picked = flow.source.bootables or flow.source.page
        item = next((i for i in flow.listings or () if i.listing == picked), None)
        brand = ""
        if item is not None and self.modes.mode is Mode.WRITE and not style.get_high_contrast():
            brand = logos.accent_css(item.color, style.get_dark())
        if brand != self._brand:
            self._brand = brand
            self._brand_style.load_from_data(brand.encode(), -1)

    def _restyle(self) -> None:
        """Dark or light mode, or high contrast, changed."""
        for tile in [*self._listing_logos, self.system_logo]:
            if tile.offer is not None:
                tile.show_offer(tile.offer)
        self._apply_listing_brand()

    def selected_target(self) -> Target | None:
        catalog, desktop, index = self.flow.offered, self.selected_desktop(), self.base_row.get_selected()
        if catalog is None or desktop is None or index >= len(self._base_ids):
            return None
        return catalog.target_for(self._base_ids[index], desktop, self.platform)

    def _on_base_selected(self, *_args) -> None:
        target = self.selected_target()
        self.base_row.set_subtitle(GLib.markup_escape_text(target.note) if target is not None else "")

    def selected_desktop(self) -> str | None:
        selected = self.desktop_flow.get_selected_children()
        return self._desktop_ids[selected[0].get_index()] if selected else None

    def select_desktop(self, desktop_id: str) -> None:
        self.desktop_flow.select_child(self.desktop_flow.get_child_at_index(self._desktop_ids.index(desktop_id)))

    def _on_desktop_selected(self, *_args) -> None:
        catalog, desktop = self.flow.offered, self.selected_desktop()
        if catalog is None or desktop is None:
            return
        index = self.base_row.get_selected()
        previous = self._base_ids[index] if index < len(self._base_ids) else None
        bases = catalog.bases_for(desktop, self.platform)
        self._base_ids = [b.id for b in bases]
        labels = [strings.base_not_tested(b.label)
                  if catalog.target_for(b.id, desktop, self.platform).untested else b.label for b in bases]
        self.base_row.set_model(Gtk.StringList.new(labels))
        keep = catalog.default_base_for(desktop, self.platform, keep=previous)
        if keep is not None:
            self.base_row.set_selected(self._base_ids.index(keep))
        self._on_base_selected()  # the index can be the same as before
        self.continue_button.set_sensitive(bool(bases))

    def _render_drives(self, drives: list[DriveChoice]) -> None:
        for row in self._drive_rows:
            self.drives_group.remove(row)
        self._drive_rows = []
        source = self.flow.source
        needs = source.system.bytes if source is not None and source.system is not None else 0
        self.no_drives_row.set_visible(not drives)
        self.no_drives_row.set_subtitle(
            strings.NO_DRIVES_SUBTITLE_SIZE.format(size=format_size(needs)) if needs else strings.NO_DRIVES_SUBTITLE)
        for choice in drives:
            row = Adw.ActionRow(title=GLib.markup_escape_text(choice.label), activatable=True)
            kind = f"{format_size(choice.size_bytes)} · {strings.DRIVE_BUS.get(choice.drive.bus, strings.DRIVE_BUS['other'])}"
            row.set_subtitle(GLib.markup_escape_text(f"{choice.summary}\n{kind}" if choice.summary else kind))
            if choice.size_bytes < needs:
                small = strings.DRIVE_TOO_SMALL.format(name=source.label, size=format_size(needs))
                row.set_subtitle(GLib.markup_escape_text(f"{kind}\n{small}"))
                row.set_sensitive(False)
            row.add_prefix(Gtk.Image(icon_name="media-removable-symbolic"))
            row.add_suffix(Gtk.Image(icon_name="go-next-symbolic"))
            row.connect("activated", lambda _row, c=choice: self.confirm_erase(c))
            self.drives_group.add(row)
            self._drive_rows.append(row)

    def _render_progress(self) -> None:
        flow = self.flow
        medium_text = flow.source.medium_text if flow.source is not None else strings.INSTALLER_TEXT
        stage = medium_text.building if flow.stage is Stage.BUILDING else _STAGE_LABELS[flow.stage]
        if flow.stage is Stage.DOWNLOADING and flow.source is not None:
            stage = strings.STAGE_DOWNLOADING_NAMED.format(name=flow.source.os_name)
        self.stage_label.set_label(stage)
        self.source_label.set_label(flow.source.label if flow.source else "")
        fraction = flow.fraction
        if fraction is not None:
            self.progress_bar.set_fraction(fraction)
        # The build has no single percentage: its phases each count their
        # own steps. Name the phase instead.
        building = flow.stage is Stage.BUILDING
        show_percent = fraction is not None and not building
        self.percent_label.set_label(strings.PROGRESS_PERCENT.format(percent=int(fraction * 100)) if show_percent else "")
        self.detail_label.set_label(self._progress_detail())
        if building:
            self.hint_label.set_label(strings.BUILD_HINT)
        elif isinstance(flow.destination, FileDestination):
            self.hint_label.set_label(strings.PROGRESS_SAVE.format(path=flow.destination.path))
        else:
            self.hint_label.set_label(strings.PROGRESS_KEEP_PLUGGED)
        parts = flow.parts
        now = parts.index(flow.part) if flow.part in parts else -1
        for part, item in self.part_items.items():
            item.set_visible(part in parts)
            if part not in parts:
                continue
            index = parts.index(part)
            state = "done" if index < now else "now" if index == now else "todo"
            self.part_marks[part].set_visible_child_name(state)
            if state == "now":
                self.part_labels[part].add_css_class("heading")
            else:
                self.part_labels[part].remove_css_class("heading")
            state_text = strings.PART_DONE if state == "done" else strings.PART_NOW if state == "now" else None
            item.set_tooltip_text(state_text)
            if state_text:
                self.part_labels[part].update_property([Gtk.AccessibleProperty.DESCRIPTION], [state_text])
            else:
                self.part_labels[part].reset_property(Gtk.AccessibleProperty.DESCRIPTION)
        self.cancel_button.set_sensitive(flow.stage is not Stage.CANCELLING)

    def _progress_detail(self) -> str:
        """The line under the bar: the build phase, or how much is
        downloaded and about how long it takes."""
        flow, progress = self.flow, self.flow.progress
        step = flow.build_step
        if step is not None:
            number, count, phase = step
            name = flow.source.medium_text.packing if phase == "iso" else strings.BUILD_PHASES[phase]
            return strings.PROGRESS_STEP.format(current=number, total=count, name=name)
        if flow.stage is not Stage.DOWNLOADING or progress is None or progress.total <= 0 or progress.unit != "bytes":
            return ""
        parts = [strings.PROGRESS_BYTES.format(current=format_size(progress.current), total=format_size(progress.total))]
        seconds = flow.seconds_left
        if seconds is not None:
            parts.append(strings.TIME_LEFT_SOON if seconds < 60 else strings.time_left(round(seconds / 60)))
        return " · ".join(parts)

    def _set_pulsing(self, pulsing: bool) -> None:
        if pulsing and not self._pulse_id:
            self._pulse_id = GLib.timeout_add(120, self._pulse)
        elif not pulsing and self._pulse_id:
            GLib.source_remove(self._pulse_id)
            self._pulse_id = 0

    def _pulse(self) -> bool:
        self.progress_bar.pulse()
        return GLib.SOURCE_CONTINUE

    def _render_done(self) -> None:
        source = self.flow.source
        try_only = strings.TRY_ONLY if source.may_lack_installer else ""
        if isinstance(self.flow.destination, FileDestination):
            self.done_status.set_title(source.medium_text.done_file)
            saved = strings.DONE_FILE_BODY.format(path=GLib.markup_escape_text(self.flow.destination.path))
            self.done_status.set_description("\n\n".join(filter(None, (saved, try_only))))
            self.docs_link.set_visible(False)
            self.show_file_button.set_visible(True)
        else:
            self.done_status.set_title(strings.DONE_DRIVE_TITLE)
            body = source.medium_text.done_drive.format(name=source.os_name)
            note = source.system.note if source.system is not None else ""
            self.done_status.set_description(GLib.markup_escape_text("\n\n".join(filter(None, (body, try_only, note)))))
            self.docs_link.set_visible(source.from_tunaos)
            self.show_file_button.set_visible(False)

    def _render_error(self) -> None:
        error = self.flow.error
        title, body = error_text(error, self.flow.source, self.flow.part is Part.DOWNLOAD)
        self.error_status.set_title(title)
        self.error_status.set_description(GLib.markup_escape_text(body))
        # A stale image does not get better on a retry right away.
        changed = error is not None and error.kind == "image-changed"
        mismatch = changed or error is not None and error.kind == "image-mismatch"
        self.choose_another_button.set_visible(mismatch)
        # Only a new check helps an image that changed: that is on step 1.
        self.retry_button.set_visible(not changed)
        if mismatch:
            self.retry_button.remove_css_class("suggested-action")
        else:
            self.retry_button.add_css_class("suggested-action")

    def _on_popped(self, _nav, page) -> None:
        if page.get_tag() == "destination" and self.flow.step is Step.DESTINATION:
            self.flow.back()
        elif page.get_tag() == "system" and self.flow.step is Step.CHOOSE and self.flow.selected_listing:
            self.controller.cancel_check()
            self.flow.select_listing("")

    def _on_close_request(self, _window) -> bool:
        """Ask before quitting mid-build/write or mid-migration; True keeps
        the window open."""
        if self._quit_confirmed:
            return False
        if self.migrate.flow.busy:
            body = strings.MIGRATE_QUIT_BODY
        elif self.flow.step is Step.PROGRESS:
            body = strings.QUIT_BODY
        else:
            return False
        dialog = Adw.AlertDialog(heading=strings.QUIT_HEADING, body=body)
        dialog.add_response("keep", strings.QUIT_KEEP)
        dialog.add_response("quit", strings.QUIT)
        dialog.set_response_appearance("quit", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response("keep")
        dialog.set_close_response("keep")

        def responded(_dialog, response):
            if response == "quit":
                self._quit_confirmed = True
                self.close()

        dialog.connect("response", responded)
        self.quit_dialog = dialog
        dialog.present(self)
        return True

    def _on_close_stop_try_vm(self, _window) -> bool:
        if self.try_vm is not None:
            self.try_vm.shutdown()
        return False

    # -- actions -----------------------------------------------------
    def _continue(self) -> None:
        target = self.selected_target()
        if self.flow.catalog is not None and self.selected_desktop() is not None and target is not None:
            self.flow.choose(Source.from_target(self.flow.offered, target))

    def make_usb(self, image: str) -> None:
        """The way on for a system that this computer cannot move to."""
        if self.modes.set(Mode.WRITE):
            self.flow.open_image_target(image, self.platform)

    def show_systems(self) -> None:
        """The systems that are not bootc images, in a dialog on step 1.
        Picking one goes on to step 2, like Continue."""
        dialog = Adw.Dialog(title=strings.SYSTEMS_ROW, content_width=480, content_height=560)
        stack = Gtk.Stack()
        stack.add_named(_loading(), "loading")
        view = Adw.ToolbarView(content=stack)
        view.add_top_bar(Adw.HeaderBar())
        dialog.set_child(view)
        self.systems_dialog, self.system_rows = dialog, []

        def pick(system) -> None:
            if self.flow.step is Step.CHOOSE:
                self.flow.choose(Source.from_system(system))

        def loaded(systems, problem: str) -> None:
            if systems:
                group = Adw.PreferencesGroup(description=strings.SYSTEMS_INTRO)
                for system in sorted(systems, key=lambda s: s.name.casefold()):
                    row = Adw.ActionRow(title=GLib.markup_escape_text(system.name), activatable=True)
                    size = strings.SYSTEM_SIZE.format(size=format_size(system.bytes)) if system.bytes else ""
                    row.set_subtitle(GLib.markup_escape_text(
                        "\n".join(filter(None, (system.summary, " · ".join(filter(None, (system.base, size))))))))
                    if system.experimental:
                        tag = _label(strings.PREVIEW, "caption", "tag", wrap=False)
                        tag.set_valign(Gtk.Align.CENTER)
                        row.add_suffix(tag)
                    row.add_suffix(Gtk.Image(icon_name="go-next-symbolic"))
                    row.connect("activated", lambda _row, s=system: pick(s))
                    group.add(row)
                    self.system_rows.append(row)
                box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, margin_top=12, margin_bottom=24,
                              margin_start=12, margin_end=12)
                box.append(group)
                stack.add_named(_scrolled(box), "list")
                stack.set_visible_child_name("list")
            else:
                stack.add_named(Adw.StatusPage(
                    icon_name="dialog-warning-symbolic" if systems is None else "",
                    title=strings.SYSTEMS_FAILED if systems is None else strings.SYSTEMS_EMPTY,
                    description=GLib.markup_escape_text(problem)), "none")
                stack.set_visible_child_name("none")

        dialog.present(self)
        self.controller.load_systems(loaded)

    def show_own_image(self) -> None:
        """An image that the user types, and the GitHub repository that must
        have signed it. Step 2 comes only after the helper checked that; a
        refusal shows here, so that the user can correct the fields."""
        if self.flow.step is not Step.CHOOSE or self.image_dialog is not None or not self.flow.can_type_image:
            return
        dialog = Adw.Dialog(title=strings.IMAGE_TITLE, content_width=480, content_height=500)
        fields = Adw.PreferencesGroup(description=strings.IMAGE_INTRO)
        self.image_row = Adw.EntryRow(title=strings.IMAGE_ROW)
        self.signer_row = Adw.EntryRow(title=strings.IMAGE_SIGNER_ROW)
        for row in (self.image_row, self.signer_row):
            row.set_input_purpose(Gtk.InputPurpose.URL)
            row.connect("entry-activated", lambda *_: self._check_own_image())
            fields.add(row)
        # ghcr.io/OWNER/NAME names its repository, until the user says otherwise.
        filled = {"now": False, "edited": False}

        def image_typed(*_args) -> None:
            if not filled["edited"]:
                filled["now"] = True
                self.signer_row.set_text(default_signer(self.image_row.get_text().strip()))
                filled["now"] = False

        def signer_typed(*_args) -> None:
            if not filled["now"]:
                filled["edited"] = True

        self.image_row.connect("changed", image_typed)
        self.signer_row.connect("changed", signer_typed)
        self.image_message = _label("")
        self.image_message.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        self.image_check_button = _pill(strings.IMAGE_CHECK, "suggested-action")
        self.image_check_button.connect("clicked", lambda *_: self._check_own_image())
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18, margin_top=12, margin_bottom=24,
                      margin_start=12, margin_end=12)
        for widget in (fields, _label(strings.IMAGE_WARNING, "dim-label"), self.image_message,
                       self.image_check_button):
            box.append(widget)
        view = Adw.ToolbarView(content=_scrolled(box))
        view.add_top_bar(Adw.HeaderBar())
        dialog.set_child(view)

        def closed(closed_dialog) -> None:
            if self.image_dialog is closed_dialog:
                self._close_own_image()

        dialog.connect("closed", closed)
        self.image_dialog = dialog
        self._set_image_message()
        dialog.present(self)
        self.image_row.grab_focus()

    def _check_own_image(self) -> None:
        if not self._image_checking:
            self.controller.open_image(self.image_row.get_text().strip(), self.signer_row.get_text().strip())

    def _set_image_message(self, text: str = "", checking: bool = False) -> None:
        self._image_checking = checking
        self.image_message.set_label(text)
        self.image_message.set_visible(bool(text))
        if checking:
            self.image_message.remove_css_class("error")
        else:
            self.image_message.add_css_class("error")
        for widget in (self.image_row, self.signer_row, self.image_check_button):
            widget.set_sensitive(not checking)

    def _render_own_image(self, notice: Notice | None) -> bool:
        """Show a notice about a typed image in its open dialog; False when
        the notice is about something else."""
        if notice is Notice.IMAGE_CHECKING:
            self._set_image_message(strings.IMAGE_CHECKING, checking=True)
        elif notice is Notice.IMAGE_REFUSED:
            self._set_image_message(self.flow.link_message)
        else:
            if notice is Notice.LINK_CHECKING:
                self._set_image_message()  # a link replaced the check
            return False
        return True

    def _close_own_image(self) -> None:
        """Closing the dialog also stops its check: nothing may be selected
        after the user went away."""
        dialog, self.image_dialog = self.image_dialog, None
        if self._image_checking:
            self._image_checking = False
            self.controller.cancel_check()
        if dialog is not None:
            dialog.force_close()

    def _open_request(self) -> None:
        dialog = Gtk.FileDialog(title=strings.OPEN_REQUEST_TITLE, modal=True)
        json_filter = Gtk.FileFilter(name=strings.REQUEST_FILTER)
        json_filter.add_mime_type("application/json")
        json_filter.add_pattern("*.json")
        filters = Gio.ListStore.new(Gtk.FileFilter)
        filters.append(json_filter)
        dialog.set_filters(filters)

        def opened(dlg, res):
            try:
                gfile = dlg.open_finish(res)
            except GLib.Error:
                return  # dismissed
            self.open_request(gfile.get_path())

        dialog.open(self, None, opened)

    def open_request(self, path: str | None) -> None:
        try:
            if not path:
                raise ValueError("no local path")
            self.flow.remember_request(path)
            source = load_request(path)
        except (OSError, ValueError) as exc:
            self.controller.details.append(f"{path}: {exc}")
            self.toasts.add_toast(Adw.Toast(title=strings.REQUEST_UNREADABLE))
            return
        self.flow.choose(source)

    def confirm_erase(self, choice: DriveChoice) -> None:
        source = self.flow.source
        body = strings.ERASE_BODY_CONTENTS.format(summary=choice.summary) if choice.summary else strings.ERASE_BODY
        if source is not None and source.untested:
            body = f"{strings.ERASE_UNTESTED} {body}"
        if source is not None and source.cell:
            body = f"{body} {strings.ERASE_CELL.format(digest=source.cell_text)}"
        if source is not None and (source.bootables or source.image):
            body = f"{body} {strings.ERASE_BOOTABLES.format(signer=source.signed_by)}"
        if source is not None and source.system is not None:
            origin = strings.ERASE_SYSTEM.format(name=source.label, place=source.system.place)
            body = f"{body} {origin}"
        if source is not None and source.may_lack_installer:
            body = f"{body} {strings.TRY_ONLY}"
        dialog = Adw.AlertDialog(
            heading=strings.ERASE_HEADING.format(name=choice.label, size=format_size(choice.size_bytes)),
            body=body,
        )
        dialog.add_response("cancel", strings.CANCEL)
        dialog.add_response("erase", strings.ERASE)
        dialog.set_response_appearance("erase", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")

        def responded(_dialog, response):
            self.confirm_dialog = None
            if response == "erase" and self.flow.step is Step.DESTINATION:
                self.controller.start(DriveDestination(choice.drive, choice.label))

        dialog.connect("response", responded)
        self.confirm_dialog = dialog
        dialog.present(self)

    def _choose_save_path(self) -> None:
        source = self.flow.source
        dialog = Gtk.FileDialog(title=(source.medium_text if source else strings.INSTALLER_TEXT).save_dialog, modal=True,
                                initial_name=source.save_name if source else "tunaos.iso")
        downloads = GLib.get_user_special_dir(GLib.UserDirectory.DIRECTORY_DOWNLOAD)
        if downloads:
            dialog.set_initial_folder(Gio.File.new_for_path(downloads))

        def saved(dlg, res):
            try:
                gfile = dlg.save_finish(res)
            except GLib.Error:
                return  # dismissed
            if gfile.get_path():
                self.save_to(gfile.get_path())

        dialog.save(self, None, saved)

    def save_to(self, path: str) -> None:
        if self.flow.step is Step.DESTINATION:
            self.controller.start(FileDestination(path))

    def _show_in_files(self) -> None:
        if isinstance(self.flow.destination, FileDestination):
            launcher = Gtk.FileLauncher(file=Gio.File.new_for_path(self.flow.destination.path))
            launcher.open_containing_folder(self, None, None)

    def show_details(self, lines: list[str] | None = None) -> None:
        text = "\n".join(self.controller.details if lines is None else lines) or "—"
        buffer = Gtk.TextBuffer(text=text)
        view = Gtk.TextView(buffer=buffer, editable=False, monospace=True, wrap_mode=Gtk.WrapMode.WORD_CHAR,
                            top_margin=12, bottom_margin=12, left_margin=12, right_margin=12)
        header = Adw.HeaderBar()
        copy = Gtk.Button(icon_name="edit-copy-symbolic", tooltip_text=strings.COPY)

        def copy_text(*_):
            self.get_clipboard().set(text)
            self.toasts.add_toast(Adw.Toast(title=strings.COPIED))

        copy.connect("clicked", copy_text)
        header.pack_start(copy)
        report = Gtk.Button(label=strings.REPORT_BUTTON)
        report.connect("clicked", lambda *_: self.show_report(self.controller.details if lines is None else lines))
        header.pack_end(report)
        toolbar = Adw.ToolbarView(content=Gtk.ScrolledWindow(child=view, vexpand=True))
        toolbar.add_top_bar(header)
        dialog = Adw.Dialog(title=strings.DETAILS_TITLE, child=toolbar, content_width=640, content_height=420)
        dialog.connect("closed", lambda *_: setattr(self, "details_dialog", None))
        self.details_dialog = dialog
        dialog.present(self)

    def show_report(self, lines: list[str]) -> None:
        """Preview the scrubbed diagnostic report; only Save writes it."""
        text = diagnostics.report(self.modes.mode, self.flow, self.migrate.flow, lines)
        view = Gtk.TextView(buffer=Gtk.TextBuffer(text=text), editable=False, monospace=True,
                            wrap_mode=Gtk.WrapMode.WORD_CHAR, top_margin=12, bottom_margin=12,
                            left_margin=12, right_margin=12)
        header = Adw.HeaderBar()
        save = Gtk.Button(label=strings.REPORT_SAVE)
        save.add_css_class("suggested-action")
        # Its messages show here: the dialog covers the window's toasts.
        self.report_toasts = toasts = Adw.ToastOverlay()
        save.connect("clicked", lambda *_: self._choose_report_path(text, toasts))
        header.pack_end(save)
        note = _label(strings.REPORT_NOTE)
        for side in ("top", "bottom", "start", "end"):
            note.set_property(f"margin-{side}", 12)
        toolbar = Adw.ToolbarView(content=Gtk.ScrolledWindow(child=view, vexpand=True))
        toolbar.add_top_bar(header)
        toolbar.add_top_bar(note)
        toasts.set_child(toolbar)
        dialog = Adw.Dialog(title=strings.REPORT_TITLE, child=toasts, content_width=640, content_height=480)
        dialog.connect("closed", lambda *_: setattr(self, "report_dialog", None))
        self.report_dialog = dialog
        dialog.present(self)

    def _choose_report_path(self, text: str, toasts: Adw.ToastOverlay) -> None:
        chooser = Gtk.FileDialog(title=strings.REPORT_TITLE, modal=True, initial_name=strings.REPORT_FILE_NAME)

        def chosen(dlg, res):
            try:
                file = dlg.save_finish(res)
            except GLib.Error as error:
                if not error.matches(Gtk.DialogError.quark(), Gtk.DialogError.DISMISSED):
                    toasts.add_toast(Adw.Toast(title=strings.REPORT_SAVE_FAILED))
                return
            try:
                diagnostics.save(file, text)
            except GLib.Error:
                toasts.add_toast(Adw.Toast(title=strings.REPORT_SAVE_FAILED))
                return
            toasts.add_toast(Adw.Toast(title=strings.REPORT_SAVED))

        chooser.save(self, None, chosen)


_MIGRATE_PAGES = {
    MigrateStep.PROBING: ["m-start"],
    MigrateStep.UNAVAILABLE: ["m-start"],
    MigrateStep.CHOOSE: ["m-start"],
    MigrateStep.CHECKING: ["m-start", "m-review"],
    MigrateStep.REVIEW: ["m-start", "m-review"],
    MigrateStep.CONFIRM: ["m-start", "m-review", "m-confirm"],
    MigrateStep.RUNNING: ["m-running"],
    MigrateStep.DONE: ["m-done"],
    MigrateStep.FAILED: ["m-failed"],
}


# No system is picked yet: the window keeps the person's own accent colour.
_UNBRANDED = (MigrateStep.PROBING, MigrateStep.UNAVAILABLE, MigrateStep.CHOOSE)


class LogoTile(Gtk.Stack):
    """A system's official logo, unchanged, or the letters of its name
    while there is none to show."""

    _textures: ClassVar[dict[str, Gdk.Texture]] = {}  # drawn once: the list is filled again on each search
    _tints: ClassVar[set[str]] = set()

    def __init__(self, loader: logos.LogoLoader | None, size: int,
                 offer: Offer | protocol.Listing | None = None) -> None:
        super().__init__(valign=Gtk.Align.CENTER, halign=Gtk.Align.CENTER, overflow=Gtk.Overflow.HIDDEN,
                         accessible_role=Gtk.AccessibleRole.PRESENTATION)
        self.add_css_class("logo")
        self._loader = loader
        self._link = ""
        self.offer: Offer | None = None
        self._letter = Adw.Avatar(size=size, show_initials=True)
        self._image = Gtk.Image(pixel_size=size)
        self.add_named(self._letter, "letter")
        self.add_named(self._image, "logo")
        if offer is not None:
            self.show_offer(offer)

    def show_offer(self, offer: Offer | protocol.Listing, loader: logos.LogoLoader | None = None) -> None:
        """loader: for a tile that was built before there was one."""
        self._loader = loader or self._loader
        dark = Adw.StyleManager.get_default().get_dark()
        link = offer.logo_dark if dark and offer.logo_dark else offer.logo
        if offer == self.offer and link == self._link:
            return
        self.offer = offer
        self._link = link
        if isinstance(offer, protocol.Listing):
            self._letter.set_text(offer.name[:1])
            self._tint(offer.color)
        else:
            self._letter.set_text(offer.name.split(" (")[0])
        self.set_visible_child_name("letter")
        if link in self._textures:
            self._show(self._textures[link])
        else:
            self._loader.load(link, lambda body: self._loaded(link, body))

    def _tint(self, color: str) -> None:
        """The letter tile in the system's brand colour."""
        for name in [c for c in self._letter.get_css_classes() if c.startswith("tint-")]:
            self._letter.remove_css_class(name)
        name = f"tint-{color[1:].lower()}"
        css = logos.tile_css(color, name)
        if not css:
            return
        if name not in self._tints:
            self._tints.add(name)
            provider = Gtk.CssProvider()
            provider.load_from_data(css.encode(), -1)
            Gtk.StyleContext.add_provider_for_display(
                Gdk.Display.get_default(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        self._letter.add_css_class(name)

    def _show(self, texture: Gdk.Texture) -> None:
        self._image.set_from_paintable(texture)
        self.set_visible_child_name("logo")

    def _loaded(self, link: str, body: bytes) -> None:
        if link != self._link:
            return  # another system since
        texture = logos.texture(link, body)
        if texture is not None:
            self._textures[link] = texture
            self._show(texture)


class MigratePages:
    """The "Move this computer to a new system" pages, rendered from MigrateFlow.
    Tool output stays under "Technical details" and "Show details"."""

    def __init__(self, window: MainWindow, flow: MigrateFlow, controller: MigrateController,
                 try_vm: TryVmController | None = None) -> None:
        """try_vm: set only when the opt-in "Try first" window is on."""
        self.window = window
        self.flow = flow
        self.controller = controller
        self.try_vm = try_vm
        self.try_dialog: Adw.Dialog | None = None
        self._rendered_step: MigrateStep | None = None
        self._showing_backup = False  # the backup widgets are being filled
        self._rendered_offers: list[Offer] | None = None
        self._rendered_gpus: tuple[int, ...] = ()  # the graphics cards the rows warn about
        self._rendered_link: Offer | None = None  # the linked offer the rows were marked for
        self.offer_rows: list[Adw.ActionRow] = []  # in flow.visible_offers order
        self._offer_groups: list[Adw.PreferencesGroup] = []  # the group of each offer row
        self.logos = logos.LogoLoader(lambda done: GLib.idle_add(lambda: done() or GLib.SOURCE_REMOVE))
        self._offer_logos: list[LogoTile] = []  # one for each offer row
        # The picked system's logo, on the pages about it.
        self.picked_logos = [LogoTile(self.logos, 64) for _page_name in ("review", "confirm", "running")]
        self._brand_style = Gtk.CssProvider()
        Gtk.StyleContext.add_provider_for_display(
            Gdk.Display.get_default(), self._brand_style, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        self._brand: str | None = None
        self.window.add_css_class("branded")
        self.nav = Adw.NavigationView()
        self.pages = {
            "m-start": self._build_start(),
            "m-review": self._build_review(),
            "m-confirm": self._build_confirm(),
            "m-running": self._build_running(),
            "m-done": self._build_done(),
            "m-failed": self._build_failed(),
        }
        for page in self.pages.values():
            self.nav.add(page)
        self.nav.replace([self.pages["m-start"]])
        self.nav.connect("popped", self._on_popped)
        flow.connect(self._render)
        flow.connect_log(self._append_log)
        self._render(flow)
        style = Adw.StyleManager.get_default()
        style.connect("notify::dark", lambda *_: self._restyle())
        style.connect("notify::high-contrast", lambda *_: self._restyle())
        window.modes.connect(lambda *_: self._apply_brand())

    # -- page construction -------------------------------------------
    def _build_start(self) -> Adw.NavigationPage:
        self.start_stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE)
        self.start_stack.add_named(_loading(strings.MIGRATE_PROBING), "probing")

        buttons = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, halign=Gtk.Align.CENTER)
        self.write_instead_button = _pill(strings.MODE_WRITE, "suggested-action")
        self.write_instead_button.connect("clicked", lambda *_: self.window.modes.set(Mode.WRITE))
        self.probe_again_button = _pill(strings.TRY_AGAIN)
        self.probe_again_button.connect("clicked", lambda *_: self.controller.probe())
        buttons.append(self.write_instead_button)
        buttons.append(self.probe_again_button)
        self.unavailable_status = Adw.StatusPage(
            icon_name="computer-symbolic", title=strings.MIGRATE_UNAVAILABLE_TITLE, child=buttons)
        self.start_stack.add_named(self.unavailable_status, "unavailable")

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18, margin_top=24, margin_bottom=24,
                      margin_start=12, margin_end=12)
        # After a move that kept the old system: the way back, above the offers.
        self.go_back_group, self.go_back_row, self.remove_row, self.remove_spinner = self.build_way_back()
        box.append(self.go_back_group)
        box.append(_label(strings.MIGRATE_CHOOSE_TITLE, "title-1"))
        box.append(_label(strings.MIGRATE_CHOOSE_DESCRIPTION, "dim-label"))
        # A linked system that this computer cannot move to: why, and the
        # USB stick instead.
        self.usb_only_group = Adw.PreferencesGroup(visible=False)
        self.usb_only_row = Adw.ActionRow()
        self.usb_only_row.add_prefix(Gtk.Image(icon_name="dialog-warning-symbolic"))
        self.usb_only_group.add(self.usb_only_row)
        self.usb_only_button = _pill(strings.MIGRATE_MAKE_USB, "suggested-action")
        self.usb_only_button.set_margin_top(12)
        self.usb_only_button.connect(
            "clicked", lambda *_: self.window.make_usb(self.flow.usb_only_offer.image_ref))
        self.usb_only_group.add(self.usb_only_button)
        box.append(self.usb_only_group)
        # The system that a link named, above the others.
        self.linked_group = Adw.PreferencesGroup(title=strings.MIGRATE_LINKED_GROUP, visible=False)
        box.append(self.linked_group)
        self.offers_group = Adw.PreferencesGroup()
        self.no_offers_row = Adw.ActionRow(title=strings.MIGRATE_NO_OFFERS)
        self.offers_group.add(self.no_offers_row)
        box.append(self.offers_group)
        self.experimental_group = Adw.PreferencesGroup(
            title=strings.MIGRATE_UNTESTED, description=strings.MIGRATE_UNTESTED_DESCRIPTION)
        box.append(self.experimental_group)
        other_computer = Adw.PreferencesGroup(title=strings.FOR_OTHER_COMPUTER)
        self.other_computer_row = Adw.ActionRow(
            title=strings.MODE_WRITE, subtitle=strings.OTHER_COMPUTER_ROW_SUBTITLE, activatable=True)
        self.other_computer_row.add_prefix(Gtk.Image(icon_name="media-removable-symbolic"))
        self.other_computer_row.add_suffix(Gtk.Image(icon_name="go-next-symbolic"))
        self.other_computer_row.connect("activated", lambda *_: self.window.modes.set(Mode.WRITE))
        other_computer.add(self.other_computer_row)
        box.append(other_computer)
        self.start_stack.add_named(_scrolled(box), "choose")

        page, header = _page("m-start", strings.MIGRATE_PAGE_TITLE, self.start_stack, can_pop=False)
        self.back_to_start_button = _start_button(self.window.modes)
        header.pack_start(self.back_to_start_button)
        header.pack_end(_menu_button())
        return page

    def _build_review(self) -> Adw.NavigationPage:
        self.review_stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE)
        self.checking_status = _loading()
        self.checking_status.set_description(strings.MIGRATE_CHECKING_HINT)
        self.checking_bar = Gtk.ProgressBar(show_text=True, visible=False)
        self.checking_status.set_child(Adw.Clamp(maximum_size=360, child=self.checking_bar))
        self.review_stack.add_named(self.checking_status, "checking")

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=24, margin_top=24, margin_bottom=24,
                      margin_start=12, margin_end=12)
        box.append(self.picked_logos[0])
        verdict_group = Adw.PreferencesGroup()
        self.verdict_row = Adw.ActionRow()
        self.verdict_icon = Gtk.Image()
        self.verdict_row.add_prefix(self.verdict_icon)
        verdict_group.add(self.verdict_row)
        self.gpu_row = Adw.ActionRow(title=strings.MIGRATE_GPU_TITLE)
        self.gpu_row.add_prefix(Gtk.Image(icon_name="dialog-warning-symbolic"))
        verdict_group.add(self.gpu_row)
        box.append(verdict_group)
        self.review_usb_button = _pill(strings.MIGRATE_MAKE_USB, "suggested-action")
        self.review_usb_button.connect(
            "clicked", lambda *_: self.window.make_usb(self.flow.selected.image_ref))
        box.append(self.review_usb_button)

        self.hardware_group = Adw.PreferencesGroup()
        self.hardware_row = Adw.ActionRow()
        self.hardware_row.add_prefix(Gtk.Image(icon_name="dialog-warning-symbolic"))
        self.hardware_group.add(self.hardware_row)
        self.hardware_accept = Adw.SwitchRow(title=strings.MIGRATE_HARDWARE_ACCEPT,
                                             subtitle=strings.MIGRATE_HARDWARE_ACCEPT_BODY)
        self.hardware_accept.connect("notify::active", self._on_accept_hardware)
        self.hardware_group.add(self.hardware_accept)
        box.append(self.hardware_group)

        # What the computer check read; see _render_computer().
        self.computer_group = Adw.PreferencesGroup(title=strings.MIGRATE_COMPUTER_TITLE)
        self.refusal_row = Adw.ActionRow(title=strings.MIGRATE_COMPUTER_REFUSALS)
        self.refusal_row.add_prefix(Gtk.Image(icon_name="dialog-error-symbolic"))
        self.warning_row = Adw.ActionRow(title=strings.MIGRATE_COMPUTER_WARNINGS)
        self.warning_row.add_prefix(Gtk.Image(icon_name="dialog-warning-symbolic"))
        self.unread_row = Adw.ActionRow(title=strings.MIGRATE_COMPUTER_UNREAD,
                                        subtitle=strings.MIGRATE_COMPUTER_UNREAD_BODY)
        self.unread_row.add_prefix(Gtk.Image(icon_name="dialog-information-symbolic"))
        for row in (self.refusal_row, self.warning_row, self.unread_row):
            self.computer_group.add(row)
        self.computer_rows: list[Adw.ActionRow] = []
        for title in (strings.MIGRATE_COMPUTER_DISTRO, strings.MIGRATE_COMPUTER_HOST,
                      strings.MIGRATE_COMPUTER_ROOT_FS, strings.MIGRATE_COMPUTER_LUKS,
                      strings.MIGRATE_COMPUTER_LVM, strings.MIGRATE_COMPUTER_ESP):
            row = Adw.ActionRow(title=title)
            self.computer_group.add(row)
            self.computer_rows.append(row)
        box.append(self.computer_group)

        # The one switch choice this app does, under the shared name (#948).
        self.summary_group = Adw.PreferencesGroup(title=strings.MIGRATE_PLAN_TITLE,
                                                  description=strings.SWITCH_MODE_TEXT["keep"][0])
        self.summary_rows: list[Adw.ActionRow] = []
        for icon in ("folder-symbolic", "view-app-grid-symbolic", "system-reboot-symbolic", "edit-undo-symbolic"):
            row = Adw.ActionRow()
            row.add_prefix(Gtk.Image(icon_name=icon))
            self.summary_group.add(row)
            self.summary_rows.append(row)
        box.append(self.summary_group)
        self.try_group = Adw.PreferencesGroup(visible=False)
        try_row = Adw.ActionRow(title=strings.TRY_VM_ROW, subtitle=strings.TRY_VM_ROW_BODY)
        try_row.add_prefix(Gtk.Image(icon_name="computer-symbolic"))
        self.try_button = Gtk.Button(label=strings.TRY_VM_OPEN, valign=Gtk.Align.CENTER)
        self.try_button.connect("clicked", lambda *_: self.show_try_first())
        try_row.add_suffix(self.try_button)
        self.try_group.add(try_row)
        box.append(self.try_group)
        # What the move keeps; see _render_keep().
        self.keep_group = Adw.PreferencesGroup(title=strings.MIGRATE_KEEP_TITLE)
        self.keep_rows: dict[str, Adw.ActionRow] = {}
        for status, title, icon in (
                ("carried", strings.MIGRATE_KEEP_CARRIED, "object-select-symbolic"),
                ("not-carried", strings.MIGRATE_KEEP_NOT_CARRIED, "window-close-symbolic"),
                ("unproven", strings.MIGRATE_KEEP_UNPROVEN, "dialog-warning-symbolic")):
            row = Adw.ActionRow(title=title)
            row.add_prefix(Gtk.Image(icon_name=icon))
            self.keep_group.add(row)
            self.keep_rows[status] = row
        box.append(self.keep_group)
        # What is different on this computer, and what the user decides.
        self.differences_group = Adw.PreferencesGroup(title=strings.MIGRATE_DIFFERENCES_TITLE)
        self.desktop_row = Adw.ActionRow(subtitle=strings.MIGRATE_DESKTOP_CHANGE_BODY)
        self.desktop_row.add_prefix(Gtk.Image(icon_name="video-display-symbolic"))
        self.reset_row = Adw.SwitchRow(subtitle=strings.MIGRATE_RESET_DESKTOP_BODY)
        self.reset_row.connect("notify::active", self._on_reset_desktop)
        self.base_row = Adw.ActionRow(title=strings.MIGRATE_BASE_CHANGE, subtitle=strings.MIGRATE_BASE_CHANGE_BODY)
        self.base_row.add_prefix(Gtk.Image(icon_name="emblem-system-symbolic"))
        for row in (self.desktop_row, self.reset_row, self.base_row):
            self.differences_group.add(row)
        box.append(self.differences_group)
        self.plan_error = _label("", "error", xalign=0)
        box.append(self.plan_error)

        self.technical_label = _label("", "monospace", "caption", xalign=0)
        self.technical_label.set_selectable(True)
        self.technical_label.set_margin_top(6)
        self.technical = _expander(strings.TECHNICAL_DETAILS, self.technical_label)
        box.append(self.technical)
        self.review_stack.add_named(_scrolled(box), "review")

        self.review_continue = _pill(strings.CONTINUE, "suggested-action")
        self.review_continue.set_margin_top(12)
        self.review_continue.set_margin_bottom(12)
        self.review_continue.connect("clicked", lambda *_: self.flow.proceed())
        self.review_title = Adw.WindowTitle()
        page, header = _page("m-review", strings.MIGRATE_PAGE_TITLE, self.review_stack)
        header.set_title_widget(self.review_title)
        self.review_page = page
        view: Adw.ToolbarView = page.get_child()
        view.add_bottom_bar(self.review_continue)
        return page

    def _build_confirm(self) -> Adw.NavigationPage:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=24, margin_top=24, margin_bottom=24,
                      margin_start=12, margin_end=12)
        box.append(self.picked_logos[1])
        self.confirm_body = _label("")
        box.append(self.confirm_body)
        box.append(self._build_backup())
        group = Adw.PreferencesGroup()
        self.confirm_entry = Adw.EntryRow(title=strings.MIGRATE_CONFIRM_ENTRY)
        self.confirm_entry.connect("changed", lambda *_: self._update_confirm())
        self.confirm_entry.connect("entry-activated", lambda *_: self.start())
        group.add(self.confirm_entry)
        box.append(group)
        # Offered, not required: the way back, on paper or on another device.
        sheet = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        sheet.append(_label(strings.SHEET_HINT, "caption", "dim-label"))
        self.sheet_button = _pill(strings.SHEET_SAVE)
        self.sheet_button.connect("clicked", lambda *_: self.save_sheet())
        sheet.append(self.sheet_button)
        box.append(sheet)
        self.start_button = _pill("", "destructive-action")
        self.start_button.connect("clicked", lambda *_: self.start())
        box.append(self.start_button)
        page, _header = _page("m-confirm", strings.MIGRATE_CONFIRM_TITLE, _scrolled(box))
        return page

    def _build_backup(self) -> Gtk.Widget:
        """The power-loss warning and the backup question of the confirm page."""
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=24)
        power = Adw.PreferencesGroup()
        row = Adw.ActionRow(title=strings.POWER_LOSS_TITLE, subtitle=strings.POWER_LOSS_BODY)
        row.add_prefix(Gtk.Image(icon_name="dialog-warning-symbolic"))
        power.add(row)
        box.append(power)

        checklist = Adw.PreferencesGroup(title=strings.BACKUP_TITLE, description=strings.BACKUP_WARNING)
        for number, (title, detail) in enumerate(strings.BACKUP_STEPS, 1):
            row = Adw.ActionRow(title=title, subtitle=detail)
            row.add_prefix(_label(str(number), "numeric", "dim-label"))
            checklist.add(row)
        box.append(checklist)

        answer = Adw.PreferencesGroup()
        self.backup_have, self.backup_waive = Gtk.CheckButton(), Gtk.CheckButton()
        self.backup_waive.set_group(self.backup_have)  # one of the two, and neither at first
        for check, title, subtitle in ((self.backup_have, strings.BACKUP_HAVE, ""),
                                       (self.backup_waive, strings.BACKUP_WAIVE, strings.BACKUP_CONSEQUENCE)):
            check.set_valign(Gtk.Align.CENTER)
            check.update_property([Gtk.AccessibleProperty.LABEL, Gtk.AccessibleProperty.DESCRIPTION],
                                  [title, subtitle])
            check.connect("toggled", self._on_backup)
            row = Adw.ActionRow(title=title, subtitle=subtitle, activatable_widget=check)
            row.add_prefix(check)
            answer.add(row)
        self.backup_where = Adw.EntryRow(title=strings.BACKUP_WHERE)
        self.backup_where.connect("changed", self._on_backup)
        self.backup_opened = Adw.SwitchRow(title=strings.BACKUP_OPENED)
        self.backup_opened.connect("notify::active", self._on_backup)
        answer.add(self.backup_where)
        answer.add(self.backup_opened)
        box.append(answer)
        return box

    def _build_running(self) -> Adw.NavigationPage:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin_start=24, margin_end=24,
                      margin_top=24, margin_bottom=12)
        box.append(self.picked_logos[2])
        self.running_label = _label("", "title-1")
        box.append(self.running_label)
        self.running_bar = Gtk.ProgressBar(margin_top=18)
        box.append(self.running_bar)
        stage_row = Gtk.Box(spacing=6, halign=Gtk.Align.CENTER)
        stage_row.append(Adw.Spinner())
        self.running_stage = _label("", "numeric")
        stage_row.append(self.running_stage)
        box.append(stage_row)
        box.append(_label(strings.MIGRATE_RUNNING_HINT, "caption", "dim-label"))
        self.log_buffer = Gtk.TextBuffer()
        self.log_view = Gtk.TextView(buffer=self.log_buffer, editable=False, monospace=True,
                                     wrap_mode=Gtk.WrapMode.WORD_CHAR, top_margin=12, bottom_margin=12,
                                     left_margin=12, right_margin=12)
        self._log_end = self.log_buffer.create_mark("end", self.log_buffer.get_end_iter(), False)
        scroller = Gtk.ScrolledWindow(child=self.log_view, vexpand=True, height_request=200, margin_top=6)
        scroller.add_css_class("card")
        self.log_expander = _expander(strings.SHOW_DETAILS, scroller)
        self.log_expander.set_margin_top(18)
        box.append(self.log_expander)
        page, _header = _page("m-running", strings.MIGRATE_PAGE_TITLE, Adw.Clamp(maximum_size=600, child=box),
                              can_pop=False)
        return page

    def _build_done(self) -> Adw.NavigationPage:
        buttons = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, halign=Gtk.Align.CENTER)
        reboot = _pill(strings.MIGRATE_REBOOT, "suggested-action")
        reboot.connect("clicked", lambda *_: self.controller.reboot())
        self.restart_later_button = _pill(strings.MIGRATE_RESTART_LATER)
        self.restart_later_button.connect("clicked", lambda *_: self.window.close())
        buttons.append(reboot)
        buttons.append(self.restart_later_button)
        self.done_status = Adw.StatusPage(icon_name="object-select-symbolic", title=strings.MIGRATE_DONE_TITLE,
                                          child=buttons)
        self.done_status.add_css_class("done-page")
        page, _header = _page("m-done", strings.MIGRATE_PAGE_TITLE, self.done_status, can_pop=False)
        return page

    def _build_failed(self) -> Adw.NavigationPage:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, halign=Gtk.Align.CENTER)
        self.failed_retry = _pill(strings.TRY_AGAIN, "suggested-action")
        self.failed_retry.connect("clicked", lambda *_: self.controller.retry())
        self.failed_drop_state = _pill(strings.MIGRATE_DROP_STATE, "destructive-action")
        self.failed_drop_state.connect("clicked", lambda *_: self.confirm_drop_state())
        other = _pill(strings.MIGRATE_OTHER_SYSTEM)
        other.connect("clicked", lambda *_: self.controller.back())
        details = _pill(strings.SHOW_DETAILS)
        details.connect("clicked", lambda *_: self.window.show_details(self.controller.details))
        self.help_button = _pill(strings.HELP_BUTTON)
        self.help_button.connect("clicked", lambda *_: self.show_help())
        self.help_dialog: Adw.Dialog | None = None
        for widget in (self.failed_retry, self.failed_drop_state, other, details, self.help_button):
            box.append(widget)
        self.failed_reason = _label("", "monospace", "caption")
        self.failed_reason.set_selectable(True)
        self.failed_technical = _expander(strings.TECHNICAL_DETAILS, self.failed_reason)
        self.failed_technical.set_halign(Gtk.Align.CENTER)
        self.failed_technical.set_margin_top(12)
        box.append(self.failed_technical)
        self.failed_status = Adw.StatusPage(icon_name="dialog-error-symbolic", child=box)
        page, _header = _page("m-failed", strings.MIGRATE_PAGE_TITLE, self.failed_status, can_pop=False)
        return page

    def build_way_back(self) -> tuple[Adw.PreferencesGroup, Adw.ActionRow, Adw.ActionRow, Adw.Spinner]:
        """"Go back", then "Remove the old system": the same two rows on the
        opening page and on the list of systems."""
        group = Adw.PreferencesGroup(visible=False)
        go_back = Adw.ActionRow(subtitle=strings.MIGRATE_GO_BACK_SUBTITLE, activatable=True)
        go_back.add_prefix(Gtk.Image(icon_name="edit-undo-symbolic"))
        go_back.add_suffix(Gtk.Image(icon_name="go-next-symbolic"))
        go_back.connect("activated", lambda *_: self.confirm_go_back())
        group.add(go_back)
        remove = Adw.ActionRow(subtitle=strings.MIGRATE_REMOVE_SUBTITLE, activatable=True)
        remove.add_prefix(Gtk.Image(icon_name="user-trash-symbolic"))
        spinner = Adw.Spinner(visible=False)  # while the plan is read
        remove.add_suffix(spinner)
        remove.add_suffix(Gtk.Image(icon_name="go-next-symbolic"))
        remove.connect("activated", lambda *_: self.confirm_remove())
        group.add(remove)
        return group, go_back, remove, spinner

    def render_way_back(self, group: Adw.PreferencesGroup, go_back: Adw.ActionRow, remove: Adw.ActionRow,
                         spinner: Adw.Spinner) -> None:
        flow = self.flow
        # Only where the flow accepts the way back: not after the password
        # prompt of a full probe was dismissed, nor during a move.
        shown = flow.way_back_to is not None and flow.step in WAY_BACK_STEPS
        group.set_visible(shown)
        go_back.set_title(GLib.markup_escape_text(flow.go_back_title))
        go_back.set_subtitle(GLib.markup_escape_text(flow.go_back_subtitle))
        idle = not (flow.busy or flow.planning_removal or flow.probing)
        go_back.set_sensitive(idle)
        remove.set_visible(shown and flow.way_back_to.removable)
        remove.set_title(GLib.markup_escape_text(flow.remove_title))
        remove.set_subtitle(GLib.markup_escape_text(flow.remove_subtitle))
        remove.set_sensitive(idle)
        spinner.set_visible(flow.planning_removal or flow.removing)

    # -- the picked system's look ------------------------------------
    def _restyle(self) -> None:
        """Dark or light mode, or high contrast, changed."""
        for tile in [*self._offer_logos, *self.picked_logos]:
            if tile.offer is not None:
                tile.show_offer(tile.offer)
        self._apply_brand()

    def _apply_brand(self) -> None:
        """The picked system's colour is the window's accent from the review
        on. High contrast keeps the person's own colours."""
        style = Adw.StyleManager.get_default()
        offer = self.flow.selected if self.flow.step not in _UNBRANDED else None
        brand = ""
        if offer is not None and self.window.modes.mode is Mode.MIGRATE and not style.get_high_contrast():
            brand = logos.accent_css(offer.color, style.get_dark())
        if brand != self._brand:
            self._brand = brand
            self._brand_style.load_from_data(brand.encode(), -1)

    # -- rendering ---------------------------------------------------
    def _render(self, flow: MigrateFlow) -> None:
        step = flow.step
        if flow.selected is not None:
            for tile in self.picked_logos:
                tile.show_offer(flow.selected)
        self._apply_brand()
        self.render_way_back(self.go_back_group, self.go_back_row, self.remove_row, self.remove_spinner)
        self.back_to_start_button.set_sensitive(not (flow.busy or flow.planning_removal or flow.probing))
        self._sensitize_offers()
        entering = step is not self._rendered_step
        self._rendered_step = step
        name = flow.selected.title if flow.selected else ""
        if step is MigrateStep.PROBING:
            self.start_stack.set_visible_child_name("probing")
        elif step is MigrateStep.UNAVAILABLE:
            self.unavailable_status.set_description(GLib.markup_escape_text(flow.unavailable_message))
            self.probe_again_button.set_visible(flow.unavailable is Unavailable.PERMISSION)
            self.start_stack.set_visible_child_name("unavailable")
        elif step is MigrateStep.CHOOSE:
            refused = flow.usb_only_offer
            self.usb_only_group.set_visible(refused is not None)
            if refused is not None:
                self.usb_only_row.set_title(GLib.markup_escape_text(
                    strings.MIGRATE_USB_ONLY_TITLE.format(name=refused.title)))
                self.usb_only_row.set_subtitle(GLib.markup_escape_text(flow.usb_only_reason))
            self._fill_offers(flow.visible_offers)
            self._sensitize_offers()
            self.start_stack.set_visible_child_name("choose")
        elif step is MigrateStep.CHECKING:
            self.review_title.set_title(name)
            self.review_title.set_subtitle(flow.selected.subtitle)
            self.review_page.set_title(name)
            self.checking_status.set_title(strings.MIGRATE_CHECKING.format(name=name))
            percent = flow.scan_percent
            self.checking_bar.set_visible(percent is not None)
            if percent is not None:
                self.checking_bar.set_fraction(percent / 100)
                self.checking_bar.set_text(strings.MIGRATE_CHECKING_PERCENT.format(percent=percent))
            self.review_stack.set_visible_child_name("checking")
            self.review_continue.set_sensitive(False)
        elif step is MigrateStep.REVIEW:
            if entering:
                self.technical.set_expanded(False)
            self._render_review()
        elif step is MigrateStep.CONFIRM:
            if entering:
                self.confirm_body.set_label(strings.MIGRATE_CONFIRM_BODY.format(name=name, word=name))
                self.start_button.set_label(strings.MIGRATE_START.format(name=name))
                self.confirm_entry.set_text("")
                self._show_backup()
            self._update_confirm()
        elif step is MigrateStep.RUNNING:
            if entering:
                self.running_label.set_label(strings.MIGRATE_RUNNING.format(name=name))
                self.log_buffer.set_text("")
                self.log_expander.set_expanded(False)
            stage = strings.MIGRATE_STAGES[flow.run_stage].format(name=name)
            self.running_stage.set_label(
                strings.PROGRESS_STEP.format(current=flow.run_stage + 1, total=RUN_STAGE_COUNT, name=stage))
            # The first stage reads the image, and the tool says how much.
            part = (flow.scan_percent or 0) / 100 if flow.run_stage == 0 else 0
            self.running_bar.set_fraction((flow.run_stage + part) / RUN_STAGE_COUNT)
        elif step is MigrateStep.DONE:
            body = f"{strings.MIGRATE_DONE_BODY.format(name=name)}\n\n{flow.way_back}"
            self.done_status.set_description(GLib.markup_escape_text(body))
        elif step is MigrateStep.FAILED:
            title, body = flow.failure_text
            self.failed_status.set_title(title)
            self.failed_status.set_description(GLib.markup_escape_text(body))
            self.failed_retry.set_visible(flow.can_retry)
            self.failed_drop_state.set_visible(flow.can_drop_state)
            self.failed_reason.set_label(flow.error)
            self.failed_technical.set_visible(bool(flow.error))
            self.failed_technical.set_expanded(False)
        _navigate(self.nav, self.pages, _MIGRATE_PAGES[step])
        notice = flow.take_notice()
        if notice is not None:
            # Plain text: a notice can name a system as its listing does.
            self.window.toasts.add_toast(Adw.Toast(title=notice, use_markup=False))

    def _sensitize_offers(self) -> None:
        # No new check or move while the old system is being changed.
        idle = not (self.flow.busy or self.flow.planning_removal)
        for row in self.offer_rows:
            row.set_sensitive(idle)
        self.usb_only_button.set_sensitive(idle)

    def _fill_offers(self, offers: list[Offer]) -> None:
        """The system a link named on top, tagged. Then the proven systems;
        the experimental ones last, in their own group and tagged."""
        linked = self.flow.linked_offer
        gpus = self.flow.nvidia_gpus
        if offers == self._rendered_offers and linked is self._rendered_link and gpus == self._rendered_gpus:
            return
        self._rendered_gpus = gpus
        self._rendered_offers = offers
        self._rendered_link = linked
        for row, group in zip(self.offer_rows, self._offer_groups):
            group.remove(row)
        self.offer_rows = []
        self._offer_groups = []
        self._offer_logos = []
        self.no_offers_row.set_visible(not offers)
        self.no_offers_row.set_title(
            strings.NO_ALLOWED_IMAGES if self.flow.none_allowed else strings.MIGRATE_NO_OFFERS)
        # The system on top: the one a link named, else the organization's.
        link = self.flow.top_offer
        self.linked_group.set_title(
            strings.MIGRATE_LINKED_GROUP if linked in offers else strings.MIGRATE_DEFAULT_GROUP)
        self.linked_group.set_visible(link is not None)
        self.offers_group.set_title(strings.MIGRATE_OTHERS_GROUP if link else strings.FOR_THIS_COMPUTER)
        self.offers_group.set_visible(self.flow.shows_offers_group)
        self.experimental_group.set_visible(any(self.flow.experimental(offer) and offer != link for offer in offers))
        for offer in offers:
            row = Adw.ActionRow(title=GLib.markup_escape_text(offer.title), activatable=True)
            # The rule's line first, then what the catalog says about it,
            # then a graphics card that does not match, then the code name in
            # small print.
            warning = self.flow.gpu_warning(offer)
            subtitle = GLib.markup_escape_text(
                "\n".join(line for line in (offer.subtitle, offer.description, warning) if line))
            if offer.code_name:
                small = f"<small>{GLib.markup_escape_text(offer.code_name)}</small>"
                subtitle = f"{subtitle}\n{small}" if subtitle else small
            row.set_subtitle(subtitle)
            logo = LogoTile(self.logos, 40, offer)
            row.add_prefix(logo)
            self._offer_logos.append(logo)
            if linked is not None and offer.id == linked.id:
                tag = _label(strings.MIGRATE_LINKED, "caption", "tag", wrap=False)
                tag.set_valign(Gtk.Align.CENTER)
                row.add_suffix(tag)
            if offer.preview:
                tag = _label(strings.PREVIEW, "caption", "tag", wrap=False)
                tag.set_valign(Gtk.Align.CENTER)
                row.add_suffix(tag)
            if self.flow.experimental(offer):
                tag = _label(strings.MIGRATE_UNTESTED, "caption", "tag", wrap=False)
                tag.set_valign(Gtk.Align.CENTER)
                row.add_suffix(tag)
            if warning:
                row.add_suffix(Gtk.Image(icon_name="dialog-warning-symbolic"))
            row.add_suffix(Gtk.Image(icon_name="go-next-symbolic"))
            row.connect("activated", lambda _row, o=offer: self.controller.select(o))
            group = self.experimental_group if self.flow.experimental(offer) else self.offers_group
            if offer == link:
                group = self.linked_group
            group.add(row)
            row.set_sensitive(not (self.flow.busy or self.flow.planning_removal))
            self.offer_rows.append(row)
            self._offer_groups.append(group)

    def _render_review(self) -> None:
        flow = self.flow
        scan, plan = flow.scan, flow.plan
        name = flow.selected.title if flow.selected else ""
        technical: list[str] = []
        if scan.compatible is None:
            self.verdict_row.set_title(strings.MIGRATE_UNCHECKED)
            plain = scan.error if scan.error == strings.ERROR_HELPER_MISSING else strings.MIGRATE_UNCHECKED_BODY
            self.verdict_row.set_subtitle(GLib.markup_escape_text(plain))
            self.verdict_icon.set_from_icon_name("dialog-warning-symbolic")
            technical.append(scan.error)
        elif scan.compatible and scan.hardware and plan.ok:
            self.verdict_row.set_title(strings.MIGRATE_HARDWARE)
            self.verdict_row.set_subtitle(strings.MIGRATE_HARDWARE_BODY)
            self.verdict_icon.set_from_icon_name("dialog-warning-symbolic")
        elif scan.compatible:
            self.verdict_row.set_title(strings.MIGRATE_COMPATIBLE)
            self.verdict_row.set_subtitle("")
            self.verdict_icon.set_from_icon_name("object-select-symbolic")
        else:
            self.verdict_row.set_title(strings.MIGRATE_INCOMPATIBLE)
            # The check's own reasons, when it named any.
            self.verdict_row.set_subtitle(GLib.markup_escape_text(
                "\n".join((strings.MIGRATE_INCOMPATIBLE_BODY.format(name=name), *scan.reasons))))
            self.verdict_icon.set_from_icon_name("dialog-warning-symbolic")
        if flow.refused and scan.compatible:
            self.verdict_row.set_title(strings.MIGRATE_REFUSED)
            self.verdict_row.set_subtitle(strings.MIGRATE_REFUSED_BODY)
            self.verdict_icon.set_from_icon_name("dialog-warning-symbolic")
        self._render_computer()
        technical.append(flow.preflight_error)
        self.review_usb_button.set_visible(scan.compatible is False)
        warning = flow.gpu_warning(flow.selected) if flow.selected else ""
        self.gpu_row.set_subtitle(GLib.markup_escape_text(warning))
        self.gpu_row.set_visible(bool(warning))
        technical.extend(f"- {reason}" for reason in scan.reasons)
        # What happens to this computer, in plain words; only worth reading
        # when the move can go ahead.
        for row, text in zip(self.summary_rows, flow.summary):
            row.set_title(GLib.markup_escape_text(text.format(name=name)))
        can_move = scan.compatible is True and plan.ok and not flow.refused
        self.summary_group.set_visible(can_move)
        self.try_group.set_visible(self.try_vm is not None and can_move)
        self._render_keep(can_move)
        self._render_differences(can_move)
        self.plan_error.set_label(plan.error if scan.compatible is True else "")
        self.plan_error.set_visible(bool(self.plan_error.get_label()))
        technical.extend(line for line in (plan.text, plan.detail) if line)
        self.technical_label.set_label("\n".join(line for line in technical if line))
        self.technical.set_visible(bool(self.technical_label.get_label()))
        self.review_continue.set_sensitive(flow.can_continue)
        self.review_stack.set_visible_child_name("review")

    def _render_computer(self) -> None:
        """The computer check of a bootc host; a value that could not be read
        shows as unknown."""
        report, error = self.flow.preflight, self.flow.preflight_error
        self.computer_group.set_visible(report is not None or bool(error))
        self.unread_row.set_visible(report is None and bool(error))
        for row, texts in ((self.refusal_row, report.refusals if report else ()),
                           (self.warning_row, report.warnings if report else ())):
            row.set_subtitle(GLib.markup_escape_text("\n".join(texts)))
            row.set_visible(bool(texts))
        for row in self.computer_rows:
            row.set_visible(report is not None)
        if report is None:
            return

        def known(value: str) -> str:
            return strings.MIGRATE_UNKNOWN if value == "unknown" else value

        flags = {True: strings.MIGRATE_YES, False: strings.MIGRATE_NO, None: strings.MIGRATE_UNKNOWN}
        values = (
            known(report.distro),
            strings.MIGRATE_COMPUTER_HOSTS.get(report.host, strings.MIGRATE_UNKNOWN),
            known(report.root_fs),
            flags[report.luks],
            flags[report.lvm],
            strings.MIGRATE_UNKNOWN if report.esp == "unknown"
            else strings.MIGRATE_COMPUTER_ESP_AT.format(path=report.esp),
        )
        for row, value in zip(self.computer_rows, values):
            row.set_subtitle(GLib.markup_escape_text(value))

    def _render_keep(self, visible: bool) -> None:
        flow = self.flow
        self.keep_group.set_visible(visible)
        self.keep_group.set_description(
            strings.MIGRATE_KEEP_TESTED if flow.keep_proven else strings.MIGRATE_KEEP_UNTESTED)
        lines: dict[str, list[str]] = {status: [] for status in self.keep_rows}
        for kind, status in flow.keep_statuses.items():
            text = strings.MIGRATE_KEEP_CLASSES[kind]
            if status == "carried" and kind in strings.MIGRATE_KEEP_LIMITS:
                text = f"{text} ({strings.MIGRATE_KEEP_LIMITS[kind]})"
            lines[status].append(text)
        # No class of the contract: the move never carries these.
        lines["not-carried"].append(flow.lost_programs)
        for status, row in self.keep_rows.items():
            row.set_subtitle(GLib.markup_escape_text("\n".join(lines[status])))
            row.set_visible(bool(lines[status]))

    def _render_differences(self, visible: bool) -> None:
        flow = self.flow
        change = flow.scan.desktop_change
        self.desktop_row.set_visible(change is not None)
        if change is not None:
            self.desktop_row.set_title(GLib.markup_escape_text(
                strings.MIGRATE_DESKTOP_CHANGE.format(old=change.old, new=change.new)))
            self.reset_row.set_title(GLib.markup_escape_text(strings.MIGRATE_RESET_DESKTOP.format(old=change.old)))
            self.reset_row.set_subtitle(GLib.markup_escape_text(
                strings.MIGRATE_RESET_DESKTOP_BODY.format(old=change.old)))
        self.reset_row.set_visible(flow.can_reset_desktop)
        self.reset_row.set_active(flow.reset_desktop)
        self.base_row.set_visible(flow.scan.base_change)
        self.differences_group.set_visible(visible and (change is not None or flow.scan.base_change))
        self.hardware_row.set_title(GLib.markup_escape_text("\n".join(flow.scan.hardware)))
        self.hardware_accept.set_active(flow.accept_hardware)
        self.hardware_group.set_visible(visible and bool(flow.scan.hardware))

    def _on_reset_desktop(self, row: Adw.SwitchRow, _param) -> None:
        if self.flow.step is MigrateStep.REVIEW and row.get_active() != self.flow.reset_desktop:
            self.flow.set_reset_desktop(row.get_active())

    def _on_accept_hardware(self, row: Adw.SwitchRow, _param) -> None:
        if self.flow.step is MigrateStep.REVIEW and row.get_active() != self.flow.accept_hardware:
            self.flow.set_accept_hardware(row.get_active())

    def _show_backup(self) -> None:
        """The widgets take the flow's answer: none for a newly picked system."""
        state = self.flow.backup_state
        where, opened = self.flow.backup_where, self.flow.backup_opened
        self._showing_backup = True
        self.backup_have.set_active(state is BackupState.CONFIRMED)
        self.backup_waive.set_active(state is BackupState.WAIVED)
        self.backup_where.set_text(where)
        self.backup_opened.set_active(opened)
        self._showing_backup = False

    def _on_backup(self, *_args) -> None:
        if self._showing_backup or self.flow.step is not MigrateStep.CONFIRM:
            return
        state = BackupState.NOT_ANSWERED
        if self.backup_have.get_active():
            state = BackupState.CONFIRMED
        elif self.backup_waive.get_active():
            state = BackupState.WAIVED
        self.flow.set_backup(state, self.backup_where.get_text(), self.backup_opened.get_active())

    def _can_start(self) -> bool:
        return (self.flow.step is MigrateStep.CONFIRM and self.flow.backup_answered
                and self.flow.confirmation_matches(self.confirm_entry.get_text()))

    def _update_confirm(self) -> None:
        copy = self.flow.backup_state is BackupState.CONFIRMED
        self.backup_where.set_visible(copy)
        self.backup_opened.set_visible(copy)
        self.start_button.set_sensitive(self._can_start())

    def _append_log(self, line: str) -> None:
        self.log_buffer.insert(self.log_buffer.get_end_iter(), line + "\n")
        self.log_view.scroll_to_mark(self._log_end, 0.0, False, 0.0, 1.0)

    def _on_popped(self, _nav, page) -> None:
        tag, step = page.get_tag(), self.flow.step
        if (tag == "m-review" and step in (MigrateStep.CHECKING, MigrateStep.REVIEW)) or (
                tag == "m-confirm" and step is MigrateStep.CONFIRM):
            self.controller.back()

    # -- actions -----------------------------------------------------
    def _ask_where(self, title: str, name: str, write, toasts: Adw.ToastOverlay) -> None:
        """Ask where to save a file (the portal's file chooser). An error shows
        in `toasts`: the overlay that the person can see."""
        dialog = Gtk.FileDialog(title=title, modal=True, initial_name=name)

        def saved(dlg, res):
            try:
                gfile = dlg.save_finish(res)
            except GLib.Error as error:
                if not error.matches(Gtk.DialogError.quark(), Gtk.DialogError.DISMISSED):
                    toasts.add_toast(Adw.Toast(title=strings.SHEET_SAVE_FAILED))
                return
            write(gfile)

        dialog.save(self.window, None, saved)

    def save_sheet(self) -> None:
        """Ask where to save the go-back sheet."""
        self._ask_where(strings.SHEET_SAVE_DIALOG, strings.SHEET_FILE_NAME, self.write_sheet, self.window.toasts)

    def write_sheet(self, gfile: Gio.File) -> None:
        flow = self.flow
        current = go_back_sheet.current_system(flow.booted or strings.SHEET_CURRENT_UNKNOWN)
        text = go_back_sheet.sheet_text(flow.route, current, flow.selected.title, date.today())
        try:
            gfile.replace_contents(text.encode(), None, False, Gio.FileCreateFlags.NONE, None)
            message = strings.SHEET_SAVED
        except GLib.Error:
            message = strings.SHEET_SAVE_FAILED
        self.window.toasts.add_toast(Adw.Toast(title=message))

    def show_help(self) -> None:
        """Preview the draft of a GitHub issue; the person opens or saves it."""
        if self.flow.step is not MigrateStep.FAILED:
            return
        draft = help_request.build(self.flow)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin_start=12, margin_end=12,
                      margin_top=12, margin_bottom=12)
        box.append(_label(strings.HELP_INTRO))
        account = _label(strings.HELP_NO_ACCOUNT, xalign=0)
        account.set_selectable(True)
        account.set_can_focus(False)  # else it takes the focus and selects all
        box.append(account)
        box.append(_label(strings.HELP_SEND_LATER, xalign=0))
        box.append(_label(strings.HELP_ATTACH, xalign=0))
        self.help_report = _pill(strings.REPORT_BUTTON)
        self.help_report.connect("clicked", lambda *_: self.help_make_report())
        box.append(self.help_report)
        self.help_text = Gtk.TextView(buffer=Gtk.TextBuffer(text=draft.text), editable=False,
                                      wrap_mode=Gtk.WrapMode.WORD_CHAR, top_margin=12, bottom_margin=12,
                                      left_margin=12, right_margin=12)
        self.help_text.add_css_class("card")
        box.append(self.help_text)
        buttons = Gtk.Box(spacing=12, halign=Gtk.Align.CENTER, margin_top=12, margin_bottom=12)
        # The dialog covers the window's toasts: its messages need their own.
        self.help_toasts = toasts = Adw.ToastOverlay()
        self.help_open = _pill(strings.HELP_OPEN, "suggested-action")
        self.help_open.connect("clicked", lambda *_: self._open_issue(draft.url, toasts))
        self.help_save = _pill(strings.HELP_SAVE)
        self.help_save.connect("clicked", lambda *_: self._ask_where(
            strings.HELP_SAVE_DIALOG, strings.HELP_FILE_NAME,
            lambda gfile: self.write_draft(gfile, draft, toasts), toasts))
        buttons.append(self.help_save)
        buttons.append(self.help_open)
        toolbar = Adw.ToolbarView(content=_scrolled(box))
        toolbar.add_top_bar(Adw.HeaderBar())
        toolbar.add_bottom_bar(buttons)
        toasts.set_child(toolbar)
        dialog = Adw.Dialog(title=strings.HELP_TITLE, child=toasts, content_width=640, content_height=600)
        dialog.connect("closed", lambda *_: setattr(self, "help_dialog", None))
        self.help_dialog = dialog
        dialog.present(self.window)

    def help_make_report(self) -> None:
        """The report of this failed move, over the help dialog."""
        self.window.show_report(self.controller.details)

    def _open_issue(self, url: str, toasts: Adw.ToastOverlay) -> None:
        launcher = Gtk.UriLauncher(uri=url)

        def opened(source, res):
            try:
                source.launch_finish(res)
            except GLib.Error as error:
                if not error.matches(Gtk.DialogError.quark(), Gtk.DialogError.DISMISSED):
                    toasts.add_toast(Adw.Toast(title=strings.HELP_OPEN_FAILED))

        launcher.launch(self.window, None, opened)

    def write_draft(self, gfile: Gio.File, draft: help_request.Draft, toasts: Adw.ToastOverlay) -> None:
        try:
            gfile.replace_contents(draft.file_text.encode(), None, False, Gio.FileCreateFlags.NONE, None)
            message = strings.HELP_SAVED
        except GLib.Error:
            message = strings.HELP_SAVE_FAILED
        toasts.add_toast(Adw.Toast(title=message))

    def _changing(self) -> bool:
        flow = self.flow
        return flow.busy or flow.planning_removal or flow.probing

    def confirm_go_back(self) -> None:
        """Ask before going back: it restarts the computer."""
        if (self.flow.way_back_to is None or self.flow.step not in WAY_BACK_STEPS or self.flow.busy
                or self.flow.planning_removal or self.flow.probing):
            return
        dialog = Adw.AlertDialog(heading=self.flow.go_back_heading, body=self.flow.go_back_confirm_body)
        dialog.add_response("cancel", strings.CANCEL)
        dialog.add_response("go-back", strings.MIGRATE_GO_BACK_CONFIRM)
        dialog.set_response_appearance("go-back", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")

        def responded(_dialog, response):
            if response == "go-back" and self.flow.step in WAY_BACK_STEPS and not self._changing():
                self.controller.go_back()

        dialog.connect("response", responded)
        self.go_back_dialog = dialog
        dialog.present(self.window)

    def confirm_remove(self) -> None:
        """Read what removing would delete, then ask: it cannot be undone."""
        way_back = self.flow.way_back_to
        if (way_back is None or not way_back.removable or self.flow.step not in WAY_BACK_STEPS
                or self._changing()):
            return
        self.controller.plan_removal(self._show_removal)

    def _show_removal(self, plan: RemovalPlan | None, problem: str) -> None:
        if self.flow.step not in WAY_BACK_STEPS or self.flow.way_back_to is None or self._changing():
            return
        dialog = Adw.AlertDialog(heading=self.flow.remove_heading,
                                 body=problem if plan is None else strings.MIGRATE_REMOVE_CONFIRM_BODY)
        dialog.add_response("cancel", strings.MIGRATE_REMOVE_CLOSE if plan is None else strings.CANCEL)
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")
        self.remove_dialog = dialog
        if plan is not None:
            self._add_removal_plan(dialog, plan)
        dialog.present(self.window)

    def _add_removal_plan(self, dialog: Adw.AlertDialog, plan: RemovalPlan) -> None:
        """The list of the plan, and the two answers that unlock Remove."""
        def row(title: str, subtitle: str = "") -> Adw.ActionRow:
            return Adw.ActionRow(title=title, subtitle=subtitle, use_markup=False)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        summary = Adw.PreferencesGroup()
        summary.add(row(strings.MIGRATE_REMOVE_OLD_SYSTEM,
                        plan.old_system or strings.MIGRATE_REMOVE_OLD_SYSTEM_UNNAMED))
        summary.add(row(strings.MIGRATE_REMOVE_FREES.format(size=format_size(plan.total_bytes))))
        box.append(summary)
        for title, rows in ((strings.MIGRATE_REMOVE_DELETES,
                             [(path, format_size(size)) for path, size in plan.delete]),
                            (strings.MIGRATE_REMOVE_KEEPS, plan.keep),
                            (strings.MIGRATE_REMOVE_FIRMWARE, [(line, "") for line in plan.firmware])):
            if rows:
                group = Adw.PreferencesGroup(title=title)
                for first, second in rows:
                    group.add(row(first, second))
                box.append(group)

        accept, have, skip = Gtk.CheckButton(), Gtk.CheckButton(), Gtk.CheckButton()
        skip.set_group(have)  # one of the two, and neither at first
        loss = Adw.PreferencesGroup()
        backup = Adw.PreferencesGroup(title=strings.BACKUP_TITLE, description=strings.MIGRATE_REMOVE_BACKUP_NOTE)
        for group, check, title in ((loss, accept, strings.MIGRATE_REMOVE_ACCEPT),
                                    (backup, have, strings.BACKUP_HAVE),
                                    (backup, skip, strings.BACKUP_WAIVE)):
            check.set_valign(Gtk.Align.CENTER)
            check.update_property([Gtk.AccessibleProperty.LABEL], [title])
            answer = row(title)
            answer.set_activatable_widget(check)
            answer.add_prefix(check)
            group.add(answer)
        box.append(loss)
        box.append(backup)
        # One scroller for all of it, so the dialog fits a small window.
        dialog.set_extra_child(Gtk.ScrolledWindow(
            child=box, hscrollbar_policy=Gtk.PolicyType.NEVER, propagate_natural_height=True,
            min_content_height=120, max_content_height=360, vexpand=True))

        dialog.add_response("remove", strings.MIGRATE_REMOVE_CONFIRM)
        dialog.set_response_appearance("remove", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_response_enabled("remove", False)
        for check in (accept, have, skip):
            check.connect("toggled", lambda *_: dialog.set_response_enabled(
                "remove", accept.get_active() and (have.get_active() or skip.get_active())))

        def responded(_dialog, response):
            if response == "remove" and self.flow.step in WAY_BACK_STEPS and not self._changing():
                self.controller.remove_previous(loss_accepted=accept.get_active(),
                                                backup_answered=have.get_active() or skip.get_active())

        dialog.connect("response", responded)
        self.remove_checks = (accept, have, skip)

    def confirm_drop_state(self) -> None:
        """Read what removing the failed attempt would delete, then ask."""
        if not self.flow.can_drop_state or self._changing():
            return
        self.controller.plan_drop_state(self._show_drop_state)

    def _show_drop_state(self, plan: DropStatePlan | None, problem: str) -> None:
        if not self.flow.can_drop_state or self._changing():
            return
        dialog = Adw.AlertDialog(heading=strings.MIGRATE_DROP_STATE_HEADING,
                                 body=problem if plan is None else strings.MIGRATE_DROP_STATE_BODY)
        dialog.add_response("cancel", strings.MIGRATE_DROP_STATE_CLOSE if plan is None else strings.CANCEL)
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")
        self.drop_state_dialog = dialog
        if plan is not None:
            paths = Adw.PreferencesGroup(title=strings.MIGRATE_DROP_STATE_PATHS)
            for path in plan.paths:
                paths.add(Adw.ActionRow(title=path, use_markup=False))
            phrase = Adw.EntryRow(title=strings.MIGRATE_DROP_STATE_ENTRY.format(word=DROP_STATE_CONFIRMATION))
            answer = Adw.PreferencesGroup()
            answer.add(phrase)
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
            box.append(paths)
            box.append(answer)
            dialog.set_extra_child(Gtk.ScrolledWindow(
                child=box, hscrollbar_policy=Gtk.PolicyType.NEVER, propagate_natural_height=True,
                min_content_height=120, max_content_height=360, vexpand=True))
            dialog.add_response("remove", strings.MIGRATE_DROP_STATE_CONFIRM)
            dialog.set_response_appearance("remove", Adw.ResponseAppearance.DESTRUCTIVE)
            dialog.set_response_enabled("remove", False)
            phrase.connect("changed", lambda *_: dialog.set_response_enabled(
                "remove", drop_state_confirmed(phrase.get_text())))

            def responded(_dialog, response):
                if response == "remove":
                    self.controller.drop_state_and_retry(phrase.get_text())

            dialog.connect("response", responded)
            self.drop_state_phrase = phrase
        dialog.present(self.window)

    # -- "Try first" in a window (opt-in; docs/adr/0004) -----------------
    def show_try_first(self) -> None:
        ctl = self.try_vm
        if ctl is None or self.try_dialog is not None:
            return
        ctl.refresh()
        dialog = Adw.Dialog(title=strings.TRY_VM_TITLE, content_width=480, content_height=600)
        self.try_toasts = Adw.ToastOverlay()
        self.try_stack = Gtk.Stack()
        self.try_stack.add_named(self._build_try_unavailable(dialog), "unavailable")
        self.try_stack.add_named(self._build_try_ready(), "ready")
        self.try_toasts.set_child(self.try_stack)
        view = Adw.ToolbarView(content=self.try_toasts)
        view.add_top_bar(Adw.HeaderBar())
        dialog.set_child(view)
        self.try_dialog = dialog
        self._render_try(ctl)
        ctl.connect(self._render_try)

        def closed(_dialog) -> None:
            ctl.disconnect(self._render_try)
            self.try_dialog = None

        dialog.connect("closed", closed)
        dialog.present(self.window)

    def _build_try_unavailable(self, dialog: Adw.Dialog) -> Gtk.Widget:
        """No KVM: say why in plain words and offer the other ways on."""
        self.try_unavailable = Adw.StatusPage(icon_name="dialog-warning-symbolic", title=strings.TRY_VM_UNAVAILABLE)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self.try_keep_button = _pill(strings.TRY_VM_KEEP, "suggested-action")

        def keep(*_args) -> None:
            dialog.close()
            self.flow.proceed()

        self.try_keep_button.connect("clicked", keep)
        box.append(self.try_keep_button)
        self.try_usb_button = _pill(strings.MIGRATE_MAKE_USB)

        def usb(*_args) -> None:
            dialog.close()
            if self.flow.selected is not None:
                self.window.make_usb(self.flow.selected.image_ref)

        self.try_usb_button.connect("clicked", usb)
        box.append(self.try_usb_button)
        group = Adw.PreferencesGroup(margin_top=12)
        self.try_replace_row = Adw.ActionRow(title=strings.TRY_VM_REPLACE, subtitle=strings.TRY_VM_REPLACE_UNAVAILABLE,
                                             sensitive=False)
        group.add(self.try_replace_row)
        box.append(group)
        self.try_unavailable.set_child(Adw.Clamp(maximum_size=360, child=box))
        return _scrolled(self.try_unavailable)

    def _build_try_ready(self) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18, margin_top=18, margin_bottom=24,
                      margin_start=12, margin_end=12)
        privacy = _label(strings.TRY_VM_PRIVACY, "dim-label", xalign=0)
        box.append(privacy)
        self.try_shares_group = Adw.PreferencesGroup(title=strings.TRY_VM_SHARED_TITLE)
        self.try_share_rows: list[Adw.ExpanderRow] = []
        self.try_add_button = Gtk.Button(label=strings.TRY_VM_ADD_FOLDER, valign=Gtk.Align.CENTER)
        self.try_add_button.connect("clicked", lambda *_: self._choose_try_folder())
        self.try_shares_group.set_header_suffix(self.try_add_button)
        box.append(self.try_shares_group)
        self.try_status = _label("", xalign=0)
        box.append(self.try_status)
        buttons = Gtk.Box(spacing=12, halign=Gtk.Align.CENTER)
        self.try_start_button = _pill(strings.TRY_VM_START, "suggested-action")
        self.try_start_button.connect("clicked", lambda *_: self.try_vm.start())
        self.try_stop_button = _pill(strings.TRY_VM_STOP)
        self.try_stop_button.connect("clicked", lambda *_: self.try_vm.stop())
        buttons.append(self.try_start_button)
        buttons.append(self.try_stop_button)
        box.append(buttons)
        return _scrolled(box)

    def _render_try(self, ctl: TryVmController) -> None:
        self.try_stack.set_visible_child_name("ready" if ctl.usable else "unavailable")
        if not ctl.usable:
            self.try_unavailable.set_description(GLib.markup_escape_text(ctl.reason))
            self.try_keep_button.set_sensitive(self.flow.can_continue and "keep" in ctl.choices)
            self.try_usb_button.set_visible("usb" in ctl.choices)
            return
        for row in self.try_share_rows:
            self.try_shares_group.remove(row)
        self.try_share_rows = []
        found = ctl.shares()
        self.try_shares_group.set_description(GLib.markup_escape_text("" if found else strings.TRY_VM_NO_SHARES))
        locked = ctl.active
        for share in found:
            row = Adw.ExpanderRow(title=GLib.markup_escape_text(share.host_path or share.path), sensitive=not locked)
            read_only = Adw.SwitchRow(title=strings.TRY_VM_READ_ONLY, subtitle=strings.TRY_VM_READ_ONLY_BODY,
                                      active=share.read_only)
            read_only.connect("notify::active", self._on_try_read_only, share.tag)
            row.add_row(read_only)
            stop = Adw.ActionRow(title=strings.TRY_VM_STOP_SHARING, subtitle=strings.TRY_VM_STOP_SHARING_BODY,
                                 activatable=True)
            stop.add_css_class("error")
            stop.connect("activated", lambda _row, tag=share.tag: self._on_try_revoke(tag))
            row.add_row(stop)
            self.try_shares_group.add(row)
            self.try_share_rows.append(row)
        self.try_add_button.set_sensitive(not locked)
        blocker = ctl.start_blocker()
        status = {TryState.STARTING: strings.TRY_VM_STARTING, TryState.RUNNING: strings.TRY_VM_RUNNING,
                  TryState.FAILED: ctl.message}.get(ctl.state, blocker or strings.TRY_VM_STOPPED)
        if locked:
            status = f"{status}\n{strings.TRY_VM_SHARES_LOCKED}"
        self.try_status.set_label(status)
        self.try_start_button.set_visible(not locked)
        self.try_start_button.set_sensitive(not blocker)
        self.try_stop_button.set_visible(locked)

    def _try_problem(self, problem: str) -> None:
        if problem:
            self.try_toasts.add_toast(Adw.Toast(title=problem, use_markup=False))
        self._render_try(self.try_vm)

    def _on_try_read_only(self, row: Adw.SwitchRow, _param, tag: str) -> None:
        share = next((s for s in self.try_vm.shares() if s.tag == tag), None)
        if share is not None and share.read_only != row.get_active():
            self._try_problem(self.try_vm.set_read_only(tag, row.get_active()))

    def _on_try_revoke(self, tag: str) -> None:
        self._try_problem(self.try_vm.revoke(tag))

    def _choose_try_folder(self) -> None:
        dialog = Gtk.FileDialog(title=strings.TRY_VM_ADD_FOLDER_TITLE)
        dialog.select_folder(self.window, None, self._on_try_folder_chosen)

    def _on_try_folder_chosen(self, dialog: Gtk.FileDialog, result) -> None:
        try:
            file = dialog.select_folder_finish(result)
        except GLib.Error as error:
            # Closing the chooser is not a problem; any other failure is said in words.
            if not error.matches(Gtk.DialogError.quark(), Gtk.DialogError.DISMISSED):
                self._try_problem(strings.TRY_VM_SHARE_FAILED)
            return
        self._try_problem(self._add_try_folder(file.get_path() if file is not None else None))

    def _add_try_folder(self, path: str | None) -> str:
        """The path goes straight to the rules; they decide whether it may be shared."""
        if path is None:
            return strings.TRY_VM_SHARE_FAILED
        return self.try_vm.add_folder(path)[1]

    def start(self) -> None:
        if self._can_start():
            self.controller.start(self.confirm_entry.get_text())


def about(window: Gtk.Window, version: str) -> None:
    dialog = Adw.AboutDialog(
        application_name=strings.APP_NAME, application_icon=APP_ID, version=version,
        website="https://tunaos.org", issue_url="https://github.com/tuna-os/escape-hatch/issues",
        license_type=Gtk.License.APACHE_2_0,
    )
    dialog.add_link(strings.SUPPORT_LINK, strings.SUPPORT_URL)
    dialog.present(window)

