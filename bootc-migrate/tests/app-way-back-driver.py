#!/usr/bin/env python3
"""Drive the installed Linux app (org.tunaos.MediaWriter) against the REAL
host, the way a person does.

`move` starts the move: it opens the app with the link a bootables.org
button opens, picks the system that the link marked, reads the review,
waives the backup, types the confirmation and starts. The app's log goes to stdout.

The other actions run on a migrated system: check that the choose page
offers the way back, and activate one of its rows (the row, then the
dialog's button).

Runs inside the Flatpak, on a GTK Broadway display:

    flatpak run --filesystem=/var/tmp --env=GDK_BACKEND=broadway \
        --env=BROADWAY_DISPLAY=:5 --command=python3 org.tunaos.MediaWriter \
        /var/tmp/app-way-back-driver.py {probe|go-back|remove} --out DIR
        /var/tmp/app-way-back-driver.py move --image REF --out DIR

Prints one RESULT line: `RESULT ok <detail>` or `RESULT fail <detail>`.
`go-back` ends when the app has started `bootc-rebase undo --reboot`, or
`rollback --reboot` after a move from ostree to composefs; the
host then restarts, so the harness checks the old system after the reboot.
`move` ends on the app's last page; the harness restarts the host.
"""

import argparse
import os
import sys
import time
from urllib.parse import quote

sys.path.append("/app/share/tunaos-media-writer")
os.environ.setdefault("GSK_RENDERER", "cairo")

import gi  # noqa: E402

gi.require_version("Graphene", "1.0")
from gi.repository import GLib, Graphene  # noqa: E402
from tunaos_media_writer.app import Application  # noqa: E402
from tunaos_media_writer.migrate import CONFIRM_WORD, MigrateStep  # noqa: E402
from tunaos_media_writer.modes import Mode  # noqa: E402
from tunaos_media_writer.window import Gtk  # noqa: E402

TIMEOUT = 180
CHECK_TIMEOUT = 1200  # reads the target image over the network
MOVE_TIMEOUT = 5400  # pulls and installs it
WAY_BACK_LOOKUP_TIMEOUT = 30  # the start page asks `bootc-rebase status`


def capture(window, path: str) -> None:
    context = GLib.MainContext.default()
    deadline = time.monotonic() + 5
    while True:
        width, height = window.get_width(), window.get_height()
        snapshot = Gtk.Snapshot()
        Gtk.WidgetPaintable.new(window).snapshot(snapshot, width, height)
        node = snapshot.to_node()
        if node is not None or time.monotonic() > deadline:
            break
        context.iteration(False)
        time.sleep(0.02)
    if node is None:
        return
    bounds = Graphene.Rect().init(0, 0, width, height)
    texture = window.get_native().get_renderer().render_texture(node, bounds)
    texture.save_to_png(path)
    print(f"screenshot {path}", flush=True)


def settled():
    """A wait that lets a page change finish, for the screenshot."""
    end = time.monotonic() + 1
    return lambda: time.monotonic() > end


def scroll_to_bottom(dialog):
    """Scroll the scroller of the dialog's extra child to its end."""
    scroller = dialog.get_extra_child()
    yield settled()  # the scroller has its size only after a layout
    adjustment = scroller.get_vadjustment()
    adjustment.set_value(adjustment.get_upper() - adjustment.get_page_size())
    yield settled()


def dialog_shot(win, out: str, name: str, against: str = "app-choose.png"):
    """Capture the window with its open dialog as `name`. With no browser on
    the display, a frame can be seconds late (run 52783029080: the picture was
    the page behind the dialog), so wait until it differs from `against`
    (app-choose.png, or the dialog's top when the shot is of its bottom)."""
    path = os.path.join(out, name)
    with open(os.path.join(out, against), "rb") as page:
        behind = page.read()
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        win.queue_draw()
        yield settled()
        capture(win, path)
        with open(path, "rb") as picture:
            if picture.read() != behind:
                return
    print(f"{name} does not show the dialog", flush=True)


