"""A side's sign-in as the steps ask about it: the token row the hub keeps for it in the scenario's
database, and what the simulated systems say of the tokens they gave.

The hub keeps one row per side of a connection that signs in with OAuth2, `fcon.connection_token`,
keyed by its `connection` and `side` (openspec/changes/oauth2-tokens, design decision 4): the
access token sealed (`access_sealed`) with when it expires (`expires_at`), the times of its last
token calls (`recent_calls`), its last refusal (`failed_at`, `failure`) and when the token address
may next be called (`next_attempt_at`). No command shows them all, so they are read here, and a
scenario's times are set here, as time passing would set them: a token with 4 minutes left, a
failure 2 minutes ago, five calls in the last five minutes. Times are the database's
(`statement_timestamp()`), the clock the hub compares them on (ADR 0029).

What a simulated system gave is read from its call log (`GET /api/systems/<system>/calls`,
newest first, the last 200 kept): its token calls and the calls of its API, counted since a mark
the scenario took.

Every table, column and path the steps rely on lives here; the steps only ask questions.
"""

from datetime import UTC, datetime, timedelta

import psycopg
from psycopg.rows import dict_row


TOKEN_TABLE = "fcon.connection_token"
POS_SYSTEM, ERP_SYSTEM = "pos-1", "erp-1"
TOKEN_PATH = "/oauth/token"  # each system's token address, under its own address
POS_BILLS_PATH = "/api/bills"
POS_PRICE_PATH = "/api/prices/%s"  # a price POS 1 is sent, by its material
PUT = "PUT"
CALLS_PATH = "/api/systems/%s/calls"
OK = 200
NOT_AUTHORIZED = 401

_ROW = "SELECT * FROM fcon.connection_token WHERE connection = %(connection)s AND side = %(side)s"
_TIME_LEFT = """
UPDATE fcon.connection_token SET expires_at = statement_timestamp() + make_interval(secs => %(seconds)s)
WHERE connection = %(connection)s AND side = %(side)s AND access_sealed IS NOT NULL
RETURNING id
"""
_EXPIRES_AT = """
UPDATE fcon.connection_token SET expires_at = %(at)s
WHERE connection = %(connection)s AND side = %(side)s AND access_sealed IS NOT NULL
RETURNING id
"""
_FAILED_AT = """
UPDATE fcon.connection_token SET failed_at = %(at)s
WHERE connection = %(connection)s AND side = %(side)s AND failed_at IS NOT NULL
RETURNING id
"""
_FORGET_TOKEN = """
UPDATE fcon.connection_token SET token_id = NULL, access_sealed = NULL, access_key_id = NULL, expires_at = NULL
WHERE connection = %(connection)s AND side = %(side)s
RETURNING id
"""
# Every time of the row moved back, as `minutes` passing would leave it.
_MOVE_BACK = """
UPDATE fcon.connection_token SET
    expires_at = expires_at - make_interval(mins => %(minutes)s),
    lease_until = lease_until - make_interval(mins => %(minutes)s),
    next_attempt_at = next_attempt_at - make_interval(mins => %(minutes)s),
    failed_at = failed_at - make_interval(mins => %(minutes)s),
    paused_until = paused_until - make_interval(mins => %(minutes)s),
    recent_calls = ARRAY(SELECT called - make_interval(mins => %(minutes)s) FROM unnest(recent_calls) AS called)
WHERE connection = %(connection)s AND side = %(side)s
RETURNING id
"""
# The token calls of the last minutes, as `minutes_ago` say, each answered busy; no good token held.
_BUSY_CALLS = """
UPDATE fcon.connection_token SET
    token_id = NULL, access_sealed = NULL, access_key_id = NULL, expires_at = NULL,
    failed_at = NULL, failure = NULL, paused_until = NULL, paused_token_id = NULL,
    lease_id = NULL, lease_until = NULL,
    next_attempt_at = statement_timestamp() - interval '1 second',
    recent_calls = ARRAY(SELECT statement_timestamp() - make_interval(mins => ago) FROM unnest(%(minutes_ago)s::int[]) AS ago)
WHERE connection = %(connection)s AND side = %(side)s
RETURNING id, recent_calls
"""
_READ_TASKS = """
SELECT id, state, not_before, tries_spent, records_read, claim_count
FROM fcon.task WHERE run_id = %(run_id)s AND kind = 'read' ORDER BY created_at
"""
_NOW = "SELECT statement_timestamp()"


