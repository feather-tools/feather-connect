"""A hub that can be killed at a named moment, and what must hold once it runs again (fault-tests).

The hub is the scenario's own: a server (pages/server_commands.py), workers and a database, with the
package of pages/crash_project.py. The shop and the warehouse are outside it, in this program
(scripts/outside_systems.py), so nothing that is killed holds the truth: they say what was asked, and, apart from
that, what took effect. A kill comes while one of them, or the package's transform, or the database, holds
the work, never after a sleep.

Killed means killed: the operating system ends the process, and a worker's packages' processes with it, as
the end of its container does. Where a scenario needs the database itself to fail, it is a Postgres of the
scenario's own in Docker (support/docker.py); where it needs a slow connection, or an answer that never arrives,
a small relay stands in between (scripts/relay.py).

Every address, state, table and limit the steps rely on lives here.
"""

import http.client
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit

import psycopg
from outside_systems import OutsideSystems, backwards, doubled  # scripts/, on the path since support/stack.py
from psycopg import conninfo
from relay import Relay

from pages import approval_rules as rules
from pages import crash_project as cp
from pages.approvals import Approvals
from pages.delivery_commands import DeliveryCommands
from pages.scheduling import ENVIRONMENT
from pages.workers import WORKER_ID
from pages.shop_webhook import CONTENT_TYPE, HOOKS_PATH, REPEATED, SIGNATURE_HEADER, TAKEN, TAKEN_STATUS, signature
from support import docker, stack
from support.scenario_database import ScenarioDatabase


SECRET = "whsec-0f-the-crash-shop-0003"
CALL_TIMEOUT_S = 60
HELD_WITHIN_S = 120  # until the hub gets to the moment of the kill: a poll starts at a full minute
QUIET_WITHIN_S = 90  # until no work is left, once everything arrived
POLL_S = 0.5
EVERY_MINUTE = "* * * * *"

# What the words of the outline say a worker is doing: the kind of request the shop or the warehouse holds, or None
# for the transform, and whether the order comes by a scheduled poll.
FETCHING = "asking the shop for order 1001, which an event named"
POLLING = "reading the shop's orders in their normal scheduled poll"
TRANSFORMING = "changing order 1001 into the warehouse's own form"
WRITING = "waiting for the warehouse to answer for order 1001"
DOING = {FETCHING: "fetch", POLLING: "changes", TRANSFORMING: None, WRITING: "write"}

OLD_PRICE, NEW_PRICE = 100, 200  # the new one doubled

# The long comparison (design decision 4a): the hub takes the list in blocks of 5,000, and sends as many at once.
LISTED, CHANGED, REMOVED, BLOCK = 20_000, 12_000, 1_000, 5_000
MASS_DELETE_NUMBER, NO_LIMIT = "mass-delete-number", "none"

_WAITS_FOR_THE_INBOX = """
    SELECT count(*) FROM pg_stat_activity
    WHERE datname = current_database() AND wait_event_type = 'Lock' AND query LIKE '%inbox_event%'
"""
_EVENTS_KEPT = "SELECT count(*) FROM fcon.inbox_event WHERE event_id = %(event_id)s"

# Work not done: a task still to run or failed, an event not sealed, a delivery not settled. By what it is and its state.
_WORK_LEFT = """
    SELECT 'task ' || kind AS what, state, count(*) FROM fcon.task
    WHERE state NOT IN ('done', 'cancelled') GROUP BY kind, state
    UNION ALL SELECT 'event', state, count(*) FROM fcon.inbox_event WHERE state <> 'done' GROUP BY state
    UNION ALL SELECT 'delivery', state, count(*) FROM fcon.delivery
    WHERE state IN ('waiting', 'applying', 'reversing', 'failed', 'held') GROUP BY state
"""
_HOLDS_WAITING = "SELECT count(*) FROM fcon.hold WHERE state = 'waiting'"
_ERRORS = """
    SELECT task.kind, task.state, task.claim_count, attempt.outcome, attempt.error_message
    FROM fcon.task AS task LEFT JOIN fcon.task_attempt AS attempt
        ON attempt.tenant_id = task.tenant_id AND attempt.task_id = task.id
    ORDER BY task.created_at DESC, attempt.attempt LIMIT 30
"""


