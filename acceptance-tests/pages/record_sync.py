"""The record-sync scenarios' side of the hub (issue #208, openspec/changes/sync-by-id): the orders the
hub holds before a sync, a sync sent through the API (`/api/v1/datasets/<name>/syncs`) and with
`fcon datasets refresh`, what the warehouse and the crm were sent since, and what the scenario's
database and audit log keep of the syncs.

The orders are the events project's (pages/events_project.py): pushed by the shop as trigger events,
fetched from the fake shop system, delivered to the routes "warehouse" and "crm". "The hub holds order
1001" is arranged as the shop would: the shop's system holds it, a trigger event names it, and both
routes come to hold it. What the shop's system has afterwards is changed in its file only, so the hub
learns of it from the sync alone. The orders may instead be polled (several-triggers, #207): then the hub
comes to hold an order from a poll, a run of their flow, and the routes are the project's.

The dashboard's form and answers page are pages/sync_pages.py. The API's and the command's words come
from the #208 contract; every path, field, code and line the steps rely on lives here.
"""

import json
import time
from urllib.parse import quote

import psycopg

from pages import delivery_project as dp
from pages import event_commands as ec
from pages.scheduling import ENVIRONMENT
from pages.server_commands import OPERATOR, TOKENS_OWN_USER, USERS_TOKEN, VIEWER

# The API (contract: `/api/v1`, a Bearer token, errors as {"error": {"code", "message", "fix"}}).
SYNCS_PATH = "/api/v1/datasets/%s/syncs"
SYNC_PATH = SYNCS_PATH + "/%s"
CREATED = 201
NOT_ALLOWED_STATUS, NOT_ALLOWED_CODE = 403, "not-allowed"
# A dataset not fed by events whose source fetches by key (design decision 1). The contract names no code for it:
# a request the service can't take is a 422, and its message names what the dataset needs.
NOT_OFFERED_STATUS = 422
NOT_OFFERED_WORDS = ("events", "fetch")
CHANGED = "changed"
SENT = "sent"

# The command (contract: `fcon datasets refresh <dataset> <id...>`, one line per id).
REFRESH = ("datasets", "refresh")
ENV_FLAG = "--env"
CHANGED_LINE = "%s: changed and sent to "

# The scenario's database (design, Data): one row per sync, written through the store's helpers, so audited.
SYNC_TABLE = "fcon.sync_request"
_SYNCS = "SELECT to_jsonb(sync)::text FROM fcon.sync_request AS sync"
_USER_ID = "SELECT id::text FROM fcon.user WHERE name = %(name)s"
INSERT, REFUSED = "insert", "refused"
BY_A_PERSON, BY_A_TOKEN = "user:%s", "token:"
SYNC_WORD = "sync"  # a refusal's reason names what was refused

# The tokens the scenarios' programs call with.
OPERATOR_TOKEN = "sync-operator"
VIEWER_TOKEN = "sync-viewer"

WITHIN_S = 60  # a seal, then a worker's delivery
POLL_S = 1.0


def local_route(name):
    """A route's name as the scenario says it: 'warehouse' for 'shop-orders.warehouse'."""
    return name.removeprefix(dp.PACKAGE + ".")


