"""Retention (events-and-readiness design decision 9): the sweeper's job run
with its clock moved past every keeping time a scenario names, and what it
left: a version's state and its record blocks, the inbox, a task's log lines,
and a record followed on a route once its answers are gone.

No command runs the job or shows a version's blocks, so the job runs through
support/engine_work.py (`retention`, written against the design) and what it
left is read from the scenario's database. A replay and a record followed go
through the deliveries' commands (pages/delivery_commands.py).

The days the clock moves, the tables read and the texts the steps rely on live here.
"""

import json

import psycopg

# Past every keeping time the scenarios name: records 14 days, answers 30, events 7, logs 30.
DAYS_AHEAD = 60

EXPIRED, SEALED = "expired", "sealed"
EXPIRED_REFUSAL = "expired"  # a refused replay says the version's records have expired
APPLIED = "applied"
# `fcon data follow --json` of a record whose answers are gone: its latest delivery's state on the route.
FOLLOWED_STATE = "state"

_VERSIONS = """
    SELECT version.number, version.state, part."values"::text,
        (SELECT count(*) FROM fcon.record_block AS block
         WHERE block.tenant_id = version.tenant_id AND block.version_id = version.id) AS blocks
    FROM fcon.version AS version
    JOIN fcon.partition AS part ON part.tenant_id = version.tenant_id AND part.id = version.partition_id
    JOIN fcon.catalog_entry AS dataset ON dataset.tenant_id = version.tenant_id AND dataset.id = version.dataset_id
    WHERE dataset.name = %(dataset)s AND version.number = %(number)s
"""

_LOG_LINES = """
    SELECT count(*) FROM fcon.task_log_line AS line
    JOIN fcon.task AS task ON task.tenant_id = line.tenant_id AND task.id = line.task_id
    WHERE task.run_id = %(run_id)s AND task.kind = 'read'
"""


def _of_slice(values_text, shop, day):
    """Whether a slice's values (JSON) are the shop's and the day's: one value is the shop, one starts with the day."""
    values = [str(value) for value in json.loads(values_text).values()]
    return str(shop) in values and any(value.startswith(day.isoformat()) for value in values)


class Retention:
    """The retention job, run with its clock moved ahead, and what it kept."""

    def __init__(self, world, workers):
        self.world = world
        self.workers = workers  # pages/workers.py: runs support/engine_work.py on the scenario's database
        self.logged_run = None  # the run whose read logged its lines

    def keeping_time_passes(self):
        """The retention job run once, its clock DAYS_AHEAD days ahead."""
        self.workers.engine_work("retention", {"days": DAYS_AHEAD})
        self.world.screen.note("the retention job ran, its clock %d days ahead" % DAYS_AHEAD)

    def _rows(self, query, **params):
        with psycopg.connect(self.world.product_database_url(), autocommit=True) as connection:
            return connection.execute(query, params).fetchall()

    def version(self, dataset, number, shop, day):
        """(state, record blocks) of that version of the shop's slice of that day; fails when there is none."""
        rows = self._rows(_VERSIONS, dataset=dataset, number=number)
        found = [(state, blocks) for _number, state, values, blocks in rows if _of_slice(values, shop, day)]
        if len(found) != 1:
            raise AssertionError("expected one version %d of shop %s on %s; found %r" % (number, shop, day, rows))
        return found[0]

    def log_lines(self):
        """How many log lines the logged read's task holds."""
        return self._rows(_LOG_LINES, run_id=self.logged_run)[0][0]

    @staticmethod
    def followed_applied_without_bodies(followed):
        """Why the followed record does not show it applied, without what was sent and answered, if it does not."""
        if followed.get(FOLLOWED_STATE) == APPLIED and followed.get("sent") is None and followed.get("answer") is None:
            return None
        return "expected order followed as %s, its sent and answer no longer kept; %r" % (APPLIED, followed)
