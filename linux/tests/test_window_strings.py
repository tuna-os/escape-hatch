"""window.py needs GTK to import, so check its string names without it: a
missing one stops the app on its first screen."""

import re
from pathlib import Path

from tunaos_media_writer import strings

PACKAGE = Path(__file__).resolve().parents[1] / "tunaos_media_writer"


def test_every_string_a_module_uses_exists():
    missing = {f"{path.name}: {name}"
               for path in PACKAGE.glob("*.py")
               for name in re.findall(r"\bstrings\.([A-Z][A-Z0-9_]*)\b", path.read_text(encoding="utf-8"))
               if not hasattr(strings, name)}
    assert not missing


def test_the_review_page_names_the_switch_choice_it_does():
    # The app does one of the three choices, under the shared name (#948).
    source = (PACKAGE / "window.py").read_text(encoding="utf-8")
    named = re.findall(r'\bstrings\.SWITCH_MODE_TEXT\["(\w+)"\]\[(\d)\]', source)
    assert named == [("keep", "0")]
    assert re.search(r"self\.summary_group = Adw\.PreferencesGroup\([^)]*description=strings\.SWITCH_MODE_TEXT",
                     source)
