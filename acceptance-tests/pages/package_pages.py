"""The dashboard's Packages pages, as an operator or a viewer sees them in the browser: the packages at
/packages, a package's page at /packages/<name>, and the confirmation of a switch at
/packages/<name>/versions/<version>/switch.

The dashboard is the environment's own (pages/package_publishing.py, `environment`): the server that
`fcon publish`, `fcon install`, `fcon switch` and `fcon packages` ask, on the same database, so the page
and the commands show the same packages. Its people are added with `fcon users add` and come already
signed in (pages/connection_pages.py, `Dashboard`).

What the pages hold (openspec/changes/packages-flows-workers-pages, design decisions 2 to 5):

- The sidebar's item "Packages" leads to the list, a table captioned "Packages": Package (a link to the
  package's page), Switched on (a version, or "none") and State (badges in the words of `fcon packages`,
  then a failed switch's last error; empty when there is nothing to say). A viewer is answered 403, for
  a page or a form.
- A package's page has the facts "Switched on", "Checksum" and "Switch" ("none in progress", "switching
  to 1.3" or "failed to switch to 1.3") in a `dl.facts`; while a switch is in progress or failed, a line
  about it and the button "Cancel the switch", with "Try again" for a failed one; and a table captioned
  "Versions", newest first: Version, State (badges: published, installing, installed, refused or
  withdrawn, then "switched on"; a refused one's problem and what to do), Published, Published by, and a
  last column of actions: a button "Install" (or "Install again") for a version not installed, a link
  "Switch to <version>" for an installed one, each naming its version to a screen reader.
- An install is answered at once with a redirect to the package's page, which says "Installing
  shop-flows 1.3", and "waiting for a worker" while none runs. The page refreshes itself every 5 seconds
  (`<meta http-equiv="refresh">`) while an install or a switch is in progress, so what it shows is
  waited for, never read once.
- The confirmation's heading is "Switch shop-flows to 1.3?"; a table captioned "Flows" gives each flow
  its badge (added, dropped, renamed or stays); its button is "Switch to 1.3", with a field "Reason" in a
  protected environment. A version that can't be switched on shows instead an alert with a list of
  reasons, each with a link "Open <connection, flow or package>", and no button.
- Each form posts the row version its page read. A press that works is answered with a redirect to the
  package's page; a refusal with a page whose alert says why: 400 when a reason is needed, 409 when
  someone else changed the package since it was read (the package's page, as it is now).

What they add to publish a package file (openspec/changes/publish-page-and-roles, design decisions 1 to 4):

- The list's link "Publish a package" opens a form on the same page (`?add=yes`): a file field "Package
  file", a checkbox "Install it now" and the button "Publish". It is posted to /packages as
  `multipart/form-data`, the form token its first field.
- A file published is answered with a redirect to the package's page, whose notice says "shop-flows 1.3
  is published.", or that it "was published already: nothing was published twice."; with Install it
  now, the page shows the install as if Install had been pressed.
- A file refused is answered with the Packages page, its alert giving the problem and what to do,
  with the status the API gives the command.

An install asked for is a row of `fcon.install_request`, by its version.

Every route, caption, label, column and text the steps rely on lives here; the steps only ask questions.
"""

import re
from urllib.parse import quote, urlparse

import psycopg
from playwright.sync_api import expect

from pages import package_installing as pi
from pages import package_publishing as pp
from pages import package_switching as ps
from pages.connection_pages import CHANGED_SINCE_READ, REFUSED_STATUSES, DashboardScreen, connection_path
from support.presses import answer_forms_slowly

LIST_PATH = "/packages"
PACKAGE = pp.split(pp.PACKAGE)[0]  # the scenarios' package, "shop-flows"

# The list.
LIST_CAPTION = "Packages"
LIST_COLUMNS = {"package": "Package", "switched on": "Switched on", "state": "State"}
NONE_ON = "none"

