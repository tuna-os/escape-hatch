"""The golden path claims no more than it has a record for (#1127)."""
import datetime
import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
MATRIX = ROOT / "docs" / "support-matrix.md"
PATHS = {"windows-keep", "linux-keep-package", "linux-keep-bootc", "macos-usb"}
COLUMNS = ["Path ID", "Path", "Status", "Date", "Machine", "Starting OS", "Go-back result", "Evidence"]


# Where a newcomer first sees each path, and the shared string key or element id
# that puts the "not tested" notice there.
LINUX = ("linux/tunaos_media_writer/window.py", "strings.WARNING_PATH_UNTESTED")
NOTICES = {
    "windows-keep": ("windows/shell/Wootc.Shell/MainWindow.xaml.cs", "SwitchStrings.PathUntestedWarning"),
    "linux-keep-package": LINUX,
    "linux-keep-bootc": LINUX,
    "macos-usb": ("macos/macos-app/Bootsahi/Sources/Bootsahi/Views/ModeChooserView.swift",
                  "SwitchStrings.pathUntestedWarning"),
}
SITE = ("iso-builder/app/public/index.html", 'id="quick-path-untested"')


def featured(text):
    return re.search(r"^Featured desktop ID: `([^`]+)`", text, re.M).group(1)


def rows(text):
    cells = [[c.strip() for c in line.strip("|").split("|")]
             for line in text.splitlines() if line.startswith("|")]
    start = cells.index(COLUMNS) + 2  # skip the header and the rule
    found = []
    for row in cells[start:]:
        if len(row) != len(COLUMNS):
            break
        found.append(dict(zip(COLUMNS, row)))
    return found


def problems(text, catalog):
    found = []
    if featured(text) not in {e["id"] for e in catalog["entries"]}:
        found.append(f"featured desktop {featured(text)} is not in the catalog")
    table = rows(text)
    if sorted(r["Path ID"] for r in table) != sorted(PATHS):
        found.append("the table must list each path once")
    for row in table:
        name, status = row["Path ID"], row["Status"]
        if status == "Not tested":
            continue
        if status != "Passed":
            found.append(f"{name}: status must be 'Passed' or 'Not tested'")
            continue
        for column in ("Path", "Machine", "Starting OS"):
            if not row[column]:
                found.append(f"{name}: passed without {column}")
        try:
            datetime.date.fromisoformat(row["Date"])
        except ValueError:
            found.append(f"{name}: passed without Date (YYYY-MM-DD)")
        if not row["Go-back result"].startswith("Passed"):
            found.append(f"{name}: passed without a passed Go-back result")
        if "](https://" not in row["Evidence"]:
            found.append(f"{name}: passed without an Evidence link")
    return found


def source(rel):
    return (ROOT / rel).read_text(encoding="utf-8")


def unlabelled(text, read=source):
    """The surfaces that must show the notice and do not."""
    untested = [r["Path ID"] for r in rows(text) if r["Status"] == "Not tested"]
    wanted = {NOTICES[path] for path in untested} | ({SITE} if untested else set())
    return sorted(rel for rel, use in wanted if use not in read(rel))


CATALOG = json.loads((ROOT / "catalog" / "catalog.json").read_text(encoding="utf-8"))
GOOD = {
    "Path": "Windows", "Status": "Passed", "Date": "2027-01-02", "Machine": "A PC",
    "Starting OS": "Windows 11", "Go-back result": "Passed", "Evidence": "[run](https://example.org/1)",
}


def page(featured_id="bonito-gnome", **change):
    """A matrix with one passed path, then `change` applied to it."""
    lines = [f"Featured desktop ID: `{featured_id}`", "", "| " + " | ".join(COLUMNS) + " |",
             "|---" * len(COLUMNS) + "|"]
    for path in sorted(PATHS):
        row = {**GOOD, **change} if path == "windows-keep" else {**GOOD, "Status": "Not tested"}
        row["Path ID"] = path
        lines.append("| " + " | ".join(row[c] for c in COLUMNS) + " |")
    return "\n".join(lines)


def test_shipped_matrix_is_honest():
    assert problems(MATRIX.read_text(encoding="utf-8"), CATALOG) == []


def test_a_complete_record_is_accepted():
    assert problems(page(), CATALOG) == []


def test_featured_desktop_must_be_in_the_catalog():
    assert problems(page(featured_id="no-such-desktop"), CATALOG)


@pytest.mark.parametrize("column, value", [
    ("Path", ""), ("Date", ""), ("Date", "soon"), ("Machine", ""), ("Starting OS", ""),
    ("Go-back result", ""), ("Go-back result", "Failed"), ("Evidence", ""), ("Evidence", "seen"),
    ("Status", "Mostly"),
])
def test_a_pass_needs_the_full_record(column, value):
    assert problems(page(**{column: value}), CATALOG)


def test_a_path_cannot_be_left_out():
    text = "\n".join(line for line in page().splitlines() if "macos-usb" not in line)
    assert problems(text, CATALOG)


def test_ci_runs_when_the_matrix_changes():
    workflows = ROOT / ".github" / "workflows"
    filters = (workflows / "pr.yml").read_text(encoding="utf-8")
    catalog = filters.split("        catalog:\n")[1].split("        govulncheck:")[0]
    assert "- 'docs/support-matrix.md'\n" in catalog
    assert '"docs/support-matrix.md"' in (workflows / "catalog.yml").read_text(encoding="utf-8")


def test_untested_paths_are_labelled_where_a_newcomer_starts():
    assert unlabelled(MATRIX.read_text(encoding="utf-8")) == []


def test_an_untested_path_needs_its_notice_and_the_site_notice():
    # Only windows-keep passed in this matrix.
    assert unlabelled(page(), lambda rel: "") == sorted({LINUX[0], NOTICES["macos-usb"][0], SITE[0]})


def test_ci_runs_when_a_notice_surface_changes():
    workflows = ROOT / ".github" / "workflows"
    catalog = source(workflows / "pr.yml").split("        catalog:\n")[1].split("        govulncheck:")[0]
    for rel, _ in [*NOTICES.values(), SITE]:
        assert f"- '{rel}'\n" in catalog
        assert f'"{rel}"' in source(workflows / "catalog.yml")
