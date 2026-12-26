"""The scheduler (#44): a flow's schedule, switch and pause set with `fcon
settings`, the servers that schedule, and what they started, seen with `fcon
runs` and `fcon workers`. The running-work scenarios of a flow on a schedule.

The flow is one of the test packages' (pages/workers.py): the words' flow
"orders" is "orders.orders-copy" in the catalog, its package recorded with
`fcon catalog record` on the scenario's own database before a setting is set.

The servers that schedule run on that database: the first is the scenario's
environment (pages/server_commands.py, `fcon server` with FCON_ENVIRONMENT),
which `fcon runs` asks with a token of its own; a second, when the words say two
servers run, is `fcon server` on the acceptance port + 100. A server is started
only when time is to pass (or when the words start two), so every setting the
words give is in force at its first tick. A server is known by its process id,
which uvicorn prints as it starts; `fcon workers` names the server scheduling as
"<host>:<pid>".

"The flow last started on its schedule 3 hours ago" is a start at the top of the
hour 3 hours back, recorded skipped as an earlier leader would have written it
(support/engine_work.py `past-start`): the timetable resumes after it.

Every command, setting, JSON key and text the steps rely on lives here.
"""

import re
import time
from datetime import UTC, datetime, timedelta

import psycopg

from pages.server_commands import ENVIRONMENT_SETTING
from pages.workers import DEFAULT_VERSION, FLOW_SUFFIX, package_of
from support import stack

# The environment the scheduling servers run as, which `fcon runs --env` names.
ENVIRONMENT = "staging"
SECOND_PORT = stack.PORT + 100
SECOND_SERVER = "server-second"
SERVER_PROCESS = re.compile(r"Started server process \[(\d+)\]")  # uvicorn's line, with the process id

# The flow's settings, as the words name them (pages/catalog_commands.py SETTING_NAMES).
SCHEDULE, SWITCH, PAUSE_END = "schedule", "switch", "pause's end"
ON, OFF = "on", "off"
# What a start skipped before the scenario says it was, when the words seed one.
EARLIER_SKIP = "flow switched off"

# `fcon runs --json`: {"runs": [{"id", "flow", "state", "started_by", "skip_reason", "created_at", ...}]},
# newest first.
RUNS_KEY = "runs"
RUN_ID, STATE, STARTED_BY, SKIP_REASON = "id", "state", "started_by", "skip_reason"
BY_SCHEDULE = "schedule"
SKIPPED, WAITING = "skipped", "queued"

# `fcon workers --json`: "scheduler": {"server": "<host>:<pid>", "since", "term"}, or null.
SCHEDULER_KEY = "scheduler"
SCHEDULER_SERVER = "server"

# How long the page object waits.
MINUTE_S = 60
MARGIN_S = 30  # past the minute: the leader's tick (5 s), a server taking the lock, and the command's own time
TICK_WAIT_S = 30  # "the scheduler looks at the flow": a few ticks
POLL_S = 2
# "every 15m" and "every 1h" start on the quarters of an hour: how far from one a scenario starts.
QUARTER_S = 15 * MINUTE_S
AFTER_A_START_S = 70  # the scheduler's first look goes a minute back
BEFORE_A_START_S = 90  # the scenario itself

_SCHEDULED_STARTS = """
    SELECT run.scheduled_at, count(*) FROM fcon.run AS run
    JOIN fcon.catalog_entry AS flow ON flow.tenant_id = run.tenant_id AND flow.id = run.flow_id
    WHERE flow.name = %(name)s AND run.started_by = 'schedule'
    GROUP BY run.scheduled_at ORDER BY run.scheduled_at
"""


def flow_name(flow):
    """The flow's name in full in the catalog: "orders" -> "orders.orders-copy"."""
    return "%s.%s%s" % (package_of(flow), flow, FLOW_SUFFIX)