# The list's form to publish a package file.
PUBLISH_A_PACKAGE = "Publish a package"
FILE_FIELD, INSTALL_FIELD, PUBLISH = "Package file", "Install it now", "Publish"
FILE_NAME = "file"  # the file field's name in the form posted
FILE_TYPE = "application/octet-stream"
NO_PACKAGE = {"name": "holiday-list.txt", "mimeType": "text/plain", "buffer": b"This is a list, not a package.\n"}
FILE_REFUSED_STATUS = 422  # as the API answers `fcon publish` for such a file
NOT_A_PACKAGE = ("the file is not a package file", "build the package file again with fcon build")
IS_PUBLISHED = "%s %s is published."
PUBLISHED_ALREADY = "%s %s was published already: nothing was published twice."

# A package's page.
FACTS = "dl.facts > div"
SWITCHED_ON_FACT, SWITCH_FACT = "Switched on", "Switch"
NO_SWITCH = "none in progress"
VERSIONS_CAPTION = "Versions"
VERSION_COLUMNS = {"version": "Version", "state": "State"}
BADGE = ".badge"
PUBLISHED, INSTALLING, INSTALLED, REFUSED, IS_ON = "published", "installing", "installed", "refused", "switched on"
INSTALL = "Install %s"
INSTALL_AGAIN = "Install again %s"  # for a refused version
INSTALLING_LINE = "Installing %s %s: waiting for a worker"
WHAT_TO_DO = "publish a new version"  # the end of what a refused version's page says to do, in any case
TRY_AGAIN, CANCEL_SWITCH = "Try again", "Cancel the switch"

# The confirmation of a switch.
SWITCH_TO = "Switch to %s"  # the link in the version's row, and the confirmation's button
CONFIRMATION = "Switch %s to %s?"
FLOWS_CAPTION = "Flows"
FLOW_COLUMNS = {"flow": "Flow", "change": "What changes"}
ADDED, DROPPED, KEPT = "added", "dropped", "stays"
PROBLEMS = ".alert[role=alert] li"
OPEN = "Open %s"
NEEDS_A_REASON = "needs a reason for every change"

SHOWN_WITHIN_S = 15  # what the page already knows: a refresh or two of 5 s
INSTALL_ENDS_WITHIN_S = 120  # the libraries fetched, the environment built, the load check; the sweeper's 30 s past them

_INSTALLS = """
    SELECT request.state FROM fcon.install_request AS request
    JOIN fcon.published_version AS version ON version.tenant_id = request.tenant_id AND version.id = request.version_id
    JOIN fcon.package AS package ON package.tenant_id = version.tenant_id AND package.id = version.package_id
    WHERE package.name = %(package)s AND version.version = %(version)s
"""


def package_path(package):
    return "%s/%s" % (LIST_PATH, quote(package))


def version_path(package, version, action):
    """Where a version's Install posts ("install"), and its switch is confirmed and posted ("switch")."""
    return "%s/versions/%s/%s" % (package_path(package), quote(version), action)


def _exactly(text):
    """A pattern of the whole text, any white space around it."""
    return re.compile(r"^\s*%s\s*$" % re.escape(text))