def move(app, out: str, result: dict):
    """The link opened "Move this computer" already: from the marked row to
    the last page. A step may be a (condition, seconds) pair."""
    win = app.window
    migrate = win.migrate
    flow = migrate.flow
    migrate.log_buffer.connect("insert-text", lambda _buffer, _at, text, _length: print(text, end="", flush=True))

    def shot(name: str) -> None:
        capture(win, os.path.join(out, f"app-move-{name}.png"))

    yield lambda: flow.step is not MigrateStep.PROBING
    if flow.step is not MigrateStep.CHOOSE:
        result["fail"] = f"probe ended at {flow.step.value}: {flow.unavailable_message if flow.unavailable else ''}"
        return
    if win.modes.mode is not Mode.MIGRATE:
        result["fail"] = "the link did not open the move"
        return
    yield settled()
    shot("choose")
    offer = flow.linked_offer
    if offer is None:
        result["fail"] = "the link marked no system"
        return
    print(f"the link marked: {offer.title} ({flow.effective_image_ref(offer)})", flush=True)
    migrate.offer_rows[flow.visible_offers.index(offer)].emit("activated")
    yield lambda: flow.step is not MigrateStep.CHECKING, CHECK_TIMEOUT
    yield settled()
    shot("review")
    if not migrate.review_continue.get_sensitive():
        result["fail"] = f"the review does not let the move go on: {flow.scan} {flow.plan}"
        return
    migrate.review_continue.emit("clicked")
    yield lambda: flow.step is MigrateStep.CONFIRM
    if migrate.start_button.get_sensitive():
        result["fail"] = "the start button works before the confirmation is typed"
        return
    migrate.confirm_entry.set_text(CONFIRM_WORD)
    # The page also asks for a backup. This throwaway VM has none: waive it.
    migrate.backup_waive.set_active(True)
    yield migrate.start_button.get_sensitive
    yield settled()
    shot("confirm")
    migrate.start_button.emit("clicked")
    yield lambda: flow.step is not MigrateStep.CONFIRM
    yield lambda: flow.step is not MigrateStep.RUNNING, MOVE_TIMEOUT
    yield settled()
    shot("end")
    if flow.step is MigrateStep.DONE:
        result["ok"] = f"moved to {offer.title}"
    else:
        print("\n".join(migrate.controller.details[-40:]), flush=True)
        result["fail"] = f"the move ended at {flow.step.value}: {flow.error}"


