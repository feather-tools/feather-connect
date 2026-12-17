"""A flow's readiness, as an operator sees and closes it: `fcon readiness
<flow> --json` (its periods, their state and what each waits for) and `fcon
readiness close <flow> <period start> [--split <value>] --reason <why>`
(events-and-readiness design decision 8), on the scenario's database; and the
runs readiness started, read from that database (`fcon.run`, started by
"readiness", its start key `<period start>|<split value>|<firing>|<try>`,
design decision 7).

"The server is stopped while it starts the flow" (HC-16): the page object
holds an exclusive lock on `fcon.run`, so the leader's firing transaction waits
on its insert of the run (or of the period's row, which refers to the run);
once the database shows that wait, the server's whole process tree is killed, the lock let go, and the server started again.

The commands, their flags, the JSON's keys, the states and the texts the steps
rely on live here.
"""

import json
import time
from datetime import UTC, datetime, timedelta

import psycopg

from pages.database_commands import Result
from support import stack

READINESS, CLOSE = "readiness", "close"
SPLIT_FLAG, REASON_FLAG, JSON_FLAG = "--split", "--reason", "--json"
DATABASE_SETTING = "FCON_DATABASE_URL"
PIPE_ENCODING = {"PYTHONIOENCODING": "utf-8"}

# `fcon readiness <flow> --json`: {"periods": [{"starts_at", "split", "state", "closed", "waiting_for", "firing"}]}.
PERIODS = "periods"
STARTS_AT, SPLIT, STATE, WAITING_FOR, FIRING = "starts_at", "split", "state", "waiting_for", "firing"
WAITING, READY, FIRED, LATE, WARNED, IGNORED = "waiting", "ready", "fired", "late", "warned", "ignored"
# What a period waits for, as the words name it, is found in its "waiting_for" texts.
SWITCHED_OFF = "switched off"
INTERVAL = "interval"

BY_READINESS = "readiness"
TICK_S = 5  # the leader checks readiness every 5 s (design decision 6)
WITHIN_S = 60  # a few ticks, a seal and a delivery
STILL_S = 3 * TICK_S  # what "never" waits: three more ticks, in which nothing may change

_RUNS = """
    SELECT run.start_key, run.state FROM fcon.run AS run
    JOIN fcon.catalog_entry AS flow ON flow.tenant_id = run.tenant_id AND flow.id = run.flow_id
    WHERE flow.name = %(name)s AND run.started_by = 'readiness'
    ORDER BY run.created_at
"""

_ANY_RUN = """
    SELECT run.started_by, run.state FROM fcon.run AS run
    JOIN fcon.catalog_entry AS flow ON flow.tenant_id = run.tenant_id AND flow.id = run.flow_id
    WHERE flow.name = %(name)s
"""

# A session of the scenario's database waiting on the lock, in the firing's transaction: on the
# statement that adds the run, or on the one before it that makes the period's row (its reference
# to the run takes a lock on that table too). The store's helpers quote the table's name.
_FIRING_WAITS = """
    SELECT pid FROM pg_stat_activity
    WHERE datname = current_database() AND pid <> pg_backend_pid() AND wait_event_type = 'Lock'
        AND (query ILIKE '%%insert into "fcon"."run" %%' OR query ILIKE '%%insert into "fcon"."readiness_period" %%')
"""


def day_start(day):
    """A day's period start, in UTC (the reports' time zone)."""
    return datetime(day.year, day.month, day.day, tzinfo=UTC)


def _instant(text):
    """A period start as a command or a start key gives it: a time (naive means UTC) or a date."""
    try:
        at = datetime.fromisoformat(str(text))
    except ValueError:
        return None
    return at if at.tzinfo else at.replace(tzinfo=UTC)


class Run:
    """A run readiness started: its period start, split value and firing, from its start key."""

    def __init__(self, start_key, state):
        parts = (start_key or "").split("|")
        self.starts_at = _instant(parts[0])
        self.split = parts[1] if len(parts) > 1 else ""
        self.firing = parts[2] if len(parts) > 2 else ""
        self.state = state
        self.start_key = start_key

    def __repr__(self):
        return "run %r (%s)" % (self.start_key, self.state)