class PackagesPage(DashboardScreen):
    """/packages: every package, its switched-on version and its state."""

    def open(self):
        self._go(LIST_PATH)

    def refused_problem(self):
        """Why the list was not refused: a 403, with no package listed."""
        return self._page_refused_problem(LIST_CAPTION, PACKAGE)

    def _line(self, package):
        """The package's row, {column key: text}; None when it is not listed; and what the page shows."""
        rows = self._rows(LIST_CAPTION, LIST_COLUMNS)
        shown = "the packages listed: %r at %s" % (rows, self.where())
        return next((row for row in rows or [] if row["package"] == package), None), shown

    def lists_problem(self, package, switched_on, state="", error=None):
        """Why the list does not show the package with that version switched on, in that state (nothing to say
        unless given), with that error under it, if it does not."""
        row, shown = self._line(package)
        expected = {"package": package, "switched on": switched_on, "state": " ".join(filter(None, (state, error)))}
        return None if row == expected else "expected the row %r; %s" % (expected, shown)

    def same_words_problem(self, package, said_by_the_command):
        """Why the package's state does not read as `fcon packages` says it, "<state>: <error>", if it does not."""
        cell = self._row(LIST_CAPTION, package).locator("td").last
        shown = [" ".join(text.split()) for text in cell.locator(BADGE + ", .detail").all_inner_texts()]
        if not shown or ": ".join(shown) != said_by_the_command:
            return "the page says %r of %s, the command %r" % (shown, package, said_by_the_command)
        return None

    # -- publishing a package file --------------------------------------------------------------------

    def publish(self, file, install=False):
        """Opens the list's form, chooses `file` (a path, or a file made up), ticks Install it now when asked,
        and presses Publish."""
        self._open(LIST_PATH)
        self._follow(self.page.get_by_role("link", name=PUBLISH_A_PACKAGE, exact=True), "links %r" % PUBLISH_A_PACKAGE)
        self.page.get_by_label(FILE_FIELD, exact=True).set_input_files(file)
        if install:
            self.page.get_by_label(INSTALL_FIELD, exact=True).check()
        self._follow(self.page.get_by_role("button", name=PUBLISH, exact=True), "buttons %r" % PUBLISH)

    def publish_no_package(self):
        """Publishes a text file."""
        self.publish(NO_PACKAGE)

    def no_package_problem(self):
        """Why the answer is not the Packages page refusing the file as no package file, if it is not."""
        if urlparse(self.page.url).path != LIST_PATH:
            return "expected the Packages page, got %s" % self.where()
        return self._refused_saying(FILE_REFUSED_STATUS, NOT_A_PACKAGE)

    def publish_refused_problem(self, file):
        """Why the package file at the path, posted without the page's form, is not refused to this role, if it
        is not."""
        sent = {"name": file.name, "mimeType": FILE_TYPE, "buffer": file.read_bytes()}
        return self._post_by_hand(LIST_PATH, {FILE_NAME: sent}, has_file=True)

    def switch_refused_problem(self, package, version):
        """Why a switch of the package to the version, posted without the page's button, is not refused to this
        role, if it is not."""
        return self._post_by_hand(version_path(package, version, "switch"), {"version": "1"})


