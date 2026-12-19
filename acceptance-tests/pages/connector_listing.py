"""The connector packages in use, as an operator lists them (connector-packages, design decisions 6
and 8): `fcon connectors list` on the operator's terminal, and the dashboard's Connectors pages, the
list at /connectors and a package's page at /connectors/<package>/<version>.

Both read the recorded catalog: the connector packages that the latest recorded version of each
flow package uses (pages/connector_project.py records them). The command runs on the scenario's own
database through the connections' page object (pages/connection_commands.py); the pages are the
scenario's own dashboard on that database, an operator signed in (pages/connection_pages.py).

What `fcon connectors list` prints, a block per package, a blank line between two:

    Connector for Till 1.2 (fcon-connector-till), used by shop-flows 1.0
      connection: shop-till
      flows: shop-flows.prices-out
      limits: 100 calls a minute
      reads by: changes since a time
      writes: safe to repeat because it updates by key; deletes applied
      stream invoices: key invoice_id, read by changes since a time, by updated_at
      operation prices: key sku, safe to repeat because it updates by key

With no package in use it prints one line saying so.

What the pages hold:

- The sidebar's item "Connectors", after "Connections", leads to the list; it is marked
  (aria-current) on both pages.
- The list is a table captioned "Connector packages", one row per package in use; its columns are
  Connector (the package shown as "Connector for <System>", a link to its page), Version, Streams
  and Operations (how many), and Used by (the flow packages, "shop-flows 1.0").
- A package's page has the heading "Connector for <System>", a table captioned "About" whose rows
  are headed Version, Package, Connection, Limits, Reads by, Writes, Used by and Flows; a table
  captioned "Streams": Stream, Key, Read by ("changes since a time, by updated_at"); and a table
  captioned "Operations": Operation, Key, Safe to repeat ("because it updates by key").

Every route, caption, column, label and text the steps rely on lives here; the steps only ask
questions.
"""

import re
from urllib.parse import quote, urlparse

from pages.connection_pages import DashboardScreen

# -- the command --------------------------------------------------------------------------

PACKAGE_LINE = re.compile(r"^(?P<display>\S.*) (?P<version>\S+) \((?P<package>[a-z][a-z0-9-]*)\), used by (?P<used_by>.+)$")
DETAIL_LINE = re.compile(r"^  (?P<label>[a-z][^:]*): (?P<text>.+)$")
STREAM_LABEL, OPERATION_LABEL, LIMITS_LABEL = "stream %s", "operation %s", "limits"
READ_BY = "read by %s"  # in a stream's line, after its key
SAFE_TO_REPEAT = "safe to repeat because it %s"  # in an operation's line, after its key

# -- the pages ----------------------------------------------------------------------------

LIST_PATH = "/connectors"
MENU_ITEM = "Connectors"
MENU_BEFORE = "Connections"  # the item it comes after
LIST_CAPTION = "Connector packages"
LIST_COLUMNS = {"connector": "Connector", "version": "Version", "streams": "Streams", "operations": "Operations",
                "used by": "Used by"}  # fmt: skip
ABOUT_CAPTION = "About"
VERSION_ROW, LIMITS_ROW, USED_BY_ROW = "Version", "Limits", "Used by"
STREAMS_CAPTION = "Streams"
STREAM_COLUMNS = {"stream": "Stream", "key": "Key", "read by": "Read by"}
OPERATIONS_CAPTION = "Operations"
OPERATION_COLUMNS = {"operation": "Operation", "key": "Key", "safe to repeat": "Safe to repeat"}
BECAUSE = "because it %s"  # an operation's "Safe to repeat"

# How a limit reads: "100 calls a minute".
LIMIT = "%d calls a %s"


def package_path(package, version):
    """A package's page: /connectors/<package>/<version>."""
    return "%s/%s/%s" % (LIST_PATH, quote(package, safe=""), quote(version, safe=""))


def _words(text):
    return " ".join(text.split())


def _flow_packages(used_by):
    """The flow packages a "used by" text names, without their versions: "shop-flows 1.0, more 2" -> ["shop-flows", "more"]."""
    return [each.split(" ")[0] for each in used_by.split(", ") if each]


class ListedByCommand:
    """One package's block of `fcon connectors list`: its heading's parts, and its detail lines by label."""

    def __init__(self, heading, details):
        self.display = heading["display"]
        self.version = heading["version"]
        self.package = heading["package"]
        self.used_by = heading["used_by"]
        self.details = details

    def __repr__(self):
        return "%s %s (%s), used by %s %r" % (self.display, self.version, self.package, self.used_by, self.details)


