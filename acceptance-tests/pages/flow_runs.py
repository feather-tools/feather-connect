"""Running the flow package "shop-flows" of a connector's scenarios: its runs on a worker, the events
pushed to it, its deliveries waited for, and what its reads stored.

A page object for one connector package (pages/postgres_project.py, pages/http_project.py) builds
on `FlowRuns`: it declares the flow package's code, sets its connection's sides in
`ensure_recorded`, and names the flow and the route its scenario is about (`flow`, `route`).
What a run stored, its deliveries and their attempts are read from the scenario's database.
"""

import time
import uuid

import psycopg

from pages.connector_project import PACKAGE, ConnectorProject
from pages.database_commands import Result
from pages.workers import DELIVERY_ENDED_STATES
from support import stack

APPLIED = "applied"  # the state of a delivery that ended well
DATA = "data"  # the hub's commands about a dataset and its deliveries
POLL_S = 1.0
STORED_WITHIN_S = 90  # a worker's start, its host's, a few seconds until the events are sealed, and the fetch

_DELIVERIES = """
    SELECT delivery.id::text, delivery.state, (
        SELECT string_agg(coalesce(attempt.error_message, ''), ' | ' ORDER BY attempt.number)
        FROM fcon.delivery_attempt AS attempt
        WHERE attempt.tenant_id = delivery.tenant_id AND attempt.delivery_id = delivery.id
    ), (
        SELECT count(*) FROM fcon.task AS task
        WHERE task.tenant_id = delivery.tenant_id AND task.delivery_id = delivery.id AND task.state = 'failed'
    )
    FROM fcon.delivery AS delivery
    JOIN fcon.catalog_entry AS route ON route.tenant_id = delivery.tenant_id AND route.id = delivery.route_id
    WHERE route.name = %(name)s
    ORDER BY delivery.created_at
"""


class Delivery:
    """A delivery of a route as the hub's ledger holds it: its id, its state, its attempts' messages, its failed tasks."""

    def __init__(self, row):
        self.id, self.state, messages, self.failed_tasks = row
        self.messages = messages or ""

    def __repr__(self):
        return "delivery %s %s (%s; %d failed task(s))" % (self.id, self.state, self.messages, self.failed_tasks)


