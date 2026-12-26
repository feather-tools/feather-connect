"""The call-budgets scenarios' project (openspec/changes/call-budgets): a test package calling the
scenario's stub shop (support/shop_api.py) through the budget "shop-api", its server and workers
on the scenario's own database, and the reads and deliveries a scenario starts.

The package "shop-flows" 1.0 is written into a folder of the scenario's own, as pages/workers.py
lays a package out, once the scenario's words have said what its code does, and recorded with
`fcon catalog record` from its code's definitions. Its code holds the stub shop's address and
each dataset's plan, since the host that runs it starts with an empty environment:

- the datasets "orders" and "returns" read through the budget "shop-api" (`Dataset(budget=)`),
  each read a number of calls (RECORDS_CALLS when the words name none), a call at a time, one
  record a call; or, for "orders", pages of orders, one call a page and one for each order's
  details; optionally making one call counted as more than one (the shared web client's `cost=`). After each call the read yields a
  block whose cursor says where it stands, so a read that waited carries on after its last call;
- the dataset "stock-changes" (in memory, through no budget), sent by the flow "stock-sync" to the
  route "stock", which writes through "shop-api" (`Route(budget=)`), one call a change, with the
  change's idempotency key;
- each flow is normal priority unless the words make it high: then the operator sets the flow's
  `call-priority` setting to `high` with `fcon settings set` once the package is recorded.

The engine runs as an operator runs it: the environment's server (pages/server_commands.py; its
scheduler leader wakes work waiting for a budget whose window has passed) and one worker, or two
when the words say so, each taking one task at a time (pages/workers.py). A read is queued with
support/engine_work.py (`queue-read`), a delivery by queueing a run of "stock-sync" (`queue-run`);
the steps wait until the work has *settled*: ended, or waiting for a budget for longer than a
per-second or per-minute window could make it wait. Tasks, deliveries and their waits are read from
the scenario's database: a wait for a budget is the task's state `waiting`, its waiting reason
`budget`, the budget in `waits_for_budget` and the time it waits until in `not_before`.

Every name, setting, state and number the steps rely on lives here; the steps only ask questions.
"""

import json
import shutil
import tempfile
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import psycopg

from pages import workers as wk
from pages.scheduling import ENVIRONMENT
from support import stack
from support.shop_api import ShopApi

PACKAGE = "shop-flows"
MODULE = "shop_flows"
VERSION = "1.0"
BUDGET = "shop-api"
ORDERS, RETURNS = "orders", "returns"
ARRIVALS, ARRIVALS_FLOW = "arrivals", "arrivals-copy"  # told of changes by events, when the words say so
READ_DATASETS = (ORDERS, RETURNS)
FLOWS = {ORDERS: "orders-copy", RETURNS: "returns-copy"}
STOCK_FLOW, STOCK_ROUTE = "stock-sync", "stock"
RECORDS_CALLS = 3  # the calls a read makes when the words name none
STOCK_CHANGES = 6  # the stock changes "stock-sync" sends when the words name none
PRIORITY_SETTING, HIGH = "priority", "high"  # the words' name; catalog_commands maps it to call-priority
MIDNIGHT = "00:00"  # the time a day's window frees, in UTC, as the run's page shows it

# What work that could never finish fails saying (design decision 7): its one call, and the window.
COUNTS_AS = "one call counts as %d"
ALLOWS = "%s allows %d a %s"  # the budget, its limit and the window's length: "shop-api allows 100 a day"

# Where the package's calls go at the stub shop.
READ_PATH = "/%s/"  # of a dataset: /orders/<n>, /orders/pages/<p>, /orders/pages/<p>/orders/<n>
PAGE_PATH = "/%s/pages/%d"
DETAILS_PATH = "/%s/pages/%d/orders/%d"
STOCK_PATH = "/stock/"
SKU = "sku-%02d"