def _blocks(output):
    """The packages `fcon connectors list` printed, in order."""
    blocks = []
    for line in output.splitlines():
        heading = PACKAGE_LINE.match(line)
        detail = DETAIL_LINE.match(line)
        if heading:
            blocks.append(ListedByCommand(heading, {}))
        elif detail and blocks:
            blocks[-1].details[detail["label"]] = detail["text"]
    return blocks


class ConnectorsScreen(DashboardScreen):
    """What the two Connectors pages share: the sidebar's item, marked."""

    def menu_problem(self):
        """Why the sidebar does not show Connectors after Connections, marked as the page open."""
        items = [_words(text) for text in self.page.get_by_role("navigation", name="Main").get_by_role("link")
                 .all_inner_texts()]  # fmt: skip
        if MENU_ITEM not in items or MENU_BEFORE not in items or items.index(MENU_ITEM) != items.index(MENU_BEFORE) + 1:
            return "the sidebar's items are %r at %s" % (items, self.where())
        current = self.page.locator("nav[aria-label=Main] [aria-current=page]").all_inner_texts()
        return None if [_words(each) for each in current] == [MENU_ITEM] else "the marked item is %r" % current


class ConnectorsListPage(ConnectorsScreen):
    """/connectors: the connector packages the recorded code uses."""

    def open(self):
        self._go(LIST_PATH)
        if self.response is None or self.response.status != 200:
            raise AssertionError("the Connectors page did not open: %s" % self.where())

    def rows(self):
        """The list's rows, by column, each with the address its package's name leads to (`href`)."""
        rows = self._rows(LIST_CAPTION, LIST_COLUMNS)
        if rows is None:
            raise AssertionError("no table %r at %s" % (LIST_CAPTION, self.where()))
        links = self._table(LIST_CAPTION).locator("tbody tr").all()
        for row, line in zip(rows, links, strict=True):
            link = line.get_by_role("link", name=row["connector"], exact=True)
            row["href"] = urlparse(link.get_attribute("href") or "").path if link.count() == 1 else None
        return rows


class ConnectorPage(ConnectorsScreen):
    """/connectors/<package>/<version>: what one package in use can do, and what uses it."""

    def open(self, href):
        """The package's page, at the address its name in the list leads to."""
        self._go(href)
        if self.response is None or self.response.status != 200:
            raise AssertionError("the package's page did not open: %s" % self.where())

    def heading(self):
        found = self.page.get_by_role("heading", level=1)
        return _words(found.inner_text()) if found.count() == 1 else None

    def about(self):
        """The rows of the table "About", by their headings; None when there is no such table."""
        table = self._table(ABOUT_CAPTION)
        if table.count() != 1:
            return None
        about = {}
        for row in table.locator("tbody tr").all():
            label = row.locator("th")
            if label.count() == 1:
                about[_words(label.inner_text())] = _words(row.locator("td").first.inner_text())
        return about

    def seen(self):
        """What the page shows now, kept: its heading, its tables, the sidebar's problem if any, and where it is."""
        return {
            "heading": self.heading(),
            "about": self.about() or {},
            "streams": self._rows(STREAMS_CAPTION, STREAM_COLUMNS) or [],
            "operations": self._rows(OPERATIONS_CAPTION, OPERATION_COLUMNS) or [],
            "menu": self.menu_problem(),
            "path": urlparse(self.page.url).path,
            "where": self.where(),
        }


