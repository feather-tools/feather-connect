"""The dashboard's Workers page, /workers, as anyone signed in sees it in the browser: the list of workers,
as `fcon workers` gives it (pages/workers.py).

The dashboard is the scenario's own product (pages/connection_pages.py, `Dashboard`), started on the
scenario's database, the one its workers run on.

What the page holds (openspec/changes/packages-flows-workers-pages, design decisions 1 and 5):

- An alert for each package version waiting work needs and no live worker hosts: "No worker hosts orders
  1.0, which waiting work needs.", in the words `fcon workers` prints.
- A table captioned "Workers": Worker (its id), State (running or gone), Code (the code version it runs),
  Hosts ("orders 1.0", one a line), Isolation (for an operator only) and Last heard from
  (`YYYY-MM-DD HH:MM:SS UTC`). Under it, the waiting work by kind and the server that schedules.

Every route, caption, column and text the steps rely on lives here; the steps only ask questions.
"""

import re
from datetime import UTC, datetime

from pages.connection_pages import WHEN, DashboardScreen

PATH = "/workers"
CAPTION = "Workers"
COLUMNS = {"worker": "Worker", "state": "State", "code": "Code", "hosts": "Hosts", "heard from": "Last heard from"}
RUNNING = "running"
UNHOSTED = "No worker hosts %s %s, which waiting work needs."
CLOCK_MARGIN_S = 1  # the page shows whole seconds


class WorkersPage(DashboardScreen):
    """/workers: each worker, what it hosts, and the versions no worker hosts."""

    def __init__(self, world_):
        super().__init__(world_)
        self.opened_at = None

    def open(self):
        self._open(PATH)
        self.opened_at = datetime.now(UTC)

    def shows_one_running_problem(self, worker_id, package, version, within_s):
        """Why the page does not show just that worker, running, with the code version it runs, hosting just that
        package version, heard from within `within_s` of the page's opening, if it does not."""
        rows = self._rows(CAPTION, COLUMNS)
        shown = "the workers shown: %r at %s" % (rows, self.where())
        if rows is None or len(rows) != 1:
            return "expected one worker; %s" % shown
        row = rows[0]
        expected = {"worker": worker_id, "state": RUNNING, "hosts": "%s %s" % (package, version)}
        if {key: row[key] for key in expected} != expected or not row["code"]:
            return "expected %r and a code version; %s" % (expected, shown)
        heard = re.fullmatch(WHEN, row["heard from"])
        if heard is None:
            return "expected when it was last heard from; %s" % shown
        at = datetime.strptime(heard["at"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=UTC)
        ago = (self.opened_at - at).total_seconds()
        if not -CLOCK_MARGIN_S <= ago <= within_s + CLOCK_MARGIN_S:
            return "last heard from %.1f s before the page was opened; %s" % (ago, shown)
        return None

    def _alerts(self):
        return [" ".join(text.split()) for text in self.page.get_by_role("alert").all_inner_texts()]

    def says_unhosted_problem(self, package, version):
        """Why the page does not say no worker hosts that version, which waiting work needs, if it does not."""
        expected, said = UNHOSTED % (package, version), self._alerts()
        return None if expected in said else "expected %r, the page says %r at %s" % (expected, said, self.where())

    def same_words_problem(self, printed):
        """Why the lines `fcon workers` printed do not hold each of the page's alerts, but for its capital, if so."""
        said = self._alerts()
        missing = [each for each in said if "%s%s" % (each[:1].lower(), each[1:]) not in printed]
        if missing or not said:
            return "the page says %r, the command does not say %r: %r" % (said, missing, printed)
        return None
