"""The shop sending events: `fcon data push <dataset> <file>`, the developer's
stand-in for the webhook receiver (events-and-readiness design decision 10),
and what the inbox holds.

The file is JSON lines: `{"id": "evt-1", "record": {...}}` for a full event,
`{"id": "evt-2", "key": "1001"}` for a trigger event (a full event with `"deleted": true`
says its record was deleted), each with an optional
`sequence` (the source's own number) and `time` (the event's own time, ISO
8601). The command prints how many events it took and how many were repeats.

No command lists the inbox yet, so what it holds is read from the scenario's
database, by the tables and columns of the design's § Tables: `fcon.inbox_event`
(one row per event taken: its `event_id`, `key`, `state`) and
`fcon.inbox_event_id` (one row per event id, counting its `repeats`).

The command, the file's shape, the output's words and the inbox's tables live here.
"""

import json
import os
import re
import tempfile
import time
import uuid

import psycopg

from pages.database_commands import Result
from support import stack

DATA, PUSH = "data", "push"
DATABASE_SETTING = "FCON_DATABASE_URL"
PIPE_ENCODING = {"PYTHONIOENCODING": "utf-8"}

# What `fcon data push` prints: how many events it took, and how many were repeats.
TAKEN = re.compile(r"(\d+) (?:events? )?taken")
REPEATED = re.compile(r"(\d+) (?:events? )?repeat")

# The inbox's states (design decision 1).
WAITING, DONE, SET_ASIDE = "waiting", "done", "set_aside"
# A record set aside because its fetch failed, as `fcon data set-aside <route> --json` gives its kind.
FETCH_FAILED = "fetch_failed"
# What a record set aside because it kept changing while it was read says (newest-version-wins, design decision 4:
# "it kept changing while it was read: send its event again").
KEPT_CHANGING = "kept changing"
POLL_S = 1.0

_EVENT = """
    SELECT event.state FROM fcon.inbox_event AS event
    JOIN fcon.catalog_entry AS dataset ON dataset.tenant_id = event.tenant_id AND dataset.id = event.dataset_id
    WHERE dataset.name = %(dataset)s AND event.event_id = %(event_id)s
"""

_EVENTS_OF = """
    SELECT event.event_id, event.state FROM fcon.inbox_event AS event
    JOIN fcon.catalog_entry AS dataset ON dataset.tenant_id = event.tenant_id AND dataset.id = event.dataset_id
    WHERE dataset.name = %(dataset)s AND event.event_id = ANY(%(event_ids)s)
"""

_REPEATS = """
    SELECT taken.repeats FROM fcon.inbox_event_id AS taken
    JOIN fcon.catalog_entry AS dataset ON dataset.tenant_id = taken.tenant_id AND dataset.id = taken.dataset_id
    WHERE dataset.name = %(dataset)s AND taken.event_id = %(event_id)s
"""

_IN_STATE = """
    SELECT count(*) FROM fcon.inbox_event AS event
    JOIN fcon.catalog_entry AS dataset ON dataset.tenant_id = event.tenant_id AND dataset.id = event.dataset_id
    WHERE dataset.name = %(dataset)s AND event.state = %(state)s
"""


def full_event(order_id, status, event_id=None, sequence=None, time=None):
    """A full event: the order itself, as the shop sends it."""
    return _event({"id": event_id or new_event_id(), "record": {"order_id": order_id, "status": status}}, sequence, time)


def trigger_event(order_id, event_id=None, time=None):
    """A trigger event: it only names the order."""
    return _event({"id": event_id or new_event_id(), "key": str(order_id)}, None, time)


def deleted_event(order_id, event_id=None):
    """A full event that says the order was deleted: the order by its key, and `deleted`."""
    return {"id": event_id or new_event_id(), "record": {"order_id": order_id}, "deleted": True}


def _event(event, sequence, time):
    if sequence is not None:
        event["sequence"] = sequence
    if time is not None:
        event["time"] = time.isoformat()
    return event


def new_event_id():
    return "evt-%s" % uuid.uuid4().hex[:12]


