"""The "Get Help" draft of a failed move: the GitHub issue form it prefills,
what it leaves out, and the button that saves it."""

import re
from dataclasses import replace
from pathlib import Path
from unittest.mock import MagicMock
from urllib.parse import parse_qs, unquote_plus, urlsplit

import pytest
from test_go_back_sheet import confirming
from test_migrate import BLUEFIN

from tunaos_media_writer import help_request, strings
from tunaos_media_writer.migrate import CONFIRM_WORD, BackupState, Failure
from tunaos_media_writer.window import Gio, GLib, Gtk, MainWindow, MigratePages

FORM = Path(__file__).resolve().parents[2] / ".github" / "ISSUE_TEMPLATE" / help_request.TEMPLATE
CUSTOM = "ghcr.io/somebody/private-build:latest"
ERROR = "Error: cannot write /home/alice/notes on alice-laptop"


def failed(booted=BLUEFIN, error=ERROR, failure=None, lines=()):
    flow = confirming(booted)
    flow.set_backup(BackupState.WAIVED)
    flow.start(CONFIRM_WORD)
    for line in lines:
        flow.output(line)
    flow.finished(False, error, failure)
    return flow


def query(draft):
    return {key: values[0] for key, values in parse_qs(urlsplit(draft.url).query).items()}


def test_the_link_opens_the_issue_form_of_this_repository():
    draft = help_request.build(failed())
    assert draft.url.startswith("https://github.com/tuna-os/escape-hatch/issues/new?template=newcomer-help.yml&")
    assert FORM.name == "newcomer-help.yml"


def test_the_field_ids_are_those_of_the_form():
    form = FORM.read_text(encoding="utf-8")
    assert tuple(re.findall(r"^ +id: (\S+)$", form, re.MULTILINE)) == help_request.FIELD_IDS
    assert set(query(help_request.build(failed()))) - {"template", "title"} <= set(help_request.FIELD_IDS)
    labels = re.search(r"^labels: \[(.*)\]$", form, re.MULTILINE).group(1)
    assert [label.strip(' "') for label in labels.split(",")] == ["support", "newcomer"]


def test_the_draft_says_what_the_page_said():
    flow = failed(lines=("=== Phase 3: deploy",))
    draft = help_request.build(flow)
    fields = query(draft)
    title, reason = flow.failure_summary
    assert fields["title"] == draft.title == title
    assert fields["app-said"] == f"{title}\n\n{reason}"
    assert fields["old-starts"] == flow.failure_safety
    assert fields["stopped"] == strings.MIGRATE_STAGES[2].format(name=flow.selected.title)
    assert fields["new-system"] == flow.selected.title
    assert all(value in draft.text for value in fields.values() if value != help_request.TEMPLATE)


def test_the_old_system_is_named_from_the_catalog_only():
    flow = failed()
    assert query(help_request.build(flow))["old-system"] == next(
        offer.title for offer in flow.offers if offer.image_ref == BLUEFIN)
    assert query(help_request.build(failed(CUSTOM)))["old-system"] == strings.HELP_CUSTOM_IMAGE
    assert query(help_request.build(failed(None)))["old-system"] == strings.HELP_PACKAGE_SYSTEM


@pytest.mark.parametrize("failure", [None, *Failure])
def test_nothing_from_the_computer_gets_into_the_draft(failure):
    flow = failed(CUSTOM, failure=failure, lines=("pulling for alice from /var/home/alice",))
    draft = help_request.build(flow)
    everything = "\n".join((draft.title, draft.text, draft.file_text, unquote_plus(draft.url)))
    for private in ("alice", "private-build", "somebody", "notes"):
        assert private not in everything


def test_values_are_encoded_and_the_link_stays_short():
    flow = failed()
    flow.selected = replace(flow.selected, image_ref="x.io/a/b:c", display_name="A & B #1? =ä " * 2000)
    draft = help_request.build(flow)
    assert len(draft.url) < help_request.URL_LIMIT
    assert " " not in draft.url and "#" not in draft.url
    assert set(query(draft)) <= {"template", "title", *help_request.FIELD_IDS}
    flow.selected = replace(flow.selected, display_name="A & B #1? =ä", image_ref="x.io/a/b:c")
    assert query(help_request.build(flow))["new-system"] == "A & B #1? =ä"


def said(pages, toasts):
    """The one message in the dialog's overlay. The window's overlay is under
    the dialog, so a message there is hidden."""
    pages.window.toasts.add_toast.assert_not_called()
    toasts.add_toast.assert_called_once()
    return toasts.add_toast.call_args.args[0].get_title()


