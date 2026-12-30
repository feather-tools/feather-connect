"""The dashboard's Data pages, as a viewer sees them in the browser: the datasets at /data, a dataset's slices
and settings, a slice's versions, two of them compared, and one record followed by its key.

The dashboard is the scenario's own product (pages/connection_pages.py, `Dashboard`), started on the
scenario's database, the one its dataset is recorded in and `fcon data read` reads into
(pages/data_commands.py).

What the pages hold (openspec/changes/dashboard-pages, design decisions 1 to 4):

- The sidebar's item "Data" leads to a table captioned "Datasets": Dataset (a link to its page), Flow, Slices,
  Newest version, Last changed.
- A dataset's page has the tabs "Slices" and "Settings", a box "Record's key" with a button "Follow record", and
  a table captioned "Slices": Slice (its business name, a link to its page), Version, Records, Last changed.
- A slice's page has a form of two version numbers, "Compare version" and "with", a button "Compare", and a
  table captioned "Versions", newest first: Version, Read, Added, Changed, Deleted, Set aside at read, Deliveries.
- Two versions compared are a table captioned "Between version 1 and version 2" with one body per record: its
  key, what happened to it, then a line per field that differs, with its value at each version. A personal value
  is `****`, and a personal field that differs says "changed".
- A record's page has the tables "The record now" (Field, Value), "On its routes" (Route, Sent as, Destination's id,
  Last outcome, When) and "History" (Version, Slice, Change, What changed, When). A key the dataset never had is
  answered 404 with the dataset's page, whose alert says so.
- The settings are the table of a flow's page (pages/flow_pages.py); a viewer has no Edit in it. An operator's
  row has a link "Edit <setting>", which opens in the row a form with a field labelled as the setting in words
  ("Full comparison schedule") and a button "Save", and, while an operator's value is in force, a button "Use the
  code's value for <setting>". A change that works is answered with the settings page again, with no alert.
- A dataset's page has a table captioned "Triggers" (several-triggers, #207, mockup B): Trigger ("Poll",
  "Webhook", "Full comparison"), Schedule (the schedule's text, "every 1m" or "0 2 * * *", or "Off") and Set by
  ("the flow's code", "the dataset's code" or "an operator").

Every route, caption, label, column and text the steps rely on lives here; the steps only ask questions.
"""

from urllib.parse import quote

from pages.connection_pages import SAVE, DashboardScreen

LIST_PATH = "/data"
LIST_CAPTION = "Datasets"
LIST_COLUMNS = {"dataset": "Dataset", "slices": "Slices"}

SLICES_CAPTION = "Slices"
SLICE_COLUMNS = {"slice": "Slice", "version": "Version", "records": "Records"}
KEY_FIELD = "Record’s key"
FOLLOW = "Follow record"

VERSIONS_CAPTION = "Versions"
VERSION_COLUMNS = {"version": "Version", "added": "Added", "changed": "Changed", "deleted": "Deleted"}
FROM_FIELD, TO_FIELD = "Compare version", "with"
COMPARE = "Compare"

COMPARED_CAPTION = "Between version %d and version %d"
HIDDEN = "****"
HIDDEN_CHANGED = "**** changed"

RECORD_CAPTION = "The record now"
RECORD_COLUMNS = {"field": "Field", "value": "Value"}
ROUTES_CAPTION = "On its routes"
ROUTE_COLUMNS = {"route": "Route", "outcome": "Last outcome"}
HISTORY_CAPTION = "History"
HISTORY_COLUMNS = {"version": "Version", "change": "Change"}
APPLIED = "applied"
FAILED_ON_ROUTE = "failed its delivery waits for an operator"  # the outcome of a record whose delivery failed

SETTINGS_TAB = "Settings"
SETTINGS_CAPTION = "Settings"
SETTING_COLUMNS = {"setting": "Setting", "value": "Value in force", "source": "Source"}
SETTINGS_SHOWN = {"tries", "keep-versions"}  # two of a dataset's settings: the table is a dataset's
TRIES = "tries"
COMPARISON_SCHEDULE = "full-comparison-schedule"  # a polled dataset's (#207); "none" switches the comparison off
NO_SCHEDULE = "none"
EDIT = "Edit %s"
USE_THE_CODES = "Use the code's value for %s"

TRIGGERS_CAPTION = "Triggers"
TRIGGER_COLUMNS = {"trigger": "Trigger", "schedule": "Schedule", "set by": "Set by"}
POLL, WEBHOOK, COMPARISON = "Poll", "Webhook", "Full comparison"
OFF = "Off"
FLOWS_CODE, DATASETS_CODE, AN_OPERATOR = "the flow's code", "the dataset's code", "an operator"
TYPOGRAPHIC_APOSTROPHE = "’"  # the page may write "the flow’s code": read as "the flow's code"


def dataset_path(name):
    return "%s/%s" % (LIST_PATH, quote(name))


def _words(text):
    return " ".join(text.split())