class Scheduling:
    """The scenario's scheduled flow, the servers scheduling it, and what they started."""

    def __init__(self, world, catalog, workers, server_commands):
        self.world = world
        self.catalog = catalog
        self.workers = workers
        self.server_commands = server_commands
        self.first = None  # the first server's process
        self.second = None  # the second server's process
        self.deadline = None  # when the time the words let pass is up
        self.runs_listed = None  # the latest `fcon runs --json`'s runs
        self.workers_listed = None  # the latest `fcon workers --json`

    # -- the flow's settings -------------------------------------------------

    def _recorded(self, flow):
        """The flow's package in the catalog, unless the scenario has recorded it already."""
        package = package_of(flow)
        problem = self.workers.ensure_in_catalog(package, self.workers.latest.get(package, DEFAULT_VERSION))
        if problem is not None:
            raise AssertionError(problem)

    def _set(self, flow, setting, value):
        """`fcon settings set <flow> <setting> <value>`, which must end well."""
        self._recorded(flow)
        result = self.catalog.set(flow_name(flow), setting, value)
        if not result.ended_well():
            raise AssertionError("the %s of %s was not set to %r: %r" % (setting, flow, value, result))

    def on_schedule(self, flow, schedule):
        self._set(flow, SCHEDULE, schedule)

    def switch(self, flow, on):
        self._set(flow, SWITCH, ON if on else OFF)

    def pause_for(self, flow, seconds):
        """The flow paused until `seconds` from now."""
        end = datetime.now(UTC) + timedelta(seconds=seconds)
        self._set(flow, PAUSE_END, end.isoformat(timespec="seconds"))

    def last_started_hours_ago(self, flow, hours):
        """A start of the flow on its schedule at the top of the hour `hours` back, recorded skipped.

        In the first two minutes of an hour, the hour's own start would still be on time, not
        missed, so the scenario would count one missed start too few: it waits until they pass.
        """
        self._recorded(flow)
        _past_the_hours_first_minutes()
        asked = {"package": package_of(flow), "flow": flow + FLOW_SUFFIX, "hours_ago": hours, "reason": EARLIER_SKIP}
        seeded = self.workers.engine_work("past-start", asked)
        self.world.screen.note("%s last started on its schedule at %s (recorded skipped, %r)"
                               % (flow_name(flow), seeded["scheduled_at"], EARLIER_SKIP))  # fmt: skip

    @staticmethod
    def between_starts():
        """Waits, seldom and at most AFTER_A_START_S + BEFORE_A_START_S, until no quarter of an hour is near.

        For a scenario of a flow on "every 15m" or "every 1h" that is not about the scheduler: the server it
        starts records a start of each such flow at the quarter (skipped, for one switched off), looking back
        a minute, and that would be the flow's last run.
        """
        past = time.time() % QUARTER_S
        if past < AFTER_A_START_S:
            time.sleep(AFTER_A_START_S - past)
        elif past > QUARTER_S - BEFORE_A_START_S:
            time.sleep(QUARTER_S - past + AFTER_A_START_S)

    # -- the servers ---------------------------------------------------------

    def scheduling(self):
        """The first server running on the scenario's database, started now unless it is."""
        if self.first is None:
            self.server_commands.start(ENVIRONMENT)
            self.first = self.world.scenario_server

    def two_servers(self):
        """The first server, and a second on the same database, both answering they are ready."""
        self.scheduling()
        if self.second is None:
            self.world.screen.note("$ fcon server --port %d   (a second server, on the same database)" % SECOND_PORT)
            _url, self.second = stack.start_server(SECOND_SERVER, self.world.scenario_database, ready_path="/readyz",
                                                   settings={ENVIRONMENT_SETTING: ENVIRONMENT}, port=SECOND_PORT)  # fmt: skip

    def time_passes(self, minutes):
        """The servers scheduling, and the minutes the words let pass counted from now."""
        self.scheduling()
        self.deadline = time.monotonic() + minutes * MINUTE_S + MARGIN_S
        self.world.screen.note("waiting up to %d minute(s) for the schedule" % minutes)

    def scheduler_looks(self):
        """The server scheduling, given a few ticks to look at the flow."""
        self.scheduling()
        self.deadline = time.monotonic() + TICK_WAIT_S

    def stop_first(self):
        stack.stop(self.first)
        self.world.screen.note("the first server stopped")

    def close(self):
        """The second server stopped; the first is the world's, stopped with it."""
        if self.second is not None:
            stack.stop(self.second)

    @staticmethod
    def _process_id(process):
        """The server's process id, as uvicorn printed it at its start."""
        text = stack.log_path(process).read_text(encoding="utf-8", errors="replace")
        found = SERVER_PROCESS.search(text)
        if found is None:
            raise AssertionError("the server's log names no process id:\n%s" % text[-2000:])
        return found[1]

    # -- the list of runs ----------------------------------------------------

    def list_runs(self, flow):
        """`fcon runs --env <environment> --flow <flow> --json`: the runs, newest first."""
        answer = self.server_commands.runs(ENVIRONMENT, flow_name(flow), as_json=True)
        if answer.exit_code != 0:
            raise AssertionError("the runs could not be listed: %r" % answer)
        self.runs_listed = answer.json()[RUNS_KEY]
        return self.runs_listed

    def _until(self, flow, found, what, deadline=None):
        """Lists the flow's runs until found(runs) is true or the deadline passes; None, or why not."""
        deadline = deadline or self.deadline
        while True:
            runs = self.list_runs(flow)
            if found(runs):
                return None
            if time.monotonic() > deadline:
                return "the list of runs never showed %s; the last: %r" % (what, runs)
            time.sleep(POLL_S)

    @staticmethod
    def _scheduled(runs, state=None, reason=None):
        """The runs started by the schedule, in that state and with that reason when named."""
        return [run for run in runs if run.get(STARTED_BY) == BY_SCHEDULE and state in (None, run.get(STATE))
                and reason in (None, run.get(SKIP_REASON))]  # fmt: skip

    def shows_skipped(self, flow, reason):
        """Why the list never shows a start of the flow skipped, saying `reason`, if it does not."""
        return self._until(flow, lambda runs: self._scheduled(runs, SKIPPED, reason),
                           "a start skipped, saying %r" % reason)  # fmt: skip

    def none_waiting(self, flow):
        """Why a run of the flow is waiting, in the latest list, if one is."""
        waiting = [run for run in self.list_runs(flow) if run.get(STATE) == WAITING]
        return "runs of %s are waiting: %r" % (flow, waiting) if waiting else None

    def skipped_then_waiting(self, flow, reason):
        """Why the list never shows a start skipped, saying `reason`, and a later start waiting, if it does not."""

        def found(runs):
            ordered = self._scheduled(runs)  # newest first
            later = [index for index, run in enumerate(ordered) if run.get(STATE) == WAITING]
            skipped = [index for index, run in enumerate(ordered) if run.get(STATE) == SKIPPED
                       and run.get(SKIP_REASON) == reason]  # fmt: skip
            return bool(later and skipped and min(later) < max(skipped))

        return self._until(flow, found, "a start skipped, saying %r, then a later one waiting" % reason)

    def scheduled_waiting(self, flow, count):
        """Why the list does not come to show `count` starts of the flow waiting, if it does not."""
        return self._until(flow, lambda runs: len(self._scheduled(runs, WAITING)) == count,
                           "%d start(s) waiting" % count)  # fmt: skip

    def skipped_starts(self, flow, count, reason):
        """Why the list does not come to show `count` starts of the flow skipped, saying `reason`, if it does not."""
        return self._until(flow, lambda runs: len(self._scheduled(runs, SKIPPED, reason)) == count,
                           "%d start(s) skipped, saying %r" % (count, reason))  # fmt: skip

    def scheduled_run(self, flow):
        """The id of the first run of the flow started by its schedule, once the list shows one."""
        why = self._until(flow, lambda runs: self._scheduled(runs), "a run started by the schedule")
        if why is not None:
            raise AssertionError(why)
        run_id = self._scheduled(self.runs_listed)[-1][RUN_ID]
        self.workers.runs.append((flow, run_id))
        return run_id

    # -- each start, one run ---------------------------------------------------

    def _starts(self, flow):
        """(scheduled time, number of runs) of each start of the flow on its schedule, oldest first."""
        with psycopg.connect(self.world.scenario_database, autocommit=True) as connection:
            return connection.execute(_SCHEDULED_STARTS, {"name": flow_name(flow)}).fetchall()

    def one_run_per_start(self, flow, starts=2):
        """Why the flow's starts, at least `starts` of them by the deadline, are not each one run a minute apart."""
        while len(self._starts(flow)) < starts and time.monotonic() < self.deadline:
            time.sleep(POLL_S)
        made = self._starts(flow)
        if len(made) < starts:
            return "only %d start(s) of %s were made: %r" % (len(made), flow, made)
        doubled = [(at, count) for at, count in made if count != 1]
        gaps = [(earlier, later) for (earlier, _), (later, _) in zip(made, made[1:], strict=False)
                if later - earlier != timedelta(minutes=1)]  # fmt: skip
        if doubled or gaps:
            return "starts with other than one run: %r; minutes skipped between: %r" % (doubled, gaps)
        return None

    # -- the list of workers -----------------------------------------------------

    def _scheduler_named(self):
        """The server `fcon workers --json` names as scheduling, or None."""
        listing, result = self.workers.list_workers()
        if listing is None:
            raise AssertionError("the workers could not be listed: %r" % result)
        self.workers_listed = listing
        scheduler = listing.get(SCHEDULER_KEY)
        return scheduler.get(SCHEDULER_SERVER) if scheduler else None

    def _names(self, processes, within_s):
        """Why the list of workers does not come to name one of the processes as scheduling, within_s, if not."""
        wanted = {self._process_id(process) for process in processes}
        deadline = time.monotonic() + within_s
        named = None
        while True:
            named = self._scheduler_named()
            if named and named.rsplit(":", 1)[-1] in wanted:
                return None
            if time.monotonic() > deadline:
                return "after %d s the list of workers names %r as scheduling, not the server of process %s: %r" % (
                    within_s, named, " or ".join(sorted(wanted)), self.workers_listed)  # fmt: skip
            time.sleep(POLL_S)

    def names_one_of_ours(self):
        return self._names([process for process in (self.first, self.second) if process is not None], MARGIN_S)

    def names_first(self):
        return self._names([self.first], MARGIN_S)

    def names_second(self, within_s):
        return self._names([self.second], within_s)


def _past_the_hours_first_minutes():
    """Waits, at most two minutes, until the hour is more than two minutes old (UTC)."""
    now = datetime.now(UTC)
    if now.minute < 2:
        time.sleep(120 - now.minute * 60 - now.second)