# A task's row (fcon.task, and what this change adds to it) and a delivery's.
DONE, FAILED, WAITING = "done", "failed", "waiting"
ENDED_STATES = (DONE, FAILED, "cancelled")
BUDGET_REASON = "budget"
DELIVERY_APPLIED = "applied"
DELIVERY_ENDED_STATES = (DELIVERY_APPLIED, "failed", "skipped", "superseded", "reversed", "lost", "held")
LONG_WAIT_S = 120  # longer than a second's or a minute's window makes work wait (the leader's tick included)
SETTLES_WITHIN_S = 240  # a worker's first start (uv may sync), the host's, the calls, and per-second waits
POLL_S = 1.0

_TASK = """
    SELECT state, waiting_reason, waits_for_budget, not_before, statement_timestamp(), tries_spent
    FROM fcon.task WHERE id = %(id)s
"""
_ATTEMPTS = "SELECT error_message FROM fcon.task_attempt WHERE task_id = %(id)s ORDER BY attempt, ended_at"
_ROUTE_TASKS = """
    SELECT task.state, task.waiting_reason, task.waits_for_budget, task.not_before, statement_timestamp(),
        task.tries_spent, delivery.state
    FROM fcon.task AS task
    JOIN fcon.delivery AS delivery ON delivery.tenant_id = task.tenant_id AND delivery.id = task.delivery_id
    JOIN fcon.catalog_entry AS route ON route.tenant_id = delivery.tenant_id AND route.id = delivery.route_id
    WHERE route.name = %(name)s
    ORDER BY task.created_at
"""
_BUDGET_LINES = """
    SELECT line.message FROM fcon.task_log_line AS line
    JOIN fcon.task AS task ON task.tenant_id = line.tenant_id AND task.id = line.task_id
    JOIN fcon.delivery AS delivery ON delivery.tenant_id = task.tenant_id AND delivery.id = task.delivery_id
    JOIN fcon.catalog_entry AS route ON route.tenant_id = delivery.tenant_id AND route.id = delivery.route_id
    WHERE route.name = %(name)s AND line.logger = 'fcon.budgets'
    ORDER BY line.logged_at
"""
# What a delivery cut to fit its budget's window says in its task's log (design decision 9).
SPLIT = "split to fit budget %s: %d calls per %s; %d blocks"

_PYPROJECT = """[project]
name = "%(package)s"
version = "%(version)s"
description = "A test package of the acceptance suite: calls a stub shop through a budget."
requires-python = ">=3.14"
dependencies = ["fcon-sdk"]
"""

_FCON_TOML = "contract = 1\n"

_INIT = '"""The test package %(package)s, written by the acceptance suite."""\n'