class RelayedDatabase(ScenarioDatabase):
    """A database of the scenario's own that the hub reaches through a relay."""

    def __init__(self):
        super().__init__()
        self.direct_url = self.url
        given = conninfo.conninfo_to_dict(self.url)
        self.relay = Relay((given["host"], int(given["port"])))
        self._running = self.relay.running()
        self._running.__enter__()
        self.url = str(conninfo.make_conninfo(self.url, port=self.relay.port))

    def drop(self):
        self._running.__exit__(None, None, None)
        self.url = self.direct_url
        super().drop()


class KillableDatabase:
    """A Postgres of the scenario's own in Docker, on a port it keeps when it is started again."""

    USER, PASSWORD, NAME = "feather", "feather", "feather"
    READY_WITHIN_S = 60

    def __init__(self):
        port = stack.free_port()
        self._docker = docker.Scenario()
        settings = {"POSTGRES_USER": self.USER, "POSTGRES_PASSWORD": self.PASSWORD, "POSTGRES_DB": self.NAME}
        self._container = self._docker.start(
            "database", docker.POSTGRES_IMAGE, settings, options=("--publish", "127.0.0.1:%d:5432" % port)
        )
        self.url = "postgresql://%s:%s@127.0.0.1:%d/%s" % (self.USER, self.PASSWORD, port, self.NAME)
        try:
            self.wait_ready()
        except BaseException:
            self.drop()  # nothing else has it yet
            raise

    def wait_ready(self):
        """Waits until it takes connections."""
        if not docker.wait_until(self._answers, self.READY_WITHIN_S):
            raise AssertionError("the database did not start:\n%s" % self._container.log_tail())

    def _answers(self):
        try:
            psycopg.connect(self.url, connect_timeout=2).close()
        except psycopg.OperationalError:
            return False
        return True

    def upgrade(self):
        stack.upgrade_database(self.url)

    def kill(self):
        """Ends every process of it at once, with no chance to write anything down."""
        docker.docker("kill", self._container.name)

    def start_again(self):
        """Starts it on the files it left."""
        docker.docker("start", self._container.name)
        self.wait_ready()

    def drop(self):
        self._docker.close()


