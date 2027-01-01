"""The "Get Help" draft of a failed move: a title, a text to save and a link
that opens the GitHub issue form with its fields filled in. No GTK.

Issues are public, so the draft holds only the app's own sentences and names
from the catalog. Nothing that a tool printed (the log, MigrateFlow.error)
and no image reference goes in."""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import quote, urlencode

from . import strings
from .migrate import HostKind, MigrateFlow

ISSUES_URL = "https://github.com/tuna-os/escape-hatch/issues/new"
TEMPLATE = "newcomer-help.yml"  # in .github/ISSUE_TEMPLATE/
FORM_URL = f"{ISSUES_URL}?template={TEMPLATE}"  # short enough to type
# The ids of the form's fields, in its order.
FIELD_IDS = ("stopped", "app-said", "old-starts", "expected", "computer", "old-system", "new-system", "diagnostics")
URL_LIMIT = 6000  # browsers and GitHub refuse much longer links


@dataclass(frozen=True)
class Draft:
    title: str
    text: str  # what the person reads before anything leaves the computer
    url: str

    @property
    def file_text(self) -> str:
        """The saved draft: it is also read without this app."""
        return f"{self.text}\n\n{strings.HELP_NO_ACCOUNT}\n"


def _old_system(flow: MigrateFlow) -> str:
    if flow.host_kind is HostKind.PACKAGE:
        return strings.HELP_PACKAGE_SYSTEM
    return next((offer.title for offer in flow.offers if offer.image_ref == flow.booted), strings.HELP_CUSTOM_IMAGE)


def _url(title: str, values: dict[str, str], limit: int) -> str:
    fields = {"template": TEMPLATE, "title": title[:limit]}
    fields.update((key, value[:limit]) for key, value in values.items())
    return f"{ISSUES_URL}?{urlencode(fields, quote_via=quote)}"


def build(flow: MigrateFlow) -> Draft:
    """The draft for the failed move of this flow."""
    title, reason = flow.failure_summary
    name = flow.selected.title
    values = {
        "stopped": strings.MIGRATE_STAGES[flow.run_stage].format(name=name),
        "app-said": f"{title}\n\n{reason}",
        "old-starts": flow.failure_safety,
        "old-system": _old_system(flow),
        "new-system": name,
    }
    # A listed name has no fixed length: cut the values until the link fits.
    limit = 1000
    while len(url := _url(title, values, limit)) >= URL_LIMIT:
        limit //= 2
    shown = {**values, "diagnostics": strings.HELP_DIAGNOSTICS}
    sections = [f"{strings.HELP_HEADINGS[key]}\n{shown.get(key, strings.HELP_FILL_IN)}" for key in FIELD_IDS]
    text = "\n\n".join((title, *sections, strings.HELP_LINK.format(url=FORM_URL)))
    return Draft(title, text, url)