class DataPages(DashboardScreen):
    """The pages under the menu's item Data."""

    def __init__(self, world_):
        super().__init__(world_)
        self.compared = None  # the two versions compared last

    # -- going from page to page ------------------------------------------------------------------

    def open(self):
        self._open(LIST_PATH)

    def open_dataset(self, dataset):
        self._open(dataset_path(dataset))

    def _press_link(self, name):
        """The page's one link of exactly this name, in its content, pressed."""
        link = self.page.get_by_role("main").get_by_role("link", name=name, exact=True)
        self._follow(link, "links %r" % name)

    def open_dataset_from_list(self, dataset):
        """From the list open now, the dataset's page."""
        self._press_link(dataset)

    def open_slice(self, dataset, slice_name):
        """The slice's page, from its dataset's."""
        self.open_dataset(dataset)
        self._press_link(slice_name)

    def open_settings(self, dataset):
        """The dataset's settings, from its page's tab."""
        self.open_dataset(dataset)
        self._press_link(SETTINGS_TAB)

    def _press(self, button):
        found = self.page.get_by_role("main").get_by_role("button", name=button, exact=True)
        self._follow(found, "buttons %r" % button)

    def compare(self, dataset, slice_name, first, second):
        """The two versions typed on the slice's page, and compared."""
        self.open_slice(dataset, slice_name)
        self.page.get_by_label(FROM_FIELD, exact=True).fill(str(first))
        self.page.get_by_label(TO_FIELD, exact=True).fill(str(second))
        self._press(COMPARE)
        self.compared = (first, second)

    def follow(self, dataset, key):
        """The record's key typed on the dataset's page, and followed."""
        self.open_dataset(dataset)
        self.page.get_by_label(KEY_FIELD, exact=True).fill(str(key))
        self._press(FOLLOW)

    # -- what the pages show ------------------------------------------------------------------------

    def _shows_problem(self, caption, columns, row):
        """Why the table has not exactly this row, by its columns, if it has not."""
        rows = self._rows(caption, columns)
        if row in (rows or []):
            return None
        return "expected the row %r of %r, shown %r at %s" % (row, caption, rows, self.where())

    def lists_dataset_problem(self, dataset, slices):
        """Why the list does not show the dataset with that many slices, if it does not."""
        return self._shows_problem(LIST_CAPTION, LIST_COLUMNS, {"dataset": dataset, "slices": str(slices)})

    def lists_slice_problem(self, slice_name, version, records):
        """Why the dataset's page does not list the slice at that version with that many records, if it does not."""
        row = {"slice": slice_name, "version": str(version), "records": str(records)}
        return self._shows_problem(SLICES_CAPTION, SLICE_COLUMNS, row)

    def versions_problem(self, expected):
        """Why the slice's page does not list these versions and no other, in this order, if it does not; each is
        its number and its counts of records added, changed and deleted."""
        rows = self._rows(VERSIONS_CAPTION, VERSION_COLUMNS)
        wanted = [{name: str(value) for name, value in zip(VERSION_COLUMNS, each)} for each in expected]
        return None if rows == wanted else "expected %r, shown %r at %s" % (wanted, rows, self.where())

    def _differences(self):
        """Every record the comparison shows: {key: (what happened, {field: (value before, value after)})}."""
        table = self._table(COMPARED_CAPTION % self.compared)
        found = {}
        for body in table.locator("tbody").all():
            rows = [[_words(text) for text in row.locator("th, td").all_inner_texts()]
                    for row in body.locator("tr").all()]  # fmt: skip
            key, change = rows[0][:2]
            found[key] = (change, {field: (before, after) for field, before, after in (row[-3:] for row in rows)})
        return found

    def _compared_problem(self, expected):
        found = self._differences()
        return None if found == expected else "expected %r, shown %r at %s" % (expected, found, self.where())

    def changed_problem(self, key, field, before, after):
        """Why the comparison does not show that field of that record changed so, and nothing else, if it does not."""
        return self._compared_problem({str(key): ("changed", {field: (before, after)})})

    def changed_hidden_problem(self, key, field):
        """Why the comparison does not show the field of the record changed with both values hidden, if it does not."""
        return self._compared_problem({str(key): ("changed", {field: (HIDDEN, HIDDEN_CHANGED)})})

    def none_of_problem(self, texts):
        """Why one of the texts is in the HTML of a page the scenario was answered, if one is."""
        found = [(text, address) for address, html in self.sources for text in texts if text in html]
        return "a page holds what is personal: %r" % found if found else None

    def record_shows_problem(self, key, field, value):
        """Why the page open is not the record's, with that value of the field, if it is not."""
        heading = _words(self.page.get_by_role("heading", level=1).inner_text())
        if heading != "Record %s" % key:
            return "expected the record %s, the page is %r at %s" % (key, heading, self.where())
        return self._shows_problem(RECORD_CAPTION, RECORD_COLUMNS, {"field": field, "value": value})

    def history_problem(self, expected):
        """Why the record's history is not these versions, newest first, each its number and what it did, if it is not."""
        rows = self._rows(HISTORY_CAPTION, HISTORY_COLUMNS)
        wanted = [{"version": str(number), "change": change} for number, change in expected]
        return None if rows == wanted else "expected %r, shown %r at %s" % (wanted, rows, self.where())

    def applied_problem(self, route):
        """Why the record is not shown applied on the route, if it is not."""
        return self._shows_problem(ROUTES_CAPTION, ROUTE_COLUMNS, {"route": route, "outcome": APPLIED})

    def failed_problem(self, route, saying=None):
        """Why the record is not shown failed on the route, followed by why (only `saying`, or nothing), if it is not."""
        outcome = FAILED_ON_ROUTE + ("" if saying is None else " %s" % saying)
        return self._shows_problem(ROUTES_CAPTION, ROUTE_COLUMNS, {"route": route, "outcome": outcome})

    def no_record_problem(self, dataset, key):
        """Why the answer is not a 404 whose alert says the dataset has no record of the key, if it is not."""
        return self._refused_saying(404, (dataset.lower(), "no record %s" % key))

    # -- a dataset's triggers (#207) ----------------------------------------------------------------------

    def _trigger_problem(self, trigger, schedule, set_by):
        """Why the Triggers table has no row of the trigger with that schedule (None: any) and source, if it has not."""
        rows = self._rows(TRIGGERS_CAPTION, TRIGGER_COLUMNS)
        found = [row for row in rows or [] if row["trigger"] == trigger]
        source = found[0]["set by"].replace(TYPOGRAPHIC_APOSTROPHE, "'") if len(found) == 1 else None
        if source == set_by and schedule in (None, found[0]["schedule"]):
            return None
        return "expected the trigger %r, schedule %r, set by %r; the table %r shows %r at %s" % (
            trigger, schedule, set_by, TRIGGERS_CAPTION, rows, self.where())  # fmt: skip

    def shows_poll_problem(self, schedule):
        """Why the page does not show the poll on that schedule, from the flow's code, if it does not."""
        return self._trigger_problem(POLL, schedule, FLOWS_CODE)

    def shows_webhook_problem(self):
        """Why the page does not show the webhook, from the dataset's code, if it does not."""
        return self._trigger_problem(WEBHOOK, None, DATASETS_CODE)

    def shows_comparison_problem(self, schedule, by_operator=False):
        """Why the page does not show the full comparison on that schedule, from the dataset's code or an operator,
        if it does not."""
        return self._trigger_problem(COMPARISON, schedule, AN_OPERATOR if by_operator else DATASETS_CODE)

    def shows_comparison_off_problem(self):
        """Why the page does not show the full comparison as off, set by an operator, if it does not."""
        return self._trigger_problem(COMPARISON, OFF, AN_OPERATOR)

    # -- a dataset's settings ------------------------------------------------------------------------

    def _setting_row(self, setting):
        return self._row(SETTINGS_CAPTION, setting)

    def _changed(self, what):
        """Fails unless the last change was taken: the settings page again, with no alert."""
        if self.response is None or self.response.status != 200 or self.alert() is not None:
            raise AssertionError("%s was not taken: the alert reads %r at %s" % (what, self.alert(), self.where()))

    def change_setting(self, dataset, setting, value):
        """The operator's Edit of the dataset's setting, on its Settings page, filled with the value and saved."""
        self.open_settings(dataset)
        self._follow(self._setting_row(setting).get_by_role("link", name=EDIT % setting, exact=True),
                     "links %r" % (EDIT % setting))  # fmt: skip
        row = self._setting_row(setting)
        field = row.get_by_label(setting.replace("-", " ").capitalize(), exact=True)
        if field.count() != 1:
            raise AssertionError("%d fields for %s (expected 1) at %s" % (field.count(), setting, self.where()))
        field.fill(value)
        self._follow(row.get_by_role("button", name=SAVE, exact=True), "Save buttons of %s" % setting)
        self._changed("%s set to %r" % (setting, value))

    def use_the_codes(self, dataset, setting):
        """The operator's value of the dataset's setting cleared on its Settings page: the code's is in force again."""
        self.open_settings(dataset)
        name = USE_THE_CODES % setting
        self._follow(self._setting_row(setting).get_by_role("button", name=name, exact=True), "buttons %r" % name)
        self._changed("%s cleared" % setting)

    def only_shown_problem(self):
        """Why the page does not list a dataset's settings with nothing to change them by, if it does not."""
        rows = self._rows(SETTINGS_CAPTION, SETTING_COLUMNS) or []
        if not {row["setting"] for row in rows} >= SETTINGS_SHOWN:
            return "expected a dataset's settings, shown %r at %s" % (rows, self.where())
        table = self._table(SETTINGS_CAPTION)
        changes = table.get_by_role("link").count() + table.get_by_role("button").count()
        return "%d links or buttons change a setting at %s" % (changes, self.where()) if changes else None

    def change_refused_problem(self, dataset):
        """Why a change of the dataset's tries, posted without the page's form, is not refused to this role, if it
        is not."""
        fields = {"version": "0", "change": "set", "value": "9"}
        return self._post_by_hand("%s/settings/%s" % (dataset_path(dataset), TRIES), fields)
