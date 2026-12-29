"""The engine the events-and-readiness scenarios run on: a server (its
scheduler leader closes the day's runs and checks readiness every tick) and a
worker hosting the scenario's project (pages/events_project.py), both on the
scenario's own database, and the operator's settings of the project's entries.

The engine is started lazily, by the first step that needs work done, so that
every Given has declared and recorded the project first: a worker hosts the
version recorded last. A flow is switched off until the operator switches it on
(the catalog's default), so the project's flows are switched on as setup, as an
operator would, unless the scenario says one is off.

Runs of a flow a scenario queues by hand go through support/engine_work.py
(`queue-run`), as the deliveries' worker scenarios do; their tasks are read
from the scenario's database. A full comparison of a polled dataset (#207) is
queued the same way, marked as a comparison as the scheduler marks one; whether
one started is read from the runs' `is_comparison`. A comparison the scheduler missed while
the server was down (`past-start` of a comparison) makes one due at once: the scheduler catches
up with it unless the comparison is switched off. Its schedule is set on the dataset's
Settings page (pages/data_pages.py), as an operator does.

Every setting name, environment and state the steps rely on lives here.
"""

import time

import psycopg

from pages import delivery_project as dp
from pages.scheduling import ENVIRONMENT

# The settings as the words name them; pages/catalog_commands.py SETTING_NAMES gives their names in `fcon settings`.
SWITCH, ON, OFF = "switch", "on", "off"
SCHEDULE = "schedule"
READINESS_INTERVAL = "readiness interval"
VALUE_OF_WORDS = {"run again": "run-again", "ignore": "ignore", "warn": "warn"}
# The readiness interval the scenarios run with unless they set one: the catalog's 5 minutes would hold
# back a second start (another shop's, a late run) longer than a scenario waits.
SHORT_INTERVAL = "1s"

CLAIMED = "claimed"
ENDED_STATES = ("done", "failed", "cancelled")
POLL_S = 1.0
EVENTS_DUE_WITHIN_S = 30  # pushed events are sealed together a few seconds after the first
CLAIMED_WITHIN_S = 120  # a worker's first start syncs uv's environment
MISSED_WHILE_DOWN = "missed while down"  # what the seeded start of a comparison says it was skipped for

_READ_TASK = """
    SELECT task.id, task.state FROM fcon.task AS task
    WHERE task.run_id = %(run_id)s AND task.kind = 'read'
"""

# Whether every seal of pushed events may be claimed by now: one is due a few seconds after its first event.
_SEALS_DUE = """
    SELECT count(*) > 0 AND bool_and(not_before <= statement_timestamp())
    FROM fcon.task WHERE kind = 'seal' AND is_hosted AND state = 'queued'
"""
# When the route's first delivery was applied, and when the run's first read started.
_DELIVERED_AND_READ = """
    SELECT
        (SELECT min(delivery.applied_at) FROM fcon.delivery AS delivery
         JOIN fcon.catalog_entry AS route ON route.tenant_id = delivery.tenant_id AND route.id = delivery.route_id
         WHERE route.name = %(route)s),
        (SELECT min(attempt.started_at) FROM fcon.task_attempt AS attempt
         JOIN fcon.task AS task ON task.tenant_id = attempt.tenant_id AND task.id = attempt.task_id
         WHERE task.run_id = %(run_id)s AND task.kind = 'read')
"""

_TASK_STATE = "SELECT state FROM fcon.task WHERE id = %(id)s"
_NOW = "SELECT statement_timestamp()"
# The flow's runs started by its schedule since a time, by state (several-triggers: the polls), and its comparisons.
_SCHEDULED_SINCE = """
    SELECT run.state FROM fcon.run AS run
    JOIN fcon.catalog_entry AS flow ON flow.tenant_id = run.tenant_id AND flow.id = run.flow_id
    WHERE flow.name = %(flow)s AND run.started_by = 'schedule' AND NOT run.is_comparison
        AND run.created_at > %(since)s
"""
# The flow's comparisons made since a time, but the one the scenario seeded: started, or recorded skipped.
_COMPARISONS_SINCE = """
    SELECT run.started_by, run.skip_reason FROM fcon.run AS run
    JOIN fcon.catalog_entry AS flow ON flow.tenant_id = run.tenant_id AND flow.id = run.flow_id
    WHERE flow.name = %(flow)s AND run.is_comparison AND run.created_at > %(since)s AND run.id <> %(seeded)s
"""
_RUN_LOG = "SELECT message FROM fcon.task_log_line WHERE run_id = %(run_id)s ORDER BY logged_at"
# The route's deliveries not yet settled: waiting, or being applied or reversed.
_UNSETTLED = """
    SELECT count(*) FROM fcon.delivery AS delivery
    JOIN fcon.catalog_entry AS route ON route.tenant_id = delivery.tenant_id AND route.id = delivery.route_id
    WHERE route.name = %(route)s AND delivery.state IN ('waiting', 'applying', 'reversing')
"""