def saving(path):
    pages, toasts = MagicMock(), MagicMock()
    draft = help_request.build(failed())
    MigratePages.write_draft(pages, Gio.File.new_for_path(str(path)), draft, toasts)
    return draft, said(pages, toasts)


def test_the_draft_is_written_to_the_chosen_file(tmp_path):
    draft, toast = saving(tmp_path / "help.txt")
    assert (tmp_path / "help.txt").read_text(encoding="utf-8") == draft.file_text
    assert toast == strings.HELP_SAVED


def test_a_failed_save_of_the_draft_says_so(tmp_path):
    _draft, toast = saving(tmp_path / "no-such-folder" / "help.txt")
    assert toast == strings.HELP_SAVE_FAILED


def failing(monkeypatch, widget, start, finish, code):
    """Replace a Gtk dialog class by one whose request ends with this error."""
    fake = MagicMock()
    request = fake.return_value
    getattr(request, finish).side_effect = GLib.Error.new_literal(Gtk.DialogError.quark(), "no", code)
    getattr(request, start).side_effect = lambda _parent, _cancel, done: done(request, None)
    monkeypatch.setattr(Gtk, widget, fake)


@pytest.mark.parametrize("code, message", [(Gtk.DialogError.FAILED, strings.HELP_OPEN_FAILED),
                                           (Gtk.DialogError.DISMISSED, None)])
def test_a_browser_that_does_not_open_says_so_in_the_dialog(monkeypatch, code, message):
    failing(monkeypatch, "UriLauncher", "launch", "launch_finish", code)
    pages, toasts = MagicMock(), MagicMock()
    MigratePages._open_issue(pages, help_request.FORM_URL, toasts)
    if message:
        assert said(pages, toasts) == message
    else:
        toasts.add_toast.assert_not_called()


def test_a_file_chooser_error_shows_where_the_caller_says(monkeypatch):
    failing(monkeypatch, "FileDialog", "save", "save_finish", Gtk.DialogError.FAILED)
    pages, toasts, write = MagicMock(), MagicMock(), MagicMock()
    MigratePages._ask_where(pages, "title", "name", write, toasts)
    assert said(pages, toasts) == strings.HELP_SAVE_FAILED
    write.assert_not_called()


def test_the_help_action_previews_the_report_of_the_failed_move():
    pages = MagicMock()
    MigratePages.help_make_report(pages)
    pages.window.show_report.assert_called_once_with(pages.controller.details)


def test_the_instructions_name_the_file_that_the_save_dialog_offers(monkeypatch):
    chooser = MagicMock()
    monkeypatch.setattr(Gtk, "FileDialog", chooser)
    MainWindow._choose_report_path(MagicMock(), "report", MagicMock())
    assert chooser.call_args.kwargs["initial_name"] == strings.REPORT_FILE_NAME
    assert strings.REPORT_FILE_NAME in help_request.build(failed()).file_text


def choosing(monkeypatch, path):
    """Save the report to `path` in the file chooser; the window and the overlay."""
    chooser = MagicMock()
    request = chooser.return_value
    request.save_finish.return_value = Gio.File.new_for_path(str(path))
    request.save.side_effect = lambda _parent, _cancel, done: done(request, None)
    monkeypatch.setattr(Gtk, "FileDialog", chooser)
    window, toasts = MagicMock(), MagicMock()
    MainWindow._choose_report_path(window, "the report", toasts)
    window.toasts.add_toast.assert_not_called()
    toasts.add_toast.assert_called_once()
    return toasts.add_toast.call_args.args[0].get_title()


def test_a_saved_report_says_so_in_its_dialog(monkeypatch, tmp_path):
    assert choosing(monkeypatch, tmp_path / "report.txt") == strings.REPORT_SAVED
    assert (tmp_path / "report.txt").read_text(encoding="utf-8") == "the report"


def test_a_failed_save_of_the_report_says_so_in_its_dialog(monkeypatch, tmp_path):
    assert choosing(monkeypatch, tmp_path / "no-such-folder" / "report.txt") == strings.REPORT_SAVE_FAILED


@pytest.mark.parametrize("code, message", [(Gtk.DialogError.FAILED, strings.REPORT_SAVE_FAILED),
                                           (Gtk.DialogError.DISMISSED, None)])
def test_a_report_chooser_error_shows_in_its_dialog(monkeypatch, code, message):
    failing(monkeypatch, "FileDialog", "save", "save_finish", code)
    window, toasts = MagicMock(), MagicMock()
    MainWindow._choose_report_path(window, "the report", toasts)
    window.toasts.add_toast.assert_not_called()
    if message:
        assert toasts.add_toast.call_args.args[0].get_title() == message
    else:
        toasts.add_toast.assert_not_called()