class ConnectionTokens:
    """The token rows of the scenario's database, read and set as time passing would."""

    def __init__(self, world):
        self.world = world

    def _query(self, query, **params):
        """The rows of one statement on the scenario's database, each a dict."""
        with psycopg.connect(self.world.scenario_database, autocommit=True, row_factory=dict_row) as connection:
            return connection.execute(query, params).fetchall()

    def _set(self, query, connection, side, what, **params):
        """Runs an UPDATE of the side's row; fails the step when the side has no such row."""
        rows = self._query(query, connection=connection, side=side, **params)
        if not rows:
            raise AssertionError("the %s side of %s has no token row to set %s on: %r" % (
                side, connection, what, self.row(connection, side)))  # fmt: skip
        self.world.screen.note("the %s side of %s: %s" % (side, connection, what))
        return rows

    # -- what a side holds ---------------------------------------------------------------

    def row(self, connection, side):
        """The side's token row, as a dict, or None when it has none."""
        rows = self._query(_ROW, connection=connection, side=side)
        return rows[0] if rows else None

    def now(self):
        """The database's time now."""
        return self._query(_NOW)[0]["statement_timestamp"]

    def holds_good_token(self, connection, side):
        """Why the side holds no access token that is still good, if it holds none."""
        row = self.row(connection, side)
        if row is None or row.get("access_sealed") is None or row.get("expires_at") is None:
            return "the %s side of %s holds no access token: %r" % (side, connection, row)
        if row["expires_at"] <= self.now():
            return "the %s side of %s holds a token that expired at %s" % (side, connection, row["expires_at"])
        return None

    def token_id(self, connection, side):
        """The id of the access token the side holds now, or None."""
        row = self.row(connection, side)
        return None if row is None else row.get("token_id")

    def has_failed(self, connection, side):
        """Why the side's last sign-in is not recorded as failed, if it is not."""
        row = self.row(connection, side)
        if row is None or row.get("failed_at") is None:
            return "the %s side of %s has no failed sign-in: %r" % (side, connection, row)
        return None

    # -- setting a side's times, as time passing would ------------------------------------

    def leave_time(self, connection, side, left):
        """The side's access token left with `left` (a timedelta) before it expires; a negative one has run out."""
        self._set(_TIME_LEFT, connection, side, "its token's time left set to %s" % left, seconds=left.total_seconds())

    def expire_at(self, connection, side, at):
        """The side's access token good until `at`."""
        self._set(_EXPIRES_AT, connection, side, "its token good until %s" % at, at=at)

    def failed_at(self, connection, side, at):
        """The side's last failed sign-in recorded at `at`."""
        self._set(_FAILED_AT, connection, side, "its failed sign-in at %s" % at, at=at)

    def forget_token(self, connection, side):
        """The side holds no access token."""
        self._set(_FORGET_TOKEN, connection, side, "no access token held")

    def move_back(self, connection, side, minutes):
        """Every time of the side's row moved `minutes` back, as that much time passing would leave it."""
        self._set(_MOVE_BACK, connection, side, "its times moved %d minutes back" % minutes, minutes=minutes)

    def called_busy(self, connection, side, minutes_ago):
        """The side's token address called at each of `minutes_ago` (minutes before now), each answered busy, no good
        token held, and nothing else holding the next call back. Returns the times of those calls."""
        rows = self._set(_BUSY_CALLS, connection, side, "token calls %r minutes ago, each busy" % (minutes_ago,),
                         minutes_ago=list(minutes_ago))  # fmt: skip
        return rows[0]["recent_calls"]

    # -- a run's read task ---------------------------------------------------------------

    def read_tasks(self, run_id):
        """The run's read tasks: id, state, not_before, tries_spent, records_read, claim_count."""
        return self._query(_READ_TASKS, run_id=run_id)


def today_at(clock_time, after=None, before=None):
    """The time `clock_time` ("11:40") in UTC on the day that puts it after `after` or before `before` (each a
    datetime), the nearest such day."""
    hours, minutes = (int(part) for part in clock_time.split(":"))
    now = datetime.now(UTC)
    at = now.replace(hour=hours, minute=minutes, second=0, microsecond=0)
    if after is not None and at <= after:
        at += timedelta(days=1)
    if before is not None and at >= before:
        at -= timedelta(days=1)
    return at


class GivenTokens:
    """What the scenario's simulated systems say of the tokens they gave and the calls they answered."""

    def __init__(self, simulator):
        self.simulator = simulator
        self._marks = {}  # each system's count of calls in its log when the scenario took its mark

    def _calls(self, system):
        """The calls the system answered, newest first, as its call log gives them."""
        response = self.simulator.http().get(CALLS_PATH % system)
        if response.status != OK:
            raise AssertionError("the call log of %s was not read: %d %s" % (system, response.status, response.text()))
        return response.json()["calls"]

    def mark(self, *systems):
        """From now on, the calls of these systems are counted from here."""
        for system in systems:
            self._marks[system] = len(self._calls(system))

    def calls_since_mark(self, system):
        """The calls the system answered since the mark, oldest first."""
        calls = self._calls(system)
        new = calls[: len(calls) - self._marks.get(system, 0)]
        return list(reversed(new))

    def token_calls(self, system):
        """The calls of the system's token address since the mark, oldest first: each its status."""
        return [call for call in self.calls_since_mark(system) if call.get("path", "").endswith(TOKEN_PATH)]

    def tokens_given(self, system):
        """How many access tokens the system gave since the mark."""
        return sum(1 for call in self.token_calls(system) if call.get("status") == OK)

    def bills_calls(self):
        """The calls of POS 1's bills since the mark, oldest first."""
        return [call for call in self.calls_since_mark(POS_SYSTEM) if call.get("path", "").endswith(POS_BILLS_PATH)]

    def prices_kept(self, material):
        """How many prices of `material` POS 1 kept (each a `PUT` it answered 200) since the mark."""
        path = POS_PRICE_PATH % material
        return sum(1 for call in self.calls_since_mark(POS_SYSTEM)
                   if call.get("method") == PUT and call.get("path", "").endswith(path) and call.get("status") == OK)  # fmt: skip