class ScenarioEngine:
    """The scenario's server and worker, its flows switched on, and the operator's settings."""

    def __init__(self, world, catalog, workers, server_commands, project):
        self.world = world
        self.catalog = catalog
        self.workers = workers  # pages/workers.py: starts `fcon worker` and queues runs
        self.server_commands = server_commands  # pages/server_commands.py: starts the environment's server
        self.project = project  # pages/events_project.py
        self.running_version = None  # the project version the worker hosts
        self.switched_off = set()  # the flows the scenario keeps off, by local name

    # -- settings ------------------------------------------------------------------

    def set(self, name, setting, value):
        """`fcon settings set <name> <setting> <value>` (the setting as the words name it), which must end well."""
        result = self.catalog.set(name, setting, value)
        if not result.ended_well():
            raise AssertionError("the %s of %s was not set to %r: %r" % (setting, name, value, result))

    def set_dataset(self, local, words, value):
        """The operator's value of a dataset's setting, named as the words name it ('late data', 'run again')."""
        self.set(self.project.full_name(local), words, VALUE_OF_WORDS.get(value, value))

    def short_interval(self, *datasets):
        """The datasets' readiness interval made short, as setup: see SHORT_INTERVAL."""
        for local in datasets:
            self.set(self.project.full_name(local), READINESS_INTERVAL, SHORT_INTERVAL)

    def switch_on(self, *flows):
        """The flows switched on, as an operator does, but those the scenario keeps off."""
        for local in flows:
            if local not in self.switched_off:
                self.set(self.project.flow_name(local), SWITCH, ON)

    def give_schedule(self, flow, schedule):
        """The operator gives the flow a schedule, where its code gives none."""
        self.set(self.project.flow_name(flow), SCHEDULE, schedule)

    def switch_off(self, flow):
        self.switched_off.add(flow)
        self.set(self.project.flow_name(flow), SWITCH, OFF)

    # -- the server and the worker ----------------------------------------------------

    def server_running(self):
        """The scenario's server, started now unless it runs, with no worker: for what the dashboard shows."""
        self.server_commands.start(ENVIRONMENT)

    def running(self):
        """The server and a worker hosting the project's latest version, started now unless they run."""
        version = self.project.version_text()
        if self.running_version is not None:
            if self.running_version != version:
                raise AssertionError("the project was recorded again (%s) after its worker started on %s"
                                     % (version, self.running_version))  # fmt: skip
            return
        self.server_commands.start(ENVIRONMENT)
        self.workers.folders[(dp.PACKAGE, version)] = self.project.folder
        self.workers.latest[dp.PACKAGE] = version
        self.workers.start_versions((dp.PACKAGE, version))
        self.running_version = version

    def stop_server(self):
        """The scenario's server stopped at once, its whole process tree."""
        self.world.stop_own_product()
        self.world.screen.note("the server stopped")

    def start_server_again(self):
        self.world.start_own_product()
        self.world.screen.note("the server started again")

    # -- runs queued by hand ------------------------------------------------------------

    def queue_run(self, flow):
        """A run of the project's flow, queued by hand with its plan task on the running version: its id."""
        self.running()
        asked = {"package": dp.PACKAGE, "flow": flow, "version": self.running_version}
        run_id = self.workers.engine_work("queue-run", asked)["run_id"]
        self.workers.runs.append((flow, run_id))
        self.world.screen.note("a run of %s queued (run %s)" % (flow, run_id))
        return run_id

    def queue_comparison(self, flow):
        """A run of the full comparison of the flow's dataset, queued by hand as the scheduler queues one: its id."""
        self.running()
        asked = {"package": dp.PACKAGE, "flow": flow, "version": self.running_version, "comparison": True}
        run_id = self.workers.engine_work("queue-run", asked)["run_id"]
        self.workers.runs.append((flow, run_id))
        self.world.screen.note("a full comparison of %s queued (run %s)" % (flow, run_id))
        return run_id

    def queue_before_the_worker(self, flow):
        """A run of the flow queued while no worker runs: its id."""
        asked = {"package": dp.PACKAGE, "flow": flow, "version": self.project.version_text()}
        run_id = self.workers.engine_work("queue-run", asked)["run_id"]
        self.workers.runs.append((flow, run_id))
        self.world.screen.note("a run of %s queued, with no worker running (run %s)" % (flow, run_id))
        return run_id

    def pushed_events_are_due(self):
        """Waits until the pushed events may be taken: from then on nothing but the order holds them back."""
        deadline = time.monotonic() + EVENTS_DUE_WITHIN_S
        while not self._rows(_SEALS_DUE)[0][0]:
            if time.monotonic() > deadline:
                raise AssertionError("the pushed events were not due within %d s" % EVENTS_DUE_WITHIN_S)
            time.sleep(POLL_S)

    def delivered_before_read(self, route, run_id):
        """Why the route's first delivery was not applied before the run's first read started, if it was not."""
        delivered, read = self._rows(_DELIVERED_AND_READ, route=route, run_id=run_id)[0]
        if delivered is not None and (read is None or delivered < read):
            return None
        return "the first delivery was applied at %s, and the run's first read started at %s" % (delivered, read)

    def _rows(self, query, **params):
        with psycopg.connect(self.world.scenario_database, autocommit=True) as connection:
            return connection.execute(query, params).fetchall()

    def read_claimed(self, run_id):
        """The id of the run's read task once a worker has claimed it; fails when none did in time."""
        deadline = time.monotonic() + CLAIMED_WITHIN_S
        while time.monotonic() < deadline:
            rows = self._rows(_READ_TASK, run_id=run_id)
            if rows and rows[0][1] == CLAIMED:
                return rows[0][0]
            time.sleep(POLL_S)
        raise AssertionError("no worker claimed the read of run %s within %d s; its read: %r; the worker printed:\n%s"
                             % (run_id, CLAIMED_WITHIN_S, self._rows(_READ_TASK, run_id=run_id),
                                self.workers.output()))  # fmt: skip

    def run_log_says(self, run_id, *fragments):
        """Why no line of the run's task logs, nor of what the worker printed, says every one of `fragments`, if
        none does: the worker's own count of a read's records may be in either."""
        lines = [row[0] for row in self._rows(_RUN_LOG, run_id=run_id)] + self.workers.output().splitlines()
        if any(all(fragment in line for fragment in fragments) for line in lines):
            return None
        return "no line of the run's logs or the worker's output says %r; the last say:\n%s" % (
            fragments, "\n".join(lines[-40:]))  # fmt: skip

    def deliveries_settled(self, route, within_s):
        """Why the route (named in full) still has a delivery waiting or being applied after within_s, if it has."""
        deadline = time.monotonic() + within_s
        while (unsettled := self._rows(_UNSETTLED, route=route)[0][0]) > 0:
            if time.monotonic() > deadline:
                return "%d deliveries to %s still waiting or being applied after %d s" % (unsettled, route, within_s)
            time.sleep(POLL_S)
        return None

    def now(self):
        """The database's time now: what a later run's start is compared with."""
        return self._rows(_NOW)[0][0]

    def scheduled_poll_since(self, flow, since, within_s):
        """Why no run of the flow (named in full) started by its schedule after `since`, not a comparison, succeeded
        within_s, if none did."""
        deadline = time.monotonic() + within_s
        while "succeeded" not in (states := [row[0] for row in self._rows(_SCHEDULED_SINCE, flow=flow, since=since)]):
            if time.monotonic() > deadline:
                return "no poll of %s started by its schedule succeeded within %d s; its runs since: %r" % (
                    flow, within_s, states)  # fmt: skip
            time.sleep(POLL_S)
        return None

    def missed_comparison(self, flow, hours_ago):
        """A start of the flow's full comparison at the top of the hour `hours_ago` back, recorded skipped as a
        server that was down then would have left it: every start of its schedule since is due now, and the
        scheduler catches up with the newest at its next tick, unless the comparison is off. The run's id."""
        asked = {"package": dp.PACKAGE, "flow": flow, "hours_ago": hours_ago, "reason": MISSED_WHILE_DOWN,
                 "comparison": True}  # fmt: skip
        seeded = self.workers.engine_work("past-start", asked)
        self.world.screen.note("the full comparison of %s last started %d hours ago" % (flow, hours_ago))
        return seeded["run_id"]

    def no_comparison_problem(self, flow, since, seeded, for_s):
        """Why a full comparison of the flow (named in full) was made, started or recorded skipped, after `since`
        and in the next for_s, but the seeded one, if one was."""
        deadline = time.monotonic() + for_s
        while time.monotonic() < deadline:
            made = self._rows(_COMPARISONS_SINCE, flow=flow, since=since, seeded=seeded)
            if made:
                return "full comparisons of %s were made, (started by, skipped because): %r" % (flow, made)
            time.sleep(POLL_S)
        return None

    def sealed_by_slice(self, dataset, field):
        """{the slice's value of `field`: the records of its sealed versions} of the dataset (a local name)."""
        asked = {"package": dp.PACKAGE, "dataset": dataset, "field": field}
        return self.workers.engine_work("sealed-by-slice", asked)["slices"]

    def sealed_records(self, dataset):
        """The records of the dataset's (a local name) sealed versions, version by version."""
        asked = {"package": dp.PACKAGE, "dataset": dataset, "state": "sealed",
                 "database_url": self.world.scenario_database}  # fmt: skip
        return self.workers.engine_work("stored", asked)["records"]

    def task_state(self, task_id):
        return self._rows(_TASK_STATE, id=task_id)[0][0]

    def run_succeeded(self, run_id):
        """Why the run did not succeed in time, if it did not (pages/workers.py)."""
        return self.workers.run_succeeded(run_id)