class PackagePage(DashboardScreen):
    """/packages/<name> and the confirmations of its switches: what is on, its versions, and what is done with them."""

    def __init__(self, world_):
        super().__init__(world_)
        self.package = None  # the package whose page was opened last
        self.asked = None  # the version whose switch was asked for last

    def open(self, package):
        self.package = package
        self._open(package_path(package))

    # -- what the page shows, waited for: it may refresh itself while it is read -----------------

    def _shown_problem(self, locator, expected, within_s=SHOWN_WITHIN_S):
        """Why the locator does not come to hold the expected text (or a text per element), if it does not."""
        try:
            expect(locator).to_have_text(expected, timeout=within_s * 1000)
        except AssertionError:
            return "after %d s expected %r, got %r at %s" % (within_s, expected, locator.all_inner_texts(), self.where())
        return None

    def _heading_problem(self, heading):
        """Why the page is not the one with that heading, if it is not."""
        return self._shown_problem(self.page.get_by_role("heading", level=1), heading)

    def _fact(self, name):
        """The value of the fact called `name`, as a locator."""
        return self.page.locator(FACTS).filter(has=self.page.locator("dt", has_text=_exactly(name))).locator("dd")

    def shows_problem(self, switched_on, switch=NO_SWITCH):
        """Why the page open is not the package's, showing that version switched on and that switch, if it is not."""
        return (
            self._heading_problem(self.package)
            or self._shown_problem(self._fact(SWITCHED_ON_FACT), switched_on)
            or self._shown_problem(self._fact(SWITCH_FACT), switch)
        )

    def versions_problem(self, *versions):
        """Why the versions listed are not these, in this order, each (version, its badges), if they are not."""
        rows = self._rows(VERSIONS_CAPTION, VERSION_COLUMNS)
        expected = [{"version": version, "state": " ".join(badges)} for version, badges in versions]
        return None if rows == expected else "expected the versions %r, got %r at %s" % (expected, rows, self.where())

    def _version_problem(self, version, state, within_s=SHOWN_WITHIN_S):
        """Why the version's row does not come to show that state, by itself, if it does not."""
        return self._shown_problem(self._row(VERSIONS_CAPTION, version).locator(BADGE), [state], within_s)

    # -- after a publish -----------------------------------------------------------------------------

    def _says_problem(self, package, notice):
        """Why the page a publish led to is not the package's, with that notice, if it is not."""
        self.package = package
        if urlparse(self.page.url).path != package_path(package):
            return "expected the page of %s, got %s; its alert: %r" % (package, self.where(), self.alert())
        said = [" ".join(text.split()) for text in self.page.get_by_role("status").all_inner_texts()]
        return None if notice in said else "expected the notice %r, the page says %r at %s" % (notice, said, self.where())

    def published_problem(self, package, version):
        """Why the page does not say the version is published, with Install for it, if it does not."""
        problem = self._says_problem(package, IS_PUBLISHED % (package, version))
        return problem or self._version_problem(version, PUBLISHED) or self._offers_problem(INSTALL % version)

    def published_already_problem(self, package, version):
        """Why the page does not say the version was published already, if it does not."""
        return self._says_problem(package, PUBLISHED_ALREADY % (package, version))

    def not_installed_problem(self, package, version):
        """Why the package's page does not come to say why the version was not installed, with Install again for
        it, if it does not."""
        self.package = package
        problem = self._heading_problem(package) or self.comes_to_show_refused_problem(version)
        return problem or self._offers_problem(INSTALL_AGAIN % version)

    def _offers_problem(self, button):
        count = self._button(button).count()
        return None if count == 1 else "%d buttons %r (expected 1) at %s" % (count, button, self.where())

    # -- installing ----------------------------------------------------------------------------------

    def install(self, package, version):
        """Opens the package's page and presses the version's Install."""
        self.open(package)
        self._follow(self._button(INSTALL % version), "buttons %r" % (INSTALL % version))

    def double_click_install(self, package, version):
        """Opens the package's page and presses the version's Install twice, the server's answer made slow so
        the second press lands on the page the first was made on."""
        self.open(package)
        path = version_path(package, version, "install")
        answer_forms_slowly(self.page, lambda url: urlparse(url).path == path)
        self._press_twice(self._button(INSTALL % version), "buttons %r" % (INSTALL % version))

    def comes_to_show_installed_problem(self, version):
        """Why the page, left alone, does not come to show the version as installed, if it does not."""
        return self._version_problem(version, INSTALLED, INSTALL_ENDS_WITHIN_S)

    def waits_for_worker_problem(self, version):
        """Why the page does not show the version as installing, and say it waits for a worker, if it does not."""
        line = self.page.get_by_role("status").filter(has_text=INSTALLING_LINE % (self.package, version))
        try:
            expect(line).to_be_visible(timeout=SHOWN_WITHIN_S * 1000)
        except AssertionError:
            said = self.page.get_by_role("status").all_inner_texts()
            return "expected %r, the page says %r at %s" % (INSTALLING_LINE % (self.package, version), said, self.where())
        return self._version_problem(version, INSTALLING)

    def comes_to_show_refused_problem(self, version):
        """Why the page, left alone, does not come to show the version as refused, with the code's error and to
        publish a new version, if it does not."""
        problem = self._version_problem(version, REFUSED, INSTALL_ENDS_WITHIN_S)
        if problem is not None:
            return problem
        said = self._row(VERSIONS_CAPTION, version).inner_text()  # refused: the page no longer refreshes itself
        missing = [text for text in (pi.ERROR_SAID, WHAT_TO_DO) if text.lower() not in said.lower()]
        return "the refused version's row does not say %r: %r" % (missing, said) if missing else None

    def installs(self, package, version):
        """The states of the installs asked for of the version, in the environment's database."""
        with psycopg.connect(self.world.scenario_database, autocommit=True) as connection:
            return [row[0] for row in connection.execute(_INSTALLS, {"package": package, "version": version}).fetchall()]

    # -- switching -----------------------------------------------------------------------------------

    def _button(self, name):
        return self.page.get_by_role("button", name=name, exact=True)

    def ask_to_switch(self, package, version):
        """Opens the package's page and follows the version's Switch, to its confirmation."""
        self.open(package)
        self.asked = version
        link = self._row(VERSIONS_CAPTION, version).get_by_role("link", name=SWITCH_TO % version, exact=True)
        self._follow(link, "links %r" % (SWITCH_TO % version))

    def confirm(self):
        """Presses the button of the confirmation open, a Reason it asks left empty."""
        self._follow(self._button(SWITCH_TO % self.asked), "buttons %r" % (SWITCH_TO % self.asked))

    def confirmation_problem(self, version, changes):
        """Why the page open is not the confirmation of the switch to the version, naming exactly these flows,
        {flow: ADDED, DROPPED or KEPT}, if it is not."""
        problem = self._heading_problem(CONFIRMATION % (self.package, version))
        if problem is not None:
            return problem
        rows = self._rows(FLOWS_CAPTION, FLOW_COLUMNS) or []
        named = {row["flow"]: row["change"].split(" ", 1)[0] for row in rows}
        if named != changes:
            return "expected the flows %r, got %r at %s" % (changes, rows, self.where())
        return None if self._button(SWITCH_TO % version).count() == 1 else "no button to confirm at %s" % self.where()

    def _reason_without_value(self, connection):
        """The alert's reasons naming the connection, as a locator."""
        return self.page.locator(PROBLEMS).filter(has_text=connection)

    def told_no_value_problem(self, connection, secret):
        """Why the alert does not say the connection has no value for its secret, if it does not."""
        reasons = [" ".join(text.split()) for text in self._reason_without_value(connection).all_inner_texts()]
        expected = ps.SECRET_WITHOUT_VALUE % (connection, secret)
        return None if any(expected in reason for reason in reasons) else "expected %r, the alert reads %r at %s" % (
            expected, self.alert(), self.where())  # fmt: skip

    def leads_to_connection_problem(self, connection):
        """Why the reason's link does not lead to the connection's page, if it does not; then back to the
        confirmation, as it was."""
        confirmation = self.page.url
        link = self._reason_without_value(connection).get_by_role("link", name=OPEN % connection, exact=True)
        self._follow(link, "links %r" % (OPEN % connection))
        if urlparse(self.page.url).path != connection_path(connection) or self.response.status != 200:
            return "the link led to %s, not the page of %s" % (self.where(), connection)
        problem = self._heading_problem(connection)
        self._open(confirmation)
        return problem

    def cannot_confirm_problem(self):
        """Why the page open is not the asked switch's confirmation without its button, if it is not."""
        problem = self._heading_problem(CONFIRMATION % (self.package, self.asked))
        if problem is not None:
            return problem
        count = self._button(SWITCH_TO % self.asked).count()
        return "%d buttons %r at %s" % (count, SWITCH_TO % self.asked, self.where()) if count else None

    def try_again(self, package):
        """Opens the package's page and presses Try again, for its failed switch."""
        self.open(package)
        self._follow(self._button(TRY_AGAIN), "buttons %r" % TRY_AGAIN)

    def cancel_switch(self, package):
        """Opens the package's page and presses Cancel the switch."""
        self.open(package)
        self._follow(self._button(CANCEL_SWITCH), "buttons %r" % CANCEL_SWITCH)

    # -- refusals -------------------------------------------------------------------------------------

    def refused_for_no_reason(self, environment):
        return self._refused_saying(REFUSED_STATUSES["refused"], (environment.lower(), NEEDS_A_REASON))

    def refused_as_changed_since_read(self):
        return self._refused_saying(REFUSED_STATUSES["changed since read"], CHANGED_SINCE_READ)