def scenario(app, action: str, out: str, result: dict):
    win = app.window
    migrate = win.migrate
    flow = migrate.flow
    notices = []
    add_toast = win.toasts.add_toast

    def record(toast):
        notices.append(toast.get_title())
        add_toast(toast)

    win.toasts.add_toast = record
    # No mode takes a click until the organization's policy is read. An earlier
    # ask opens nothing and probes nothing, and the app stays at "probing".
    yield lambda: win.flow.rules.loaded
    # The start page's lookup (`bootc-rebase status`, no password) starts when
    # the policy loads and has no flag for its end: wait for its answer.
    # `bootc-rebase status` cannot report a way back after ostree to ostree.
    lookup_end = time.monotonic() + WAY_BACK_LOOKUP_TIMEOUT
    yield lambda: migrate.flow.way_back_to is not None or time.monotonic() > lookup_end
    yield settled()
    # A fresh install asks first about the funnel: its modal dialog would cover
    # the pictures.
    funnel = getattr(win, "funnel_dialog", None)
    if funnel is not None and funnel.get_mapped():
        funnel.close()
        yield lambda: not funnel.get_mapped()
        yield settled()
    capture(win, os.path.join(out, "app-start.png"))
    start_way_back = migrate.flow.way_back_to
    if start_way_back is None:
        print("start page: the status reports no way back; checked after the probe", flush=True)
    else:
        rows = win.start_way_back
        if not rows[0].get_visible() or not rows[1].get_visible():
            result["fail"] = "the start page hides the way back that the status reports"
            return
        if rows[2].get_visible() != start_way_back.removable:
            result["fail"] = "the start page's Remove the old system row does not follow what the way back allows"
            return
        print(f"start go-back row: {rows[1].get_title()}", flush=True)
        if rows[2].get_visible():
            print(f"start remove row: {rows[2].get_title()}", flush=True)
    win.modes.set(Mode.MIGRATE)
    migrate.controller.enter()
    yield lambda: flow.step not in (MigrateStep.PROBING,)
    if flow.step is not MigrateStep.CHOOSE:
        reason = flow.unavailable_message if flow.unavailable else ""
        result["fail"] = f"probe ended at {flow.step.value}: {reason}"
        return
    if start_way_back is None and flow.way_back_to is not None and flow.way_back_to.command != "bootc-rollback":
        # Only ostree to ostree (`bootc-rollback`) has no way back in the status.
        result["fail"] = f"the start page found no way back, but the probe did: {flow.way_back_to.command}"
        return
    capture(win, os.path.join(out, "app-choose.png"))
    if flow.way_back_to is None or not migrate.go_back_group.get_visible():
        result["fail"] = "the choose page offers no way back"
        return
    print(f"go-back row: {migrate.go_back_row.get_title()}", flush=True)
    print(f"remove row: {migrate.remove_row.get_title()}", flush=True)
    if action == "probe":
        # The dialog's picture is taken here: `go-back` restarts the host, and
        # the old system may not see the files of this one.
        migrate.go_back_row.emit("activated")
        yield lambda: getattr(migrate, "go_back_dialog", None) is not None
        yield from dialog_shot(win, out, "app-go-back-dialog.png")
        migrate.go_back_dialog.force_close()
        yield settled()
        if flow.going_back:
            result["fail"] = "closing the dialog started the way back"
            return
        result["ok"] = f"way back offered: {migrate.go_back_row.get_title()}"
        return
    if action == "go-back":
        migrate.go_back_row.emit("activated")
        yield lambda: getattr(migrate, "go_back_dialog", None) is not None
        # The dialog's answer starts the command at once. Say so before the main
        # loop runs again: `rollback` can restart the host within one look
        # (run 52795296704).
        command = flow.way_back_to.command
        migrate.go_back_dialog.emit("response", "go-back")
        if flow.going_back:
            started = "bootc rollback" if command == "bootc-rollback" else f"bootc-rebase {command} --reboot"
            print(f"go-back started: {started}", flush=True)
        migrate.go_back_dialog.force_close()
        # Success restarts the host; a failure clears going_back with a notice.
        yield lambda: not flow.going_back
        result["fail"] = f"go back failed: {notices[-1] if notices else 'no notice'}"
        return
    if action == "remove":
        migrate.remove_row.emit("activated")
        # The app reads the plan first. No dialog after that: a notice says why.
        yield lambda: not flow.planning_removal
        dialog = getattr(migrate, "remove_dialog", None)
        if dialog is None:
            result["fail"] = f"no remove dialog: {notices[-1] if notices else 'no notice'}"
            return
        yield from dialog_shot(win, out, "app-remove-dialog.png")
        if not dialog.has_response("remove"):  # refused, or no plan
            result["fail"] = f"remove is not offered: {dialog.get_body()}"
            return
        # The plan and the answers sit in one scroller capped in height: the
        # first picture ends above the kept paths, the loss and the backup.
        yield from scroll_to_bottom(dialog)
        yield from dialog_shot(win, out, "app-remove-dialog-bottom.png", against="app-remove-dialog.png")
        # Cancel first: nothing starts, and the way back is still offered.
        dialog.emit("response", "cancel")
        dialog.force_close()
        yield settled()
        if flow.removing or flow.planning_removal:
            result["fail"] = "cancelling the dialog started the removal"
            return
        if flow.way_back_to is None or not migrate.go_back_group.get_visible():
            result["fail"] = "cancelling the dialog took away the way back"
            return
        first = dialog
        migrate.remove_row.emit("activated")
        yield lambda: not flow.planning_removal
        dialog = getattr(migrate, "remove_dialog", None)
        if dialog is None or dialog is first or not dialog.has_response("remove"):
            result["fail"] = f"remove is not offered again: {notices[-1] if notices else 'no notice'}"
            return
        accept, have_backup, _skip = migrate.remove_checks
        if dialog.get_response_enabled("remove"):
            result["fail"] = "the remove button works before any answer"
            return
        accept.set_active(True)
        if dialog.get_response_enabled("remove"):
            result["fail"] = "the remove button works without a backup answer"
            return
        have_backup.set_active(True)
        if not dialog.get_response_enabled("remove"):
            result["fail"] = "the remove button stays off after both answers"
            return
        dialog.emit("response", "remove")
        dialog.force_close()
        yield lambda: flow.removing or notices
        yield lambda: not flow.removing
        capture(win, os.path.join(out, "app-after-remove.png"))
        if flow.way_back_to is None and not migrate.go_back_group.get_visible():
            result["ok"] = f"removed: {notices[-1] if notices else ''}"
        else:
            result["fail"] = f"remove failed: {notices[-1] if notices else 'no notice'}"
        return


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("probe", "go-back", "remove", "move"))
    parser.add_argument("--image", help="move: the image that the link names")
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    if (args.action == "move") != bool(args.image):
        parser.error("--image goes with move, and move needs it")
    os.makedirs(args.out, exist_ok=True)
    app = Application()
    result: dict = {}
    state = {"steps": None, "wait": None, "deadline": 0.0}

    def tick() -> bool:
        if app.window is None:
            return GLib.SOURCE_CONTINUE
        if state["steps"] is None:
            # No browser watches the Broadway display, so no frame ticks and
            # an animation never ends: a page change would show the old page.
            Gtk.Settings.get_default().set_property("gtk-enable-animations", False)
            state["steps"] = (move(app, args.out, result) if args.action == "move"
                              else scenario(app, args.action, args.out, result))
            state["deadline"] = time.monotonic() + TIMEOUT
        try:
            wait = state["wait"]
            if wait is not None and not wait():
                if time.monotonic() > state["deadline"]:
                    result.setdefault("fail", f"timed out at {app.window.migrate.flow.step.value}")
                    app.quit()
                    return GLib.SOURCE_REMOVE
                return GLib.SOURCE_CONTINUE
            step = next(state["steps"])
            state["wait"], seconds = step if isinstance(step, tuple) else (step, TIMEOUT)
            state["deadline"] = time.monotonic() + seconds
        except StopIteration:
            app.quit()
            return GLib.SOURCE_REMOVE
        except Exception as exc:  # noqa: BLE001 - report and exit non-zero
            import traceback

            traceback.print_exc()
            result["fail"] = f"{type(exc).__name__}: {exc}"
            app.quit()
            return GLib.SOURCE_REMOVE
        return GLib.SOURCE_CONTINUE

    GLib.timeout_add(100, tick)
    link = [f"tunaos-media-writer://migrate?image={quote(args.image, safe='')}"] if args.image else []
    app.run([sys.argv[0], *link])
    if "ok" in result:
        print(f"RESULT ok {result['ok']}", flush=True)
        return 0
    print(f"RESULT fail {result.get('fail', 'no result')}", flush=True)
    return 1


if __name__ == "__main__":
    sys.exit(main())