class FlowRuns(ConnectorProject):
    """A connector's flow package that is run: its runs, its events, its deliveries and what it stored."""

    def __init__(self, world, catalog, workers, connections):
        super().__init__(world, catalog, workers, connections)
        self.workers_catalog = catalog  # pages/catalog_commands.py: the operator's `fcon settings set`
        self.flow = None  # the flow "the flow" means: the one declared last
        self.route = None  # the route the scenario's deliveries go to
        self.runs_of_flow = []  # the ids of the runs of the scenario's flow, in order
        self.stored_before = []  # the dataset's records stored before the latest run

    # -- runs and events ------------------------------------------------------------------

    def _queue(self):
        """A run of the scenario's flow at the recorded version, a worker for the flow package started unless one runs."""
        self.ensure_recorded()
        if self.workers.is_running():
            return self.workers.queue_project_flow(self.folder, PACKAGE, self.flow, self.recorded[-1])
        return self._run(self.flow)

    def run(self):
        """A run of the scenario's flow, to its successful end, and the deliveries it made, each applied."""
        before = len(self.deliveries())
        self.stored_before = self.stored(self.latest_dataset) if self.runs_of_flow else []
        run_id = self._queue()
        self.runs_of_flow.append(run_id)
        why = self.workers.run_succeeded(run_id)
        if why:
            raise AssertionError(why)
        if self.route is not None:
            made = self.wait_for_deliveries(before)
            not_applied = [delivery for delivery in made if delivery.state != APPLIED]
            if not_applied:
                raise AssertionError("the run's deliveries did not apply: %r\n%s" % (made, self.workers.output()))

    def run_failing(self):
        """A run of the scenario's flow, queued: its id. Its end is for the step that checks it."""
        run_id = self._queue()
        self.runs_of_flow.append(run_id)
        return run_id

    def tell_of(self, order_id):
        """An event naming that order of the latest dataset pushed (`fcon data push`), the flow switched on and a
        worker running."""
        self.ensure_recorded()
        if not self.workers.is_running():
            switched = self.workers_catalog.set(self.full_name(self.flow), "switch", "on")
            assert switched.ended_well(), "the flow was not switched on: %r" % switched
            self.workers.folders[(PACKAGE, self.recorded[-1])] = self.folder
            self.workers.start_versions((PACKAGE, self.recorded[-1]))
        file = self.folder / "event.jsonl"
        file.write_text('{"id": "%s", "key": "%d"}\n' % (uuid.uuid4().hex, order_id), encoding="utf-8")
        pushed = self._fcon([DATA, "push", self.full_name(self.latest_dataset), str(file)])
        assert pushed.ended_well(), "the event was not taken: %r" % pushed

    def comes_to(self, holds, what):
        """Why `holds()` never came true in time, naming `what`, if it did not."""
        deadline = time.monotonic() + STORED_WITHIN_S
        while not holds():
            if time.monotonic() > deadline:
                return "the dataset did not come to %s within %d s: %r; the worker printed:\n%s" % (
                    what, STORED_WITHIN_S, self.stored(self.latest_dataset), self.workers.output())  # fmt: skip
            time.sleep(POLL_S)
        return None

    # -- deliveries ------------------------------------------------------------------------

    def deliveries(self):
        """The deliveries of the scenario's route, in the order they were made."""
        if self.route is None or not self.recorded:
            return []
        with psycopg.connect(self.world.scenario_database, autocommit=True) as connection:
            rows = connection.execute(_DELIVERIES, {"name": self.full_name(self.route)}).fetchall()
        return [Delivery(row) for row in rows]

    def wait_for_deliveries(self, before):
        """The route's deliveries made after the first `before`, once there is one and every one has ended."""
        deadline = time.monotonic() + stack.COMMAND_TIMEOUT_S
        while time.monotonic() < deadline:
            made = self.deliveries()[before:]
            if made and all(delivery.state in DELIVERY_ENDED_STATES for delivery in made):
                return made
            self.between_looks_at_deliveries()
            time.sleep(POLL_S)
        raise AssertionError("the route %s's deliveries did not end: %r\n%s" % (self.route, self.deliveries(),
                                                                              self.workers.output()))  # fmt: skip

    def between_looks_at_deliveries(self):
        """What a project does while its deliveries are waited for: nothing, unless it skips their waits."""

    def latest_delivery(self):
        """The route's latest delivery."""
        made = self.deliveries()
        if not made:
            raise AssertionError("the route %s has no delivery" % self.route)
        return made[-1]

    def delivery_failed_saying(self, *texts):
        """Why no delivery of the route ended failed, saying every one of `texts`, if none did."""
        return self.workers.route_delivery_failed_saying(self.full_name(self.route), *texts)

    # -- the hub's commands, and what the reads stored ----------------------------------------

    def _fcon(self, arguments):
        """An `fcon` command on the scenario's database, as the operator runs it."""
        settings = {"FCON_DATABASE_URL": self.world.scenario_database, "PYTHONIOENCODING": "utf-8"}
        code, out, err, timed_out = stack.finish_fcon(stack.start_fcon(arguments, settings))
        self.world.screen.command("fcon " + " ".join(arguments), out + err, code)
        return Result(" ".join(arguments), code, out, err, timed_out)

    def stored(self, dataset):
        """The records the dataset's sealed versions hold, version by version."""
        asked = {"package": PACKAGE, "dataset": dataset, "state": "sealed"}
        return self.workers.engine_work("stored", asked)["records"]

    def read_failed_saying(self, *texts):
        """Why the latest run of the flow did not fail, its read saying every one of `texts`, if it did not."""
        return self.workers.run_failed_saying(self.runs_of_flow[-1], *texts)