class EventCommands:
    """The shop's events pushed with `fcon data push`, and the inbox they wait in."""

    def __init__(self, world, project, deliveries):
        self.world = world
        self.project = project  # pages/events_project.py: the dataset's full name
        self.deliveries = deliveries  # pages/delivery_commands.py: the records set aside on a route
        self.result = None
        self.pushed = []  # every event pushed, in order

    def _dataset(self):
        return self.project.orders_dataset

    def push(self, events):
        """`fcon data push <orders> <file>` of those events, in order: its result."""
        handle, path = tempfile.mkstemp(prefix="fcon-events-", suffix=".jsonl")
        try:
            with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as file:
                file.writelines(json.dumps(event) + "\n" for event in events)
            arguments = [DATA, PUSH, self._dataset(), path]
            settings = {DATABASE_SETTING: self.world.product_database_url(), **PIPE_ENCODING}
            code, out, err, timed_out = stack.finish_fcon(stack.start_fcon(arguments, settings))
        finally:
            os.remove(path)
        self.result = Result(" ".join(arguments[:3] + ["<%d events>" % len(events)]), code, out, err, timed_out)
        self.world.screen.command("fcon " + self.result.command, out + err, code)
        self.pushed.extend(events)
        return self.result

    def pushed_well(self, events):
        """Pushes the events; fails the step when the command did not end well."""
        result = self.push(events)
        if not result.ended_well():
            raise AssertionError("`fcon data push` did not end well; %r" % result)
        return result

    def said_taken(self, taken, repeated=None):
        """Why the latest push did not say it took `taken` events (and `repeated` repeats), if it did not."""
        text = self.result.output
        found_taken, found_repeated = TAKEN.search(text), REPEATED.search(text)
        took = int(found_taken[1]) if found_taken else None
        repeats = int(found_repeated[1]) if found_repeated else 0
        if took == taken and repeated in (None, repeats):
            return None
        return "expected the push to say %d taken%s; %r" % (
            taken, "" if repeated is None else ", %d repeated" % repeated, self.result)  # fmt: skip

    # -- the inbox ---------------------------------------------------------------------

    def _rows(self, query, **params):
        with psycopg.connect(self.world.product_database_url(), autocommit=True) as connection:
            return connection.execute(query, {"dataset": self._dataset(), **params}).fetchall()

    def event_states(self, event_id):
        """The state of each inbox row of that event id."""
        return [row[0] for row in self._rows(_EVENT, event_id=event_id)]

    def states_of(self, event_ids):
        """The states of the inbox rows of those event ids, by id, in one query; an id the inbox lacks is left out."""
        found = {}
        for event_id, state in self._rows(_EVENTS_OF, event_ids=list(event_ids)):
            found.setdefault(event_id, []).append(state)
        return found

    def repeats(self, event_id):
        """How many repeats of the event id the inbox counted, or None when it holds no such id."""
        rows = self._rows(_REPEATS, event_id=event_id)
        return rows[0][0] if rows else None

    def waiting(self):
        """How many events of the orders wait in the inbox."""
        return self._rows(_IN_STATE, state=WAITING)[0][0]

    def comes_to_wait(self, count, within_s):
        """Why the inbox does not come to hold `count` events of the orders waiting within_s, if it does not."""
        deadline = time.monotonic() + within_s
        while self.waiting() != count:
            if time.monotonic() > deadline:
                return "the inbox holds %d events of the orders waiting, not %d, after %d s" % (
                    self.waiting(), count, within_s)  # fmt: skip
            time.sleep(POLL_S)
        return None

    def event_done_within(self, event_id, within_s):
        """Why the event is not done in the inbox (sealed, or found older than the one kept) within_s, if it is not."""
        deadline = time.monotonic() + within_s
        while self.event_states(event_id) != [DONE]:
            if time.monotonic() > deadline:
                return "the event %s is %r in the inbox after %d s, not done" % (
                    event_id, self.event_states(event_id), within_s)  # fmt: skip
            time.sleep(POLL_S)
        return None

    def set_aside_within(self, order_id, route, within_s):
        """Why the order is not set aside on the route, its fetch failed, within_s, if it is not."""
        deadline = time.monotonic() + within_s
        while True:
            listed = self.deliveries.set_aside(route)
            if any(str(each.get("key")) == str(order_id) and each.get("reason_kind") == FETCH_FAILED for each in listed):
                return None
            if time.monotonic() > deadline:
                return "order %s was not set aside as %s within %d s; set aside: %r" % (
                    order_id, FETCH_FAILED, within_s, listed)  # fmt: skip
            time.sleep(POLL_S)

    def set_aside_kept_changing_within(self, order_id, route, within_s):
        """Why the order is not set aside on the route, saying it kept changing while it was read, within_s, if not."""
        deadline = time.monotonic() + within_s
        while True:
            listed = self.deliveries.set_aside(route)
            if any(str(each.get("key")) == str(order_id) and KEPT_CHANGING in str(each.get("reason")) for each in listed):
                return None
            if time.monotonic() > deadline:
                return "order %s was not set aside saying %r within %d s; set aside: %r" % (
                    order_id, KEPT_CHANGING, within_s, listed)  # fmt: skip
            time.sleep(POLL_S)