class RecordSync:
    """The hub's orders before a sync, syncs sent by a program or the command line, and what they left."""

    def __init__(self, world, project, engine, event_commands, server_commands, deliveries, audit_log):
        self.world = world
        self.project = project  # pages/events_project.py
        self.engine = engine  # pages/scenario_engine.py
        self.event_commands = event_commands
        self.server_commands = server_commands
        self.deliveries = deliveries  # pages/delivery_commands.py: a route's settings
        self.audit_log = audit_log
        self.held_for_approval = []  # routes whose rules will hold any order, set once the hub holds its orders
        self.sent_before = {}  # (route, order) -> the warehouse's writes when the sync was sent
        self.api_answer = None  # (status, body) of the last POST
        self.command_answer = None

    @property
    def dataset(self):
        return self.project.orders_dataset

    # -- before the sync ----------------------------------------------------------------------

    def rules_hold_any_order(self, route):
        """The route's rules hold any order for approval: set once the hub holds its orders, so they reach it first."""
        self.held_for_approval.append(route)

    def _rules_in_force(self):
        while self.held_for_approval:
            self.deliveries.needs_approval(self.held_for_approval.pop())

    def ready(self):
        """The server and the worker running, and the routes' rules in force."""
        self.engine.running()
        self._rules_in_force()

    def hub_holds(self, order_id, status):
        """The hub holds the order with that status, as does every route; the shop's system holds it the same. A
        polled order comes from a poll, a pushed one from an event naming it."""
        self.project.shop_holds(order_id, status=status)
        self.engine.running()
        if self.project.polled:
            problem = self.engine.run_succeeded(self.engine.queue_run(dp.ORDERS_FLOW))
            assert problem is None, problem
        else:
            self.event_commands.pushed_well([ec.trigger_event(order_id)])
        for route in self.project.routes:
            problem = self.project.holds_within(order_id, status, WITHIN_S, route=route)
            assert problem is None, problem
        self._rules_in_force()

    def shop_now_has(self, order_id, status):
        """The shop's system holds the order with another status, and sends no event of it."""
        self.project.shop_holds(order_id, status=status)

    def shop_no_longer_has(self, order_id):
        self.project.shop_forgets(order_id)

    def shop_fails_on(self, order_id):
        self.project.shop_fails_on(order_id)

    def note_sent(self, order_id):
        """What each route was sent of the order so far, kept when a sync is sent."""
        for route in self.project.routes:
            self.sent_before[(route, order_id)] = self.project.writes_of(order_id, route)

    # -- what the routes were sent since ------------------------------------------------------

    def _sent_since(self, route, order_id):
        return self.project.writes_of(order_id, route) - self.sent_before.get((route, order_id), 0)

    def nothing_more_sent_problem(self, route, order_id):
        """Why the route was sent the order since the sync, once its deliveries have settled, if it was."""
        problem = self.engine.deliveries_settled(self.project.full_name(route), WITHIN_S)
        if problem:
            return problem
        sent = self._sent_since(route, order_id)
        return None if sent == 0 else "%s was sent order %s %d more time(s)" % (route, order_id, sent)

    def nothing_sent_problem(self, route, order_id):
        """Why the route was ever sent the order, once its deliveries have settled, if it was."""
        problem = self.engine.deliveries_settled(self.project.full_name(route), WITHIN_S)
        if problem:
            return problem
        sent = self.project.writes_of(order_id, route)
        return None if sent == 0 else "%s was sent order %s %d time(s)" % (route, order_id, sent)

    def sent_again_only_to_problem(self, order_id, route, not_route):
        """Why `route` was not sent the order once more since the sync while `not_route` was sent nothing, if so."""
        deadline = time.monotonic() + WITHIN_S
        while self._sent_since(route, order_id) < 1 and time.monotonic() < deadline:
            time.sleep(POLL_S)
        sent, other = self._sent_since(route, order_id), self._sent_since(not_route, order_id)
        if sent == 1 and other == 0:
            return None
        return "since the sync %s was sent order %s %d time(s), and %s %d time(s)" % (
            route, order_id, sent, not_route, other)  # fmt: skip

    def deleted_problem(self, order_id, route):
        return self.project.deleted_within(order_id, WITHIN_S, route=route)

    # -- the API ------------------------------------------------------------------------------

    def _token(self, name, role):
        if name not in self.server_commands.tokens:
            self.server_commands.add_token(name, role, TOKENS_OWN_USER % name)
        return self.server_commands.tokens[name]

    def _headers(self, token):
        return {"Authorization": "Bearer %s" % token}

    def _api_sync(self, token, ids):
        self.ready()
        body = {"ids": [str(each) for each in ids], "force": False}
        answer = self.world.http().post(SYNCS_PATH % quote(self.dataset), data=body, headers=self._headers(token))
        try:
            parsed = answer.json()
        except ValueError:
            parsed = answer.text()
        self.api_answer = (answer.status, parsed)
        self.world.screen.note("POST %s: %d %r" % (SYNCS_PATH % self.dataset, answer.status, parsed))

    def sync_as_operator(self, order_id):
        """A program's sync of the order with an operator's token."""
        self.note_sent(order_id)
        self._api_sync(self._token(OPERATOR_TOKEN, OPERATOR), [order_id])

    def sync_as_viewer(self, order_id):
        """A program's sync of the order with a viewer's token."""
        self._api_sync(self._token(VIEWER_TOKEN, VIEWER), [order_id])

    def _api_answers(self):
        status, body = self.api_answer
        assert status == CREATED, "the sync was answered %d: %r" % (status, body)
        answer = self.world.http().get(SYNC_PATH % (quote(self.dataset), body["id"]),
                                       headers=self._headers(self.server_commands.tokens[OPERATOR_TOKEN]))  # fmt: skip
        return answer.json()

    def api_changed_problem(self, order_id, routes):
        """Why the API does not come to answer the order changed, and sent to every one of `routes`, if it does not."""
        deadline = time.monotonic() + WITHIN_S
        while True:
            sync = self._api_answers()
            found = next((each for each in sync["answers"] if each["id"] == str(order_id)), None)
            states = {local_route(each["route"]): each["state"] for each in (found or {}).get("routes", [])}
            if found and found["answer"] == CHANGED and all(states.get(route) == SENT for route in routes):
                return None
            if time.monotonic() > deadline:
                return "the API answers order %s as %r within %d s" % (order_id, found, WITHIN_S)
            time.sleep(POLL_S)

    def _refused_problem(self, status, code=None, words=()):
        got, body = self.api_answer
        error = body.get("error", {}) if isinstance(body, dict) else {}
        message = (error.get("message") or "").lower()
        if got == status and (code is None or error.get("code") == code) and all(word in message for word in words):
            return None
        return "expected %d %s naming %r; answered %d: %r" % (status, code or "", words, got, body)

    def not_allowed_problem(self):
        return self._refused_problem(NOT_ALLOWED_STATUS, NOT_ALLOWED_CODE)

    def not_offered_problem(self):
        """Why the sync was not refused for a dataset not fed by events that fetch by key, if it was not."""
        return self._refused_problem(NOT_OFFERED_STATUS, words=NOT_OFFERED_WORDS)

    # -- the command line ----------------------------------------------------------------------

    def command_sync(self, order_id):
        """`fcon datasets refresh <dataset> <order> --env <environment>`, with an operator's token."""
        self.note_sent(order_id)
        self.ready()
        if not self.server_commands.has_token():
            self.server_commands.own_token(USERS_TOKEN, OPERATOR)
        self.command_answer = self.server_commands.project.fcon(
            *REFRESH, self.dataset, str(order_id), ENV_FLAG, ENVIRONMENT, settings=dict(self.server_commands.settings)
        )

    def command_changed_problem(self, order_id, routes):
        """Why the command did not end well, printing the order changed and sent to exactly `routes`, if it did not."""
        answer = self.command_answer
        start = CHANGED_LINE % order_id
        line = next((each for each in answer.out.splitlines() if each.startswith(start)), None)
        sent = {local_route(each.strip()) for each in line[len(start) :].split(",")} if line else set()
        if answer.exit_code == 0 and sent == set(routes):
            return None
        return "expected a line %r naming %r: %r" % (start, routes, answer)

    # -- what the database and the audit log keep -------------------------------------------------

    def _rows(self, query, **params):
        with psycopg.connect(self.world.scenario_database, autocommit=True) as connection:
            return connection.execute(query, params).fetchall()

    def syncs(self):
        """Every sync the dataset has, each its row as JSON text."""
        return [row[0] for row in self._rows(_SYNCS)]

    def no_sync_problem(self):
        syncs = self.syncs()
        return None if not syncs else "the scenario's database holds %d sync(s): %r" % (len(syncs), syncs)

    def one_sync_problem(self, order_id):
        syncs = self.syncs()
        if len(syncs) == 1 and '"%s"' % order_id in syncs[0]:
            return None
        return "expected one sync of order %s; the scenario's database holds %r" % (order_id, syncs)

    def _sync_records(self):
        return [r for r in self.audit_log.records() if r.get("table_name") == SYNC_TABLE and r.get("action") == INSERT]

    def synced_by_problem(self, order_id, user):
        """Why the audit log does not keep the user's sync of the order, if it does not."""
        user_id = self._rows(_USER_ID, name=user)[0][0]
        kept = [r for r in self._sync_records()
                if r.get("created_by") == BY_A_PERSON % user_id and str(order_id) in json.dumps(r.get("after"))]  # fmt: skip
        return None if kept else "no audit record of %s's sync of order %s: %r" % (user, order_id, self._sync_records())

    def force_push_kept_problem(self, order_id, reason):
        """Why the audit log does not keep a force push of the order with the reason, if it does not."""
        kept = [r for r in self._sync_records()
                if str(order_id) in json.dumps(r.get("after"))
                and reason in (r.get("reason"), (r.get("after") or {}).get("reason"))]  # fmt: skip
        return None if kept else "no audit record of a force push of order %s with the reason %r: %r" % (
            order_id, reason, self._sync_records())  # fmt: skip

    def refusal_kept_problem(self):
        """Why the audit log does not keep a token's sync refused, if it does not."""
        records = self.audit_log.records()
        refused = [r for r in records
                   if r.get("action") == REFUSED and (r.get("created_by") or "").startswith(BY_A_TOKEN)
                   and SYNC_WORD in (r.get("reason") or "").lower()]  # fmt: skip
        return None if refused else "no refused sync by a token among %r" % [
            (r.get("table_name"), r.get("action"), r.get("reason")) for r in records]  # fmt: skip