class ConnectorListing:
    """The operator's listing of the connector packages in use: by command, then on the dashboard's pages."""

    def __init__(self, world, connections, dashboard, accessibility):
        self.world = world
        self.connections = connections
        self.dashboard = dashboard
        self.accessibility = accessibility
        self.result = None  # what `fcon connectors list` answered
        self.list_page = ConnectorsListPage(world)
        self.package_page = ConnectorPage(world)
        self.list_rows = []  # the list's rows, as the operator saw them
        self.list_menu = None  # why the list's sidebar was wrong, if it was
        self.list_where = None
        self.package_pages = {}  # (shown name, version) -> what its page showed (ConnectorPage.seen)

    def list_by_command(self):
        """`fcon connectors list`, which must end well."""
        self.result = self.connections.list_connectors()
        if not self.result.ended_well():
            raise AssertionError("the connector packages could not be listed: %r" % self.result)

    def open_pages(self):
        """The Connectors page, as an operator opens it, then each package's page by the address its name leads to.

        What each showed is kept, the browser moving on; every page is checked for accessibility
        (pages/accessibility.py), and the step fails on what the check found.
        """
        self.dashboard.sign_in_operator()
        self.list_page.open()
        self.accessibility.check("the Connectors page", self.list_page.page)
        self.list_rows = self.list_page.rows()
        self.list_menu = self.list_page.menu_problem()
        self.list_where = self.list_page.where()
        for row in self.list_rows:
            if row["href"] is not None:
                self.package_page.open(row["href"])
                self.accessibility.check("the page of %s" % row["connector"], self.package_page.page)
                self.package_pages[(row["connector"], row["version"])] = self.package_page.seen()
        problems = self.accessibility.problems()
        if problems:
            raise AssertionError("%d accessibility problem(s):\n  %s" % (len(problems), "\n  ".join(problems)))

    # -- what the command printed ---------------------------------------------------------

    def _listed(self, display, version):
        """The command's block of that package at that version, or None; and what it printed."""
        blocks = _blocks(self.result.output)
        found = next((each for each in blocks if (each.display, each.version) == (display, version)), None)
        return found, repr(self.result)

    def _detail(self, display, version, label):
        found, shown = self._listed(display, version)
        return (found.details.get(label) if found else None), shown

    def lists_problem(self, display, version, used_by):
        """Why the command, or the list page and the package's page it leads to, do not show the package at that
        version used by that flow package."""
        found, shown = self._listed(display, version)
        if found is None or used_by not in _flow_packages(found.used_by):
            return "the command does not list %s %s used by %s\n%s" % (display, version, used_by, shown)
        if self.list_menu is not None:
            return self.list_menu
        row = next((row for row in self.list_rows if (row["connector"], row["version"]) == (display, version)), None)
        if row is None or used_by not in _flow_packages(row["used by"]):
            return "%s %s is not listed used by %s: %r at %s" % (display, version, used_by, self.list_rows,
                                                                 self.list_where)  # fmt: skip
        seen = self.package_pages.get((display, version))
        if seen is None:
            return "the name %s in the list leads to no page: %r" % (display, row)
        about = seen["about"]
        if (seen["heading"], about.get(VERSION_ROW)) != (display, version) or used_by not in _flow_packages(
                about.get(USED_BY_ROW, "")):  # fmt: skip
            return "the package's page shows %r, %r at %s" % (seen["heading"], about, seen["where"])
        if seen["path"] != package_path(found.package, version):
            return "the package's page is at %s, not %s" % (seen["path"], package_path(found.package, version))
        return seen["menu"]

    def stream_problem(self, stream, reading):
        """Why the command and every package's page do not show the stream read by those words ("changes since a
        time")."""
        for (display, version), seen in self.package_pages.items():
            text, shown = self._detail(display, version, STREAM_LABEL % stream)
            if text is None or READ_BY % reading not in text:
                return "the command shows the stream %s as %r, not %r\n%s" % (stream, text, READ_BY % reading, shown)
            row = next((row for row in seen["streams"] if row["stream"] == stream), None)
            if row is None or not row["read by"].startswith(reading):
                return "the page of %s shows the streams %r at %s" % (display, seen["streams"], seen["where"])
        return None if self.package_pages else "no package's page was opened"

    def operation_problem(self, operation, reason):
        """Why the command and every package's page do not show the operation safe to repeat for that reason
        ("updates by key")."""
        for (display, version), seen in self.package_pages.items():
            text, shown = self._detail(display, version, OPERATION_LABEL % operation)
            if text is None or SAFE_TO_REPEAT % reason not in text:
                return "the command shows the operation %s as %r, not %r\n%s" % (operation, text,
                                                                                  SAFE_TO_REPEAT % reason, shown)  # fmt: skip
            row = next((row for row in seen["operations"] if row["operation"] == operation), None)
            if row is None or row["safe to repeat"] != BECAUSE % reason:
                return "the page of %s shows the operations %r at %s" % (display, seen["operations"], seen["where"])
        return None if self.package_pages else "no package's page was opened"

    def limit_problem(self, calls, per):
        """Why the command and every package's page do not show that limit ("100 calls a minute")."""
        wanted = LIMIT % (calls, per)
        for (display, version), seen in self.package_pages.items():
            text, shown = self._detail(display, version, LIMITS_LABEL)
            if text is None or wanted not in text.split(", "):
                return "the command shows the limits %r, not %r\n%s" % (text, wanted, shown)
            if wanted not in seen["about"].get(LIMITS_ROW, "").split(", "):
                return "the page of %s shows the limits %r at %s" % (display, seen["about"].get(LIMITS_ROW),
                                                                     seen["where"])  # fmt: skip
        return None if self.package_pages else "no package's page was opened"