class Readiness:
    """The periods of the scenario's flows that wait, closed by the operator, and the runs they started."""

    def __init__(self, world, project, engine):
        self.world = world
        self.project = project  # pages/events_project.py: the flows' full names
        self.engine = engine  # pages/scenario_engine.py: the server checking readiness
        self.result = None
        self.hour = None  # the hour a scenario's events were sent in

    # -- the commands ----------------------------------------------------------------

    def _fcon(self, arguments):
        settings = {DATABASE_SETTING: self.world.product_database_url(), **PIPE_ENCODING}
        code, out, err, timed_out = stack.finish_fcon(stack.start_fcon(arguments, settings))
        self.result = Result(" ".join(arguments), code, out, err, timed_out)
        self.world.screen.command("fcon " + self.result.command, out + err, code)
        return self.result

    def periods(self, flow):
        """`fcon readiness <flow> --json`: the flow's periods, each a dict."""
        result = self._fcon([READINESS, self.project.flow_name(flow), JSON_FLAG])
        if not result.ended_well():
            raise AssertionError("`fcon readiness` did not end well; %r" % result)
        try:
            return json.loads(result.output)[PERIODS]
        except (ValueError, KeyError):
            raise AssertionError("`fcon readiness --json` did not print its periods; %r" % result) from None

    def close(self, flow, day, split, reason):
        """`fcon readiness close <flow> <day> --split <value> --reason <why>`, which must end well."""
        arguments = [READINESS, CLOSE, self.project.flow_name(flow), day.isoformat()]
        if split is not None:
            arguments += [SPLIT_FLAG, str(split)]
        result = self._fcon([*arguments, REASON_FLAG, reason])
        if not result.ended_well():
            raise AssertionError("the period was not closed; %r" % result)

    # -- a period --------------------------------------------------------------------

    @staticmethod
    def _of(periods, starts_at, split):
        found = [each for each in periods if _instant(each.get(STARTS_AT)) == starts_at
                 and str(each.get(SPLIT) or "") == ("" if split is None else str(split))]  # fmt: skip
        return found[0] if found else None

    @staticmethod
    def _says(period, *texts):
        """Whether what the period waits for names every one of the texts."""
        said = json.dumps(period.get(WAITING_FOR) or []) + " " + json.dumps(period.get("reason") or "")
        return all(text in said for text in texts)

    def comes_to(self, flow, starts_at, split, state, *texts):
        """Why the period does not come to be in `state`, its waiting naming every text, within WITHIN_S."""
        self.engine.running()
        deadline = time.monotonic() + WITHIN_S
        while True:
            periods = self.periods(flow)
            period = self._of(periods, starts_at, split)
            if period is not None and period.get(STATE) == state and self._says(period, *texts):
                return None
            if time.monotonic() > deadline:
                return "the period %s%s of %s did not come to be %s, naming %r, within %d s; its periods: %s" % (
                    starts_at.isoformat(), "" if split is None else " (%s)" % split, flow, state, texts, WITHIN_S,
                    json.dumps(periods, indent=1))  # fmt: skip
            time.sleep(TICK_S)

    def stays(self, flow, starts_at, split, state, *texts):
        """Why the period is not in `state`, naming every text, now and after STILL_S more, if it is not."""
        problem = self.comes_to(flow, starts_at, split, state, *texts)
        if problem is not None:
            return problem
        time.sleep(STILL_S)
        period = self._of(self.periods(flow), starts_at, split)
        if period is not None and period.get(STATE) == state and self._says(period, *texts):
            return None
        return "the period %s of %s did not stay %s: %r" % (starts_at.isoformat(), flow, state, period)

    # -- the runs readiness started ------------------------------------------------------

    def _rows(self, query, **params):
        with psycopg.connect(self.world.product_database_url(), autocommit=True) as connection:
            return connection.execute(query, params).fetchall()

    def runs(self, flow, starts_at=None, split=None):
        """The runs readiness started of the flow, oldest first (of that period and split value, when given)."""
        found = [Run(key, state) for key, state in self._rows(_RUNS, name=self.project.flow_name(flow))]
        return [run for run in found if starts_at in (None, run.starts_at)
                and (split is None or run.split == str(split))]  # fmt: skip

    def any_runs(self, flow):
        """Every run of the flow, however started: (started by, state)."""
        return self._rows(_ANY_RUN, name=self.project.flow_name(flow))

    def ran(self, flow, starts_at, count, split=None):
        """Why the flow did not come to have `count` runs for the period (and split value), and no more after
        STILL_S, if it did not."""
        self.engine.running()
        deadline = time.monotonic() + WITHIN_S
        while len(self.runs(flow, starts_at, split)) < count and time.monotonic() < deadline:
            time.sleep(TICK_S)
        if len(self.runs(flow, starts_at, split)) == count:
            time.sleep(STILL_S)
        found = self.runs(flow, starts_at, split)
        if len(found) == count:
            return None
        return "expected %d run(s) of %s for %s%s, found %r; every run readiness started: %r; its periods: %s" % (
            count, flow, starts_at.isoformat(), "" if split is None else " (%s)" % split, found, self.runs(flow),
            json.dumps(self.periods(flow), indent=1))  # fmt: skip

    def until_runs(self, flow, starts_at, count):
        """Waits, at most WITHIN_S, until the flow has `count` runs for the period; the steps check them after."""
        deadline = time.monotonic() + WITHIN_S
        while len(self.runs(flow, starts_at)) < count and time.monotonic() < deadline:
            time.sleep(TICK_S)

    def has_not_started(self, flow):
        """Why the flow has a run, if it has one."""
        found = self.any_runs(flow)
        return None if not found else "%s has runs: %r" % (flow, found)

    # -- the hour of the hourly report ---------------------------------------------------------

    def last_hour(self):
        """The hour before the current one (UTC), remembered as the hour the scenario means."""
        self.hour = datetime.now(UTC).replace(minute=0, second=0, microsecond=0) - timedelta(hours=1)
        return self.hour

    def quiet_for(self, seconds):
        """No event is sent for `seconds` (and one more), as the words say."""
        time.sleep(seconds + 1)
        self.world.screen.note("no event for %d seconds" % seconds)

    # -- stopping the server while it fires -----------------------------------------------------

    def stop_server_while_firing(self):
        """The server killed while its leader's firing transaction waits on the run it writes; then started again."""
        with psycopg.connect(self.world.product_database_url()) as blocker:
            blocker.execute("SET lock_timeout = 0")
            blocker.execute("LOCK TABLE fcon.run IN EXCLUSIVE MODE")
            self.engine.running()
            deadline = time.monotonic() + WITHIN_S
            while not self._rows(_FIRING_WAITS):
                if time.monotonic() > deadline:
                    blocker.rollback()
                    raise AssertionError("the server did not start firing within %d s" % WITHIN_S)
                time.sleep(0.5)
            self.engine.stop_server()
            blocker.rollback()
        self.engine.start_server_again()