_MODULE = '''"""The datasets and the route of the test package %(package)s %(version)s, calling the suite's stub shop
through the budget "%(budget)s".

Each read does what its plan says, a call at a time through the shared web client, and yields a
block after each call whose cursor says where it stands. The route "stock" sends each stock
change as one call, with its idempotency key.
"""

import json
from datetime import timedelta

import fcon_sdk as fc
from fcon_sdk.testing import MemoryDestination, MemorySource

SHOP = %(shop)r
BUDGET = %(budget)r
PLANS = json.loads(%(plans)r)
STOCK_CHANGES = %(stock_changes)d


def _call(ctx, path, cost=1):
    """Calls the shop for `path`, counted as `cost` calls; a refusal fails the read."""
    answer = ctx.http.request("GET", SHOP + path, cost=cost)
    if answer.status != 200:
        raise fc.Fail("the shop answered %%d" %% answer.status)


class ShopReads(fc.Source):
    """A dataset's read from the shop, as its plan says."""

    def __init__(self, dataset):
        self.dataset = dataset

    def read(self, ctx, pos, partition=None):
        """The plan's calls, one record and a block after each, carrying on after the call `pos` names."""
        plan = PLANS[self.dataset]
        if plan.get("pages"):
            yield from self._pages(ctx, pos or {"page": 1, "step": -1}, plan)
            return
        made = (pos or {}).get("calls", 0)
        for number in range(made + 1, plan["calls"] + 1):
            _call(ctx, "/%%s/%%d" %% (self.dataset, number), plan.get("cost", 1))
            yield fc.Block([{"id": str(number)}], cursor={"calls": number})
        yield fc.Block(cursor={"calls": plan["calls"]}, last=True)

    def _pages(self, ctx, pos, plan):
        """Each page listed by one call, then each of its orders' details by one call, carrying on after `pos`."""
        page, step = pos["page"], pos["step"]
        while page <= plan["pages"]:
            if step < 0:
                _call(ctx, "/%%s/pages/%%d" %% (self.dataset, page))
                step = 0
                yield fc.Block(cursor={"page": page, "step": step})
            while step < plan["details"]:
                step += 1
                _call(ctx, "/%%s/pages/%%d/orders/%%d" %% (self.dataset, page, step))
                yield fc.Block([{"id": "%%d-%%d" %% (page, step), "page": page}], cursor={"page": page, "step": step})
            page, step = page + 1, -1
        yield fc.Block(cursor={"page": page, "step": step}, last=True)


class ShopStock(fc.Destination):
    """The shop's stock: each change posted as one call, with its idempotency key."""

    repeat_safe = "idempotency_key"
    key_memory = timedelta(days=1)

    def write_each(self, ctx, change):
        """Posts the change to /stock/<sku>; a refusal fails the block."""
        body = json.dumps(dict(change.record or {}), default=str).encode("utf-8")
        headers = {"Idempotency-Key": change.idem_key, "Content-Type": "application/json"}
        answer = ctx.http.request("POST", SHOP + "/stock/" + change.key, headers=headers, body=body)
        if answer.status != 200:
            raise fc.Fail("the shop answered %%d" %% answer.status)
        return fc.Outcome("applied")


orders = fc.Dataset("orders", source=ShopReads("orders"), key="id", change=fc.Full(), budget=BUDGET)
orders_flow = fc.Flow("orders-copy", orders, to=[MemoryDestination("orders-destination")])
returns = fc.Dataset("returns", source=ShopReads("returns"), key="id", change=fc.Full(), budget=BUDGET)
returns_flow = fc.Flow("returns-copy", returns, to=[MemoryDestination("returns-destination")])

stock_changes = fc.Dataset(
    "stock-changes",
    source=MemorySource([{"sku": "sku-%%02d" %% n, "level": n} for n in range(1, STOCK_CHANGES + 1)], key="sku"),
    key="sku",
    change=fc.Full(),
)
stock_flow = fc.Flow("stock-sync", stock_changes, to=[fc.Route(ShopStock("stock"), name="stock", budget=BUDGET)])
'''

# On demand: a dataset told of changes by events that only name an order, each fetched by one call through the budget.
_ARRIVALS = '''

class ShopArrivals(fc.Source):
    """The shop's arrivals: each order asked for by its number."""

    def fetch(self, ctx, keys):
        """Each order, by one call."""
        for key in keys:
            _call(ctx, "/arrivals/" + key)
        yield fc.Block([{"id": key} for key in keys], last=True)


arrivals = fc.Dataset("arrivals", source=ShopArrivals(), key="id", change=fc.Events(), budget=BUDGET)
arrivals_flow = fc.Flow("arrivals-copy", arrivals, to=[MemoryDestination("arrivals-destination")])
'''


def full_name(local):
    """An entry's name in the catalog: "orders-copy" -> "shop-flows.orders-copy"."""
    return "%s.%s" % (PACKAGE, local)


def _next_midnight(now):
    """The start of the next day in UTC after `now`: when a day's window frees."""
    day = now.astimezone(UTC).date() + timedelta(days=1)
    return datetime(day.year, day.month, day.day, tzinfo=UTC)