class Crashes:
    """The scenario's hub, the shop and the warehouse outside it, the kills, and what holds afterwards."""

    def __init__(self, world, catalog, data, workers, server_commands, connections):  # noqa: PLR0913 - the page objects it drives
        self.world = world
        self.catalog = catalog
        self.workers = workers
        self.server = server_commands
        self.connections = connections
        self.data = data
        self.outside = None  # the shop and the warehouse, made once the scenario declares its hub: most scenarios never do
        self.project = None  # pages/crash_project.py, once the scenario declared it
        self.approvals = None
        self.answer = None  # the hub's latest answer to the shop: (status, body), or None when none came
        self.route = cp.WAREHOUSE
        self._serving = None
        self._relay = None  # between the shop and the server, once a scenario needs one
        self._closing = []  # what to end at the scenario's end, the last first
        self._workers = {}  # name -> process, of the workers running
        self._started = 0
        self._seen = set()  # the ids of the workers that came up so far
        self._unanswered = None  # the event that got no answer: (its id, the order)
        self._item = None  # the item whose price waits for approval

    # -- the hub --------------------------------------------------------------------------------

    def declare(self, route=cp.WAREHOUSE, slices=16, database=None):
        """The package recorded and its flow on, the webhook's secret set, and the server started; no worker yet."""
        self.outside = OutsideSystems()
        self._serving = self.outside.running()
        self._serving.__enter__()
        if database is not None:
            database.upgrade()
            self.world.use_database(database)
        self.route = route
        self.project = cp.CrashProject()
        self.project.deliveries = DeliveryCommands(self.world, self.project, self.data, self.server)
        self.approvals = Approvals(self.project, self.server)
        self.project.write(self.outside.url, slices)
        problem = self.workers.record_folder(self.project.folder, cp.PACKAGE, cp.VERSION)
        assert problem is None, problem
        self.connections.has_set_secret(cp.WEBHOOK_CONNECTION, cp.SECRET_OF[route], SECRET)
        self._set(cp.FLOW_OF[route], "switch", "on")
        self.server.start(ENVIRONMENT)

    def _set(self, name, setting, value):
        """An operator's value of the entry's setting."""
        result = self.catalog.set(self.project.full_name(name), setting, value)
        assert result.ended_well(), "the %s of %s was not set to %s: %r" % (setting, name, value, result)

    def start_workers(self, count=1):
        """That many more workers, each hosting its own copy of the package, all of them seen live."""
        for _each in range(count):
            self._started += 1
            name = "worker-%d" % self._started
            self.workers.folders[(cp.PACKAGE, cp.VERSION)] = self.project.copy_for(name)
            self._workers[name] = self.workers.start_versions((cp.PACKAGE, cp.VERSION))
        deadline = time.monotonic() + stack.COMMAND_TIMEOUT_S
        while True:
            listing, result = self.workers.list_workers()
            live = {each[WORKER_ID] for each in self.workers.live(listing)} if listing is not None else set()
            if len(live - self._seen) >= count:  # one killed a moment ago still counts as live
                self._seen |= live
                return
            assert time.monotonic() < deadline, "%d worker(s) did not start: %r" % (count, result)

    # -- killing and starting again --------------------------------------------------------------

    def kill_worker(self, name):
        """The worker's process and its packages' killed at once."""
        stack.kill_tree(self._workers.pop(name))
        self.world.screen.note("%s killed, and its packages' processes with it" % name)

    def kill_server(self):
        """The server's process killed."""
        self.world.kill_own_product()

    def kill_everything(self):
        """The server and every worker killed at once."""
        with ThreadPoolExecutor() as killers:
            killing = [killers.submit(self.kill_worker, name) for name in list(self._workers)]
            self.kill_server()
            for each in killing:
                each.result()  # a worker not killed fails the scenario, before anything starts again
        self.outside.drop()  # what was on its way to a system outside never arrives

    def start_everything_again(self):
        """The server, at its address, and one worker started again."""
        self.start_server_again()
        self.start_workers()

    def start_server_again(self):
        """The server started again at its address."""
        self.world.start_own_product()

    # -- the shop's webhook --------------------------------------------------------------------------

    def _post(self, port, dataset, events):
        """Posts the events, signed, as the shop does: the hub's (status, body), or None when no answer came."""
        body = json.dumps(events if len(events) > 1 else events[0]).encode()
        headers = {"Content-Type": CONTENT_TYPE, SIGNATURE_HEADER: signature(body, SECRET)}
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=CALL_TIMEOUT_S)
        try:
            connection.request("POST", HOOKS_PATH % self.project.full_name(dataset), body=body, headers=headers)
            response = connection.getresponse()
            return response.status, json.loads(response.read())
        except (OSError, http.client.HTTPException):
            return None
        finally:
            connection.close()

    def _server_port(self):
        return urlsplit(self.world.base_url).port

    def send(self, *events, port=None):
        """The shop posts these events: (event id, order or price now in the shop); its answer is kept."""
        named = [{"id": event_id, "record": record} for event_id, record in events]
        self.answer = self._post(port or self._server_port(), cp.DATASET_OF[self.route], named)
        self.world.screen.note("the shop sent %d event(s): %r" % (len(named), self.answer))
        return self.answer

    def taken(self, count, repeated=0):
        """Why the hub's latest answer is not that it took `count` events and counted `repeated` repeats, if it is not."""
        expected = (TAKEN_STATUS, {TAKEN: count, REPEATED: repeated})
        return None if self.answer == expected else "expected %r; the hub answered %r" % (expected, self.answer)

    def order_event(self, event_id, order_id, status, **more):
        """The shop gives the order that status and sends the event, which the hub must answer that it took."""
        order = self.outside.change({"id": order_id, "status": status, **more})[0]
        self.send((event_id, order))
        assert (problem := self.taken(1)) is None, problem
        return order

    # -- an event with no answer --------------------------------------------------------------------------

    def _sending(self, event_id, order_id, status, port):
        """The shop's request, on its way: a thread that ends with its answer, or with none."""
        order = self.outside.change({"id": order_id, "status": status})[0]
        self._unanswered = (event_id, order)
        sending = threading.Thread(target=self.send, args=(self._unanswered,), kwargs={"port": port})
        sending.start()
        return sending

    def killed_before_kept(self, event_id, order_id, status):
        """The server killed while it was about to keep the event: a lock of the scenario's holds its write."""
        with psycopg.connect(self.world.scenario_database) as holding:
            holding.execute("LOCK TABLE fcon.inbox_event IN ACCESS EXCLUSIVE MODE")
            sending = self._sending(event_id, order_id, status, self._server_port())
            waits = docker.wait_until(lambda: self._rows(_WAITS_FOR_THE_INBOX)[0][0] > 0, CALL_TIMEOUT_S, POLL_S)
            assert waits, "the server never came to keep the event"
            self.kill_server()
            sending.join()
        assert self.answer is None, "the hub answered %r" % (self.answer,)
        assert self._kept(event_id) == 0, "the event was kept"

    def killed_before_its_answer(self, event_id, order_id, status):
        """The server killed once it kept the event, its answer still on the way: a relay keeps it back."""
        relay = Relay(("127.0.0.1", self._server_port()))
        running = relay.running()
        running.__enter__()
        self._closing.append(lambda: running.__exit__(None, None, None))
        relay.keep_back_answers()
        sending = self._sending(event_id, order_id, status, relay.port)
        relay.wait_kept_back(CALL_TIMEOUT_S)
        self.kill_server()
        relay.cut()
        sending.join()
        assert self.answer is None, "the hub answered %r" % (self.answer,)
        assert self._kept(event_id) == 1, "the event was not kept"

    def send_unanswered_again(self, event_id):
        """The shop sends the event that got no answer again, under the same id."""
        assert self._unanswered[0] == event_id
        self.send(self._unanswered)

    def _kept(self, event_id):
        return self._rows(_EVENTS_KEPT, event_id=event_id)[0][0]

    # -- a kill while a worker holds the order ---------------------------------------------------------------

    def order_held(self, doing, order_id=1001, status="paid"):
        """Order 1001 on its way to the warehouse, held where the words say: the name of the worker that has it."""
        kind = DOING[doing]
        if kind is None:
            self.project.hold_transform()
        else:
            self.outside.hold(kind, most=1)
        if doing == POLLING:
            self.outside.change({"id": order_id, "status": status})
            self._set(cp.POLLED_FLOW, "schedule", EVERY_MINUTE)
            self._set(cp.POLLED_FLOW, "switch", "on")
        else:
            self.order_event("evt-1", order_id, status)
        if kind is None:
            seen = docker.wait_until(lambda: self.project.last_doing(cp.TRANSFORM), HELD_WITHIN_S, POLL_S)
            assert seen, "the transform never came to order %d: %s" % (order_id, self._what_went_wrong())
        else:
            self._wait_held(kind)
        return self.project.last_doing(cp.TRANSFORM if kind is None else kind)

    def hold_fetches(self):
        """The shop answers for no order from now on, so none is read before the kill."""
        self.outside.hold("fetch")

    def _wait_held(self, kind):
        try:
            self.outside.wait_held(kind, timeout_s=HELD_WITHIN_S)
        except AssertionError as err:
            raise AssertionError("%s: %s" % (err, self._what_went_wrong())) from None

    def kill_worker_that_is(self, doing):
        """The worker killed while it does this; what it had asked for never arrives."""
        name = self.order_held(doing)
        self.kill_worker(name)
        if DOING[doing] is None:
            self.project.let_transform_go()
        else:
            self.outside.drop(DOING[doing])

    # -- a long comparison ---------------------------------------------------------------------------------------

    def warehouse_holds_the_list(self):
        """The warehouse holds every order, brought by a first comparison; the shop then changed and removed some, unsaid."""
        self.outside.change(*({"id": number, "status": "paid", "amount": 1} for number in range(1, LISTED + 1)))
        self.start_workers()
        self._compare()
        self._until(lambda: len(self.outside.records(cp.WAREHOUSE)) == LISTED, 300, "the first %d orders" % LISTED)
        assert (problem := self.no_work_left()) is None, problem
        self.kill_worker("worker-1")  # the scenario's own two start afresh
        first = LISTED - REMOVED - CHANGED + 1
        self.outside.change(*({"id": number, "status": "paid", "amount": 2} for number in range(first, first + CHANGED)))
        self.outside.remove(*range(LISTED - REMOVED + 1, LISTED + 1))

    def mass_delete_over(self, number):
        """The operator's limit of a mass delete on the warehouse: more records than that wait for approval."""
        self.approvals._set(cp.WAREHOUSE, MASS_DELETE_NUMBER, str(number))  # noqa: SLF001 - its setter of a route's setting
        self.approvals._set(cp.WAREHOUSE, rules.MASS_DELETE_SHARE, NO_LIMIT)  # noqa: SLF001

    def _compare(self):
        """The orders' comparison starts."""
        asked = {"package": cp.PACKAGE, "flow": cp.ORDERS_FLOW, "version": cp.VERSION}
        self.workers.engine_work("queue-run", asked)

    def comparison_read_half(self):
        """A comparison that has read half of the list, order 1001 as "paid" among it; its next page is held."""
        self.outside.hold("list", skip=LISTED // BLOCK // 2, most=1)
        self._compare()
        self._wait_held("list")

    def comparison_sent_first_block(self, count):
        """A comparison that has ended its list, the first `count` of its changes taken by the warehouse; the next are held."""
        before = len(self.outside.effects(cp.WAREHOUSE))
        self.outside.hold("write", skip=1, most=1)
        self._compare()
        self._wait_held("write")
        took = len(self.outside.effects(cp.WAREHOUSE)) - before
        assert took == count, "the warehouse took %d changes, not %d" % (took, count)

    def kill_worker_comparing(self, kind):
        """The worker of the comparison killed while its request of this kind is held, then order 1001 shipped."""
        self.kill_worker(self.project.last_doing(kind))
        self.outside.drop(kind)
        self.order_event("evt-shipped", 1001, "shipped", amount=1)

    def warehouse_as_the_shop(self, within_s):
        """Why the warehouse does not come to hold exactly what the shop has, if it does not."""
        same = lambda: self.outside.records(cp.WAREHOUSE) == self.outside.orders()  # noqa: E731 - asked again and again
        if docker.wait_until(same, within_s, POLL_S):
            return None
        held, wanted = self.outside.records(cp.WAREHOUSE), self.outside.orders()
        wrong = [key for key in {*held, *wanted} if held.get(key) != wanted.get(key)]
        return "after %d s %d orders differ, such as %r: %s" % (
            within_s, len(wrong), [(key, held.get(key), wanted.get(key)) for key in wrong[:3]], self._what_went_wrong())  # fmt: skip

    def holds_none_removed(self):
        """Why the warehouse holds an order the shop removed, if it does."""
        left = [key for key in self.outside.records(cp.WAREHOUSE) if key not in self.outside.orders()]
        return "the warehouse still holds %r" % left[:5] if left else None

    def never_backwards(self):
        """Why an older state of an order took effect after a newer one, if it did."""
        late = backwards(self.outside.effects())
        return "older after newer: %r" % late[:5] if late else None

    def none_twice(self):
        """Why a change took effect twice, if one did: the same number of the shop's, or an order's deletion."""
        twice = doubled(self.outside.effects())
        deleted = [each.key for each in self.outside.effects() if each.op == "delete"]
        again = sorted({key for key in deleted if deleted.count(key) > 1}) if len(deleted) > len(set(deleted)) else []
        return "took effect twice: %r, deleted twice: %r" % (twice[:5], again[:5]) if twice or again else None

    # -- approvals ------------------------------------------------------------------------------------------------

    def price_waits(self, item):
        """The item's old price at the tills, and its new one, twice as high, waiting for approval."""
        self._item = item
        self.start_workers()
        self._price_event("evt-old", item, OLD_PRICE)
        self._until(lambda: self._price_at_tills(item) == OLD_PRICE, 60, "the old price of item %d" % item)
        self._price_event("evt-new", item, NEW_PRICE)
        self._until(lambda: self._rows(_HOLDS_WAITING)[0][0] == 1, 60, "the new price's wait for approval")
        assert (problem := self.still_waits(item)) is None, problem

    def _price_event(self, event_id, item, price):
        self.send((event_id, self.outside.change({"id": item, "price": price})[0]))
        assert (problem := self.taken(1)) is None, problem

    def _price_at_tills(self, item):
        return self.outside.records(cp.TILLS).get(str(item), {}).get("price")

    def still_waits(self, item):
        """Why the item's new price does not wait for approval, the tills still at the old one, if it does not."""
        holds = self.approvals.waiting_holds(cp.TILLS)
        waiting = [(change.key, (change.record or {}).get("price")) for hold in holds for change in self.approvals.changes_of(hold)]
        if waiting == [(str(item), NEW_PRICE)] and self._price_at_tills(item) == OLD_PRICE:
            return None
        return "waiting: %r; the tills have %r" % (waiting, self._price_at_tills(item))

    def approve(self):
        """The approver approves the one hold waiting."""
        self.approvals.approve(cp.TILLS)

    def approved_and_not_sent(self):
        """The new price approved while the tills answer nothing: none of it has arrived."""
        self.outside.hold("write")
        self.approve()
        assert self._price_at_tills(self._item) == OLD_PRICE, "the new price was sent already"

    def tills_have_new_price(self, within_s):
        """Why the tills do not come to have the item's new price, sent once, if they do not."""
        item = self._item
        sent = lambda: [e.version for e in self.outside.effects(cp.TILLS, item)]  # noqa: E731 - asked again and again
        if not docker.wait_until(lambda: self._price_at_tills(item) == NEW_PRICE, within_s, POLL_S):
            return "after %d s the tills have %r: %s" % (within_s, self._price_at_tills(item), self._what_went_wrong())
        return None if len(sent()) == 2 else "the tills took the price's changes %r" % sent()

    def nothing_waits(self):
        """Why something still waits for approval on the tills, if it does."""
        return self.approvals.nothing_waits(cp.TILLS)

    # -- the database -----------------------------------------------------------------------------------------------

    def read_and_send_at_once(self, sent, read):
        """The order `sent` held at the warehouse while the order `read` is held at the shop: (order id, shop) each."""
        self.outside.hold("write", most=1)
        self.order_event("evt-1", sent[0], "paid", shop=sent[1])
        self._wait_held("write")
        self.outside.hold("fetch", most=1)
        self.order_event("evt-2", read[0], "paid", shop=read[1])
        self._wait_held("fetch")

    def kill_database(self, down_s):
        """The database killed, the shop and the warehouse answering while it is down, and started again after that long."""
        database = self.world.own_database_state()
        database.kill()
        self.outside.let_go("write")
        self.outside.let_go("fetch")
        time.sleep(down_s)
        database.start_again()

    def asked_at_most(self, count, kind, order_id):
        """Why the shop (fetch) or the warehouse (write) got the order in more requests than that, if it did."""
        found = [each for each in self.outside.requests(kind) if str(order_id) in each.keys]
        return None if len(found) <= count else "order %d in %d %s requests" % (order_id, len(found), kind)

    def slow_database(self, delay_s):
        """Every answer of the database arrives this much later."""
        self.world.own_database_state().relay.slow(delay_s)

    def send_orders(self, numbers):
        """The shop sends these new orders in one request, which the hub must answer that it took."""
        made = self.outside.change(*({"id": number, "status": "paid"} for number in numbers))
        self.send(*(("evt-%d" % each["id"], each) for each in made))
        assert (problem := self.taken(len(made))) is None, problem

    # -- what holds afterwards ----------------------------------------------------------------------------------------

    def one_posting_of_each(self, order_ids, within_s, status="paid"):
        """Why the warehouse does not come to hold each order at that status, posted once, if it does not."""

        def held(order_id):
            return self.outside.records(cp.WAREHOUSE).get(str(order_id), {}).get("status") == status

        if not docker.wait_until(lambda: all(map(held, order_ids)), within_s, POLL_S):
            missing = [each for each in order_ids if not held(each)]
            return "after %d s the warehouse lacks %r: %s" % (within_s, missing, self._what_went_wrong())
        posted = {each: len(self.outside.effects(cp.WAREHOUSE, each)) for each in order_ids}
        return None if set(posted.values()) == {1} else "postings of each order: %r" % posted

    def no_work_left(self):
        """Why a task, an event or a delivery is still open or failed, if one is, within QUIET_WITHIN_S."""
        if docker.wait_until(lambda: not self._rows(_WORK_LEFT), QUIET_WITHIN_S, POLL_S):
            return None
        return "work is left: %r: %s" % (self._rows(_WORK_LEFT), self._what_went_wrong())

    def _until(self, condition, within_s, what):
        """Waits, as setup, until the condition holds."""
        if not docker.wait_until(condition, within_s, POLL_S):
            raise AssertionError("%s did not come within %d s: %s" % (what, within_s, self._what_went_wrong()))

    def _rows(self, query, **params):
        address = getattr(self.world.own_database_state(), "direct_url", self.world.scenario_database)
        with psycopg.connect(address, autocommit=True) as connection:
            return connection.execute(query, params or None).fetchall()

    def _what_went_wrong(self):
        """The latest tasks with their attempts, and what the worker printed last."""
        tasks = "\n".join(repr(row) for row in self._rows(_ERRORS))
        return "\nthe latest tasks:\n%s\nthe worker printed:\n%s" % (tasks, self.workers.output()[-3000:])

    def close(self):
        """Ends what the scenario started outside the hub, once its workers have stopped."""
        while self._closing:
            self._closing.pop()()
        if self._serving is not None:
            self._serving.__exit__(None, None, None)
        if self.project is not None:
            self.project.close()
