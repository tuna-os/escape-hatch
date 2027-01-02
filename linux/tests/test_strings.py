"""The general screens name no system: the app offers systems of several
projects, and other projects can ship it. The name appears with the system."""

import os
import re
import xml.etree.ElementTree as ET

from tunaos_media_writer import APP_ID, protocol, strings
from tunaos_media_writer.flow import Source, error_text

# Shown only for a TunaOS system: its name in a list, or after the user picked it.
NAMES_THE_SYSTEM = {"TUNAOS", "SOURCE_LABEL", "OFFER_TITLE_TUNAOS", "OFFER_TITLE_TUNAOS_DISTINCT", "INSTALL_DOCS"}
DATA = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")


def texts(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from texts(item)
    elif isinstance(value, (tuple, list)):
        for item in value:
            yield from texts(item)


def test_only_the_texts_about_a_tunaos_system_name_it():
    naming = {name for name, value in vars(strings).items()
              if name.isupper() and any(strings.TUNAOS in text for text in texts(value))}
    assert naming == NAMES_THE_SYSTEM


def test_the_store_description_names_no_system():
    root = ET.parse(os.path.join(DATA, f"{APP_ID}.metainfo.xml")).getroot()
    shown = [root.findtext("name"), root.findtext("summary"), *root.find("description").itertext()]
    assert not [text for text in shown if strings.TUNAOS in text]


PROMISES_FILES_STAY = re.compile(r"\b(files|settings|data)\b[^.]*\bstay", re.IGNORECASE)


def test_no_text_promises_that_files_stay_before_a_result_is_known():
    promising = {name for name, value in vars(strings).items()
                 if name.isupper() and any(PROMISES_FILES_STAY.search(text) for text in texts(value))}
    assert not promising


def test_the_store_description_promises_no_kept_files():
    root = ET.parse(os.path.join(DATA, f"{APP_ID}.metainfo.xml")).getroot()
    shown = " ".join(root.find("description").itertext())
    assert not PROMISES_FILES_STAY.search(" ".join(shown.split()))


def test_a_download_error_names_the_picked_system():
    error = protocol.Error("network", "No internet.")
    ours = Source(label="TunaOS GNOME", save_name="a.iso", target_id="t")
    other = Source(label="Bazzite", save_name="b.iso", bootables="ublue-os/bazzite")
    assert other.os_name == "Bazzite"
    for source in (ours, other):
        assert source.os_name in error_text(error, source)[0]
    # Nothing is picked while the list of systems loads.
    assert strings.TUNAOS not in error_text(error)[0]


def test_the_base_picker_follows_the_shared_not_tested_label(monkeypatch):
    monkeypatch.setattr(strings, "NOT_TESTED", "Fixture Label")
    assert strings.base_not_tested("Fixture base") == "Fixture base (fixture label)"