class Wait:
    """A task as its row holds it now: its state, its wait, and the database's time."""

    def __init__(self, row):
        self.state, self.reason, self.budget, self.until, self.now, self.tries_spent = row[:6]

    def for_budget(self):
        """Whether the task waits for a budget."""
        return self.state == WAITING and self.reason == BUDGET_REASON

    def settled(self):
        """Whether the task ended, or waits for a budget longer than a short window could make it."""
        long_wait = self.for_budget() and (self.until - self.now).total_seconds() > LONG_WAIT_S
        return self.state in ENDED_STATES or long_wait

    def until_midnight(self, budget):
        """Whether the task waits for `budget` until the next 00:00 UTC."""
        return self.for_budget() and self.budget == budget and self.until == _next_midnight(self.now)

    def __repr__(self):
        wait = " for %s %s until %s" % (self.reason, self.budget, self.until) if self.state == WAITING else ""
        return "%s%s (database time %s, tries spent %s)" % (self.state, wait, self.now, self.tries_spent)


class BudgetProject:
    """The scenario's package, server and workers, the stub shop, and the reads and deliveries it starts."""

    def __init__(self, world, workers, catalog, server_commands):
        self.world = world
        self.workers = workers  # pages/workers.py: records the package, starts workers, queues work
        self.catalog = catalog  # pages/catalog_commands.py: the operator's `fcon settings set`
        self.server_commands = server_commands  # pages/server_commands.py: the environment's server
        self.shop = ShopApi()
        self.plans = {dataset: {"calls": RECORDS_CALLS} for dataset in READ_DATASETS}
        self.stock_changes = STOCK_CHANGES
        self.has_arrivals = False  # whether the package also reads arrivals, named by events
        self.high_priority = set()  # the flows made high priority, by local name
        self.worker_count = 1
        self.recorded = False
        self.running = False
        self.reads = []  # (dataset, task id, run id) of every read started, in order
        self.stock_run = None
        self._folder = None

    # -- what the package's code does, said before it is written ----------------------------

    def _not_written_yet(self, what):
        if self.recorded:
            raise AssertionError("%s must be said before the package %s is written and recorded" % (what, PACKAGE))

    def plan(self, dataset, **plan):
        """The dataset's read does what `plan` says: calls, or pages and details; a cost per call."""
        self._not_written_yet("what a read of %s does" % dataset)
        if dataset not in READ_DATASETS:
            raise AssertionError("the package reads %s, not %s" % (" and ".join(READ_DATASETS), dataset))
        self.plans[dataset] = {**self.plans[dataset], **plan}

    def send_stock_changes(self, count):
        """The flow "stock-sync" sends `count` stock changes to the route "stock"."""
        self._not_written_yet("the stock changes")
        self.stock_changes = count

    def make_high_priority(self, dataset):
        """The flow reading the dataset is made high priority by the operator, once the package is recorded."""
        self._not_written_yet("the priority of %s" % FLOWS[dataset])
        self.high_priority.add(FLOWS[dataset])

    def two_workers(self):
        """Two workers run the package, each taking one task at a time."""
        self._not_written_yet("the workers")
        self.worker_count = 2

    # -- the package, the server and the workers ----------------------------------------------

    def _scenario_folder(self):
        if self._folder is None:
            self._folder = Path(tempfile.mkdtemp(prefix="fcon-budgets-"))
        return self._folder

    def _write(self):
        """The package's folder, its code holding the stub shop's address and each dataset's plan."""
        folder = self._scenario_folder() / ("%s-%s" % (PACKAGE, VERSION))
        names = {"package": PACKAGE, "version": VERSION, "budget": BUDGET, "shop": self.shop.address(),
                 "plans": json.dumps(self.plans), "stock_changes": self.stock_changes}  # fmt: skip
        code = folder / "src" / MODULE
        code.mkdir(parents=True, exist_ok=True)
        (folder / "pyproject.toml").write_text(_PYPROJECT % names, encoding="utf-8")
        (folder / "fcon.toml").write_text(_FCON_TOML, encoding="utf-8")
        (code / "__init__.py").write_text(_INIT % names, encoding="utf-8")
        (code / "budgets.py").write_text(_MODULE % names + (_ARRIVALS if self.has_arrivals else ""), encoding="utf-8")
        self.world.screen.note("the package %s %s written: %r" % (PACKAGE, VERSION, self.plans))
        return folder

    def record(self):
        """The package written and recorded in the catalog, the operator's priorities set; once."""
        if self.recorded:
            return
        problem = self.workers.record_folder(self._write(), PACKAGE, VERSION)
        assert problem is None, problem
        self.recorded = True
        for flow in sorted(self.high_priority):
            result = self.catalog.set(full_name(flow), PRIORITY_SETTING, HIGH)
            assert result.ended_well(), "the priority of %s was not set: %r" % (flow, result)

    def run(self):
        """The package recorded, the environment's server started and the workers running; once."""
        self.record()
        if self.running:
            return
        self.server_commands.start(ENVIRONMENT)
        if self.worker_count > 1:
            self.workers.one_task_at_a_time()
        for _ in range(self.worker_count):
            self.workers.start_versions((PACKAGE, VERSION))
        self.running = True

    # -- reads and deliveries ------------------------------------------------------------------

    def _rows(self, query, **params):
        with psycopg.connect(self.world.scenario_database, autocommit=True) as connection:
            return connection.execute(query, params).fetchall()

    def task(self, task_id):
        """The task as its row holds it now."""
        return Wait(self._rows(_TASK, id=task_id)[0])

    def queue_read(self, dataset):
        """A read of the dataset queued on the package: its task's id."""
        asked = {"package": PACKAGE, "dataset": dataset, "flow": FLOWS[dataset], "version": VERSION}
        queued = self.workers.engine_work("queue-read", asked)
        self.reads.append((dataset, queued["task_id"], queued["run_id"]))
        self.world.screen.note("a read of %s queued (task %s)" % (dataset, queued["task_id"]))
        return queued["task_id"]

    def _until(self, settled, what):
        """Polls until `settled()` gives a true first value; fails, saying the last, when it never does in time."""
        deadline = time.monotonic() + SETTLES_WITHIN_S
        while True:
            done, shown = settled()
            if done:
                return
            if time.monotonic() > deadline:
                raise AssertionError("%s did not settle within %d s: %s; the shop got %r; the worker printed:\n%s" % (
                    what, SETTLES_WITHIN_S, shown, self.shop.calls(), self.workers.output()))  # fmt: skip
            time.sleep(POLL_S)

    def settle_reads(self, *task_ids):
        """Waits until every one of the reads has ended, or waits for a budget for long."""

        def settled():
            tasks = [self.task(task_id) for task_id in task_ids]
            return all(task.settled() for task in tasks), repr(tasks)

        self._until(settled, "the reads")

    def start_reads(self, *datasets):
        """Reads of the datasets started at once and waited for until they settle: their task ids."""
        task_ids = [self.queue_read(dataset) for dataset in datasets]
        self.settle_reads(*task_ids)
        return task_ids

    def last_read(self, dataset=None):
        """The task id of the latest read started (of that dataset, when named)."""
        return next(task for each, task, _run in reversed(self.reads) if dataset in (None, each))

    def run_of(self, task_id):
        """The run a read started belongs to."""
        return next(run for _each, task, run in self.reads if task == task_id)

    def use_up(self, calls):
        """`calls` calls of the budget used today: a read of "returns" making them, ended done."""
        task_id = self.start_reads(RETURNS)[0]
        problem = self.ended_done(task_id)
        assert problem is None, "the read using up %d calls: %s" % (calls, problem)

    def deliver_tasks(self):
        """The route "stock"'s deliver tasks, oldest first, each (its wait, its delivery's state)."""
        return [(Wait(row), row[6]) for row in self._rows(_ROUTE_TASKS, name=full_name(STOCK_ROUTE))]

    def _delivery_settled(self):
        tasks = self.deliver_tasks()
        if not tasks:
            return False, "no deliver task yet"
        task, delivery = tasks[-1]
        return delivery in DELIVERY_ENDED_STATES or task.settled(), repr(tasks)

    def run_delivery(self):
        """A run of "stock-sync" queued; waits until it ended and its delivery to "stock" settled."""
        self.stock_run = self.workers.engine_work(
            "queue-run", {"package": PACKAGE, "flow": STOCK_FLOW, "version": VERSION})["run_id"]  # fmt: skip
        self.world.screen.note("a run of %s queued (run %s)" % (STOCK_FLOW, self.stock_run))
        self._until(lambda: (self.workers.run_state(self.stock_run) in wk.RUN_ENDED_STATES,
                             self.workers.run_state(self.stock_run)), "the run of %s" % STOCK_FLOW)  # fmt: skip
        self._until(self._delivery_settled, "the delivery to %s" % STOCK_ROUTE)

    # -- arrivals, named by events ---------------------------------------------------------------

    def read_arrivals(self):
        """The package also reads the dataset "arrivals", told of changes by events that only name the order."""
        self._not_written_yet("the arrivals")
        self.has_arrivals = True

    def tell_of_arrival(self, order_id):
        """The event naming the order pushed with `fcon data push`, its flow switched on."""
        result = self.catalog.set(full_name(ARRIVALS_FLOW), "switch", "on")
        assert result.ended_well(), "the flow %s was not switched on: %r" % (ARRIVALS_FLOW, result)
        file = self._scenario_folder() / "event.jsonl"
        file.write_text(json.dumps({"id": "evt-%d" % order_id, "key": str(order_id)}) + "\n", encoding="utf-8")
        arguments = ["data", "push", full_name(ARRIVALS), str(file)]
        settings = {"FCON_DATABASE_URL": self.world.scenario_database, "PYTHONIOENCODING": "utf-8"}
        code, out, err, timed_out = stack.finish_fcon(stack.start_fcon(arguments, settings))
        self.world.screen.command("fcon " + " ".join(arguments), out + err, code)
        assert code == 0 and not timed_out, "the event was not taken: %s%s" % (out, err)

    def holds_arrival(self, order_id):
        """Waits until the dataset "arrivals" holds the order; fails when it never does in time."""
        asked = {"package": PACKAGE, "dataset": ARRIVALS, "state": "sealed"}

        def held():
            records = self.workers.engine_work("stored", asked)["records"]
            return str(order_id) in [record["id"] for record in records], repr(records)

        self._until(held, "the arrivals")

    # -- what the work came to ------------------------------------------------------------------

    def ended_done(self, task_id):
        """Why the read did not end done, if it did not: waited for while it runs or waits for a short window."""
        self._until(lambda: (self.task(task_id).settled(), repr(self.task(task_id))), "the read")
        task = self.task(task_id)
        if task.state == DONE:
            return None
        return "the read is %r, not done; its attempts: %r; the worker printed:\n%s" % (
            task, self._rows(_ATTEMPTS, id=task_id), self.workers.output())  # fmt: skip

    def waits_until_midnight(self, task_id, budget):
        """Why the read is not waiting for `budget` until the next 00:00 UTC, if it is not."""
        task = self.task(task_id)
        return None if task.until_midnight(budget) else "the read is %r, not waiting for %s until 00:00 UTC" % (
            task, budget)  # fmt: skip

    def spent_no_tries(self, task_id):
        """Why the read has spent a try, if it has."""
        task = self.task(task_id)
        return None if task.tries_spent == 0 else "the read has spent %d tries: %r" % (task.tries_spent, task)

    def failed_at_first_try(self, task_id, *texts):
        """Why the read did not fail at its first try, saying each of `texts`, if it did not."""
        task = self.task(task_id)
        messages = [message or "" for (message,) in self._rows(_ATTEMPTS, id=task_id)]
        if task.state == FAILED and len(messages) == 1 and all(text in messages[0] for text in texts):
            return None
        return "the read is %r, its attempts saying %r, not failed at its first try saying %r" % (task, messages, texts)

    def failed_for_one_call(self, task_id, cost, budget, limit, length):
        """Why the read did not fail at its first try, saying one call counts as `cost` and what the budget allows."""
        return self.failed_at_first_try(task_id, COUNTS_AS % cost, ALLOWS % (budget, limit, length))

    def short_reads_wait_until_midnight(self, budget):
        """Why, of the reads started, not every one that is not done is waiting for `budget` until 00:00 UTC, with one waiting at least.

        Which reads finish depends on how the two workers' calls interleave: both may end short.
        """
        tasks = [self.task(task_id) for _dataset, task_id, _run in self.reads]
        short = [task for task in tasks if task.state != DONE]
        if short and all(task.until_midnight(budget) for task in short):
            return None
        return "the reads are %r, not every read short of its calls waiting for %s until 00:00 UTC" % (tasks, budget)

    def delivery_waits_until_midnight(self, budget):
        """Why the delivery to "stock" is not waiting, its task waiting for `budget` until 00:00 UTC, if it is not."""
        tasks = self.deliver_tasks()
        if tasks and tasks[-1][1] == WAITING and tasks[-1][0].until_midnight(budget):
            return None
        return "the delivery to %s and its tasks are %r, not waiting for %s until 00:00 UTC" % (
            STOCK_ROUTE, tasks, budget)  # fmt: skip

    def delivery_applied(self):
        """Why the delivery to "stock" did not end applied, its task done, if it did not."""
        tasks = self.deliver_tasks()
        if tasks and tasks[-1][1] == DELIVERY_APPLIED and tasks[-1][0].state == DONE:
            return None
        return "the delivery to %s and its tasks are %r, not applied" % (STOCK_ROUTE, tasks)

    def delivery_said_split(self, budget, calls, length, blocks):
        """Why the delivery to "stock"'s log does not say it was cut to fit `budget`'s window, in `blocks` blocks, if not."""
        said = [message for (message,) in self._rows(_BUDGET_LINES, name=full_name(STOCK_ROUTE))]
        expected = SPLIT % (budget, calls, length, blocks)
        return None if expected in said else "the delivery to %s's log says %r, not %r" % (STOCK_ROUTE, said, expected)

    # -- what the shop got ----------------------------------------------------------------------

    def calls_of(self, dataset):
        """The calls a read of the dataset made at the shop."""
        return self.shop.calls(READ_PATH % dataset)

    def stock_calls(self):
        """The calls the route "stock" made at the shop."""
        return self.shop.calls(STOCK_PATH)

    def pages_read_once(self, dataset):
        """Why the dataset's pages and each order's details were not each called exactly once, if they were not."""
        plan = self.plans[dataset]
        wanted = set()
        for page in range(1, plan["pages"] + 1):
            wanted.add(PAGE_PATH % (dataset, page))
            wanted.update(DETAILS_PATH % (dataset, page, order) for order in range(1, plan["details"] + 1))
        called = [call.path for call in self.calls_of(dataset)]
        if sorted(called) == sorted(wanted):
            return None
        return "the shop got %r for %s, not each of %r once" % (called, dataset, sorted(wanted))

    def stock_changes_applied_once(self):
        """Why the shop did not apply each of the stock changes exactly once, if it did not."""
        applied = self.shop.stock_applied()
        wanted = {SKU % number: 1 for number in range(1, self.stock_changes + 1)}
        return None if dict(applied) == wanted else "the shop applied %r, not each of %r once; its calls: %r" % (
            dict(applied), sorted(wanted), self.stock_calls())  # fmt: skip

    def close(self):
        """The stub shop stopped and the package's folder removed; the workers stop with pages/workers.py."""
        self.shop.close()
        if self._folder is not None:
            shutil.rmtree(self._folder, ignore_errors=True)

