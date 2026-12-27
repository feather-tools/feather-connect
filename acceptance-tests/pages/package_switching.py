"""Switching a package between installed versions: the package-switch scenarios (task 1.1).

The developer's versions are built and published as the package-install scenarios do
(pages/package_installing.py, pages/package_publishing.py): a project per package ("shop-flows"
with the flow "orders-sync", "stock-flows" with the flow "stock-feed"), each version built with
`fcon build` after the scenario's change to the project (a flow added with `fcon new flow`, a
flow's module and test removed, a destination whose connection needs a secret), published with
`fcon publish` and installed with `fcon install` while a worker of the environment runs.

An operator switches with `fcon switch <package> <version> --env <name>` (`--restart`,
`--reason`), and sees the packages with `fcon packages --env <name> --json`: a version is
switched on once that lists it so, waited for while a worker starts it. A flow is switched on
or off with `fcon settings set <flow> on on|off` on the server's machine (pages/catalog_commands.py),
and so is a connection's secret left without a value (none is set). The flow library cannot yet
declare a flow waiting for another package's data (its `Ready` names its own package's datasets),
so a version of "shop-flows" whose flow waits for "stock-flows"' data is recorded by hand with
`fcon catalog record`, as in development. A switch that failed ten times is the environment's
state row written so, as the workers' failed starts leave it, and one that failed to start a few
times, still in progress, the same way; a run or a task of a version is
added through support/engine_work.py. Runs, tasks, the catalog and the audit log are read from
the environment's database. Every command, flag and phrase the steps rely on lives here.
"""

import json
import re
import time

import psycopg
from pages import package_installing as pi
from pages import package_publishing as pp
from pages import project_commands as pc

SWITCH, PACKAGES, RETRY, NEW, FLOW = "switch", "packages", "retry", "new", "flow"
RESTART_FLAG, JSON_FLAG, ON_SWITCHED_ON_FLAG = "--restart", "--json", "--on-switched-on-version"
SWITCHED_WITHIN_S = 90  # a worker sees a switch within 10 s, then builds, loads and starts the version
STOCK_FLOW = "stock-feed"  # "stock-flows"' own flow, whose dataset is "stock-feed-records"
DATASET_OF = "%s-records"  # a new flow's dataset, as `fcon new flow` names it
A_FAILED_START = "the host did not start"  # what a failed start said, when the words name no error
NO_SWITCH, SWITCHING = "none", "switching"  # a package's state in `fcon packages --json`
STATE_HEADINGS = ("PACKAGE", "SWITCHED ON", "CHECKSUM", "STATE")  # of `fcon packages`: the state is the last column
DESTINATION_OF = "%s-destination"  # a new flow's destination, and so its route, as `fcon new flow` names it
APPLIED, SKIPPED = "applied", "skipped"  # a delivery's states
ROUTE_LEFT = "its route is no longer in the code"
LATER_S = 3600  # a queued run's plan task waits this long, so no worker takes it before the switch

# What the commands say.
NOT_INSTALLED = "%s %s is not installed"
INSTALL_IT_FIRST = "Install it first"
NEVER_SERVED = "%s %s is older than"
HAS_NEVER_SERVED = "has never served here"
NO_LONGER_INSTALLED = "%s %s is no longer installed"
WAITS_FOR = "waits for the data of %s"
WHICH_IS_OFF = "which is off"
SECRET_WITHOUT_VALUE = "the connection %s has no value for its secret %s"
NEEDS_A_REASON = "%s needs a reason for every change"
QUEUED_ON_SWITCHED_ON = "queued to run again, on the switched-on version"
# A switch that takes `fetch` away from a pushed dataset (newest-version-wins, design decision 6): "keep `fetch` in the
# source, or put that data in a new dataset"; going back, "switch the flow off and publish a fix that keeps `fetch`".
KEEP_FETCH = "fetch"
NEW_DATASET = "new dataset"
SWITCH_THE_FLOW_OFF = "switch the flow off"
PUBLISH_A_FIX = "publish a fix"

# The flow's module as the newest-version-wins scenarios write it: the orders the shop pushes as events, its source
# able to fetch one by its key or not. The dataset, the flow and the destination keep the names `fcon new` gave them.
_PUSHED_ORDERS = '''"""The flow orders-sync: the orders the shop pushes as events%(can)s."""

import fcon_sdk as fc
from fcon_sdk.testing import MemoryDestination

SAMPLE = [{"id": 1, "name": "first"}]


class Shop(fc.Source):
    """The shop, pushing its orders as events: nothing is read from it."""


class FetchingShop(Shop):
    """The shop, which can also fetch an order by its key."""

    def fetch(self, ctx, keys):
        """Each order asked for, as the shop has it now."""
        yield fc.Block([{"id": key, "name": "fetched"} for key in keys], last=True)


records = fc.Dataset("orders-sync-records", source=%(source)s(), key="id", change=fc.Events())
flow = fc.Flow("orders-sync", records, to=[MemoryDestination("orders-sync-destination")])
'''

# A destination whose connection has a secret, needed or not, named by the scenario.
_SECRET_DESTINATION = '''

class ShopApiSettings(fc.Settings):
    """The destination's settings: a secret, by its name."""

    key: %(kind)s = fc.Secret(%(secret)r)


class ShopApi(MemoryDestination):
    """A destination of the connection %(connection)s, which has a secret."""

    connection = %(connection)r
    settings = ShopApiSettings
'''
_DESTINATION = 'MemoryDestination("orders-sync-destination")'

_STATE = """
    SELECT state.id, state.row_version FROM fcon.package_state AS state
    JOIN fcon.package AS package ON package.id = state.package_id
    WHERE package.name = %(package)s
"""
_FAILED = """
    UPDATE fcon.package_state SET state = 'failed', failed_starts = 10, last_error = %(error)s,
        row_version = row_version + 1
    WHERE id = %(id)s
"""
_FAILING = """
    UPDATE fcon.package_state SET failed_starts = %(times)s, last_error = %(error)s, row_version = row_version + 1
    WHERE id = %(id)s
"""
_VERSION_ID = """
    SELECT version.id FROM fcon.published_version AS version
    JOIN fcon.package AS package ON package.id = version.package_id
    WHERE package.name = %(package)s AND version.version = %(version)s
"""
_SWITCH_AUDITED = """
    SELECT count(*) FROM fcon.audit
    WHERE table_name = 'fcon.package_state' AND action = 'update' AND created_by LIKE 'token:%%'
        AND before ->> 'live_version_id' = %(before)s AND after ->> 'target_version_id' = %(after)s
"""
_RUN_TASK_VERSIONS = "SELECT DISTINCT package_version FROM fcon.task WHERE run_id = %(run_id)s"
_RUN_STATE = "SELECT state FROM fcon.run WHERE id = %(run_id)s"
_FLOW = """
    SELECT entry.is_in_code, coalesce(setting.value, 'off') AS switch, version.version
    FROM fcon.catalog_entry AS entry
    JOIN fcon.package_version AS version ON version.tenant_id = entry.tenant_id AND version.id = entry.package_version_id
    LEFT JOIN fcon.operator_setting AS setting
        ON setting.tenant_id = entry.tenant_id AND setting.entry_id = entry.id AND setting.setting = 'on'
    WHERE entry.kind = 'flow' AND entry.name = %(name)s
"""
_DELIVERY = "SELECT state, reason FROM fcon.delivery WHERE id = %(id)s"
_DELIVERY_TASKS = "SELECT state, package_version FROM fcon.task WHERE delivery_id = %(id)s ORDER BY created_at"
_SENT_TIMES = "SELECT count(*) FROM fcon.delivery_attempt WHERE delivery_id = %(id)s"
# "Time passes": the wait before the delivery's task may start, skipped, once the task is on the version switched to.
_SEND_NOW = """
    UPDATE fcon.task SET not_before = statement_timestamp()
    WHERE delivery_id = %(id)s AND state = 'queued' AND package_version = %(version)s RETURNING id
"""
_TASK_VERSION = "SELECT state, package_version FROM fcon.task WHERE id = %(id)s"


class PackageSwitching:
    """The operator's switches, the versions they switch between, and what the environment then holds."""

    def __init__(self, world, installing, catalog):
        self.world = world
        self.installing = installing  # pages/package_installing.py: publishing, installing, the worker
        self.publishing = installing.publishing
        self.workers = installing.workers
        self.catalog = catalog  # pages/catalog_commands.py: `fcon catalog record`, `fcon settings set`
        self.answer = None
        self.runs = {}  # flow -> the id of the run queued for it
        self.task = None  # the failed deliver task of the scenario
        self.delivery = None  # the waiting delivery of the scenario

    # -- the database ------------------------------------------------------------------

    def _rows(self, query, **params):
        with psycopg.connect(self.world.scenario_database, autocommit=True) as connection:
            return connection.execute(query, params).fetchall()

    def _one(self, query, **params):
        rows = self._rows(query, **params)
        return rows[0][0] if rows else None

    # -- the developer's versions --------------------------------------------------------

    def _project(self, package, flow):
        """The project of `package` the scenario builds, started with its first flow when it is not the current one."""
        project = self.publishing.project
        if project.folder is None or project.folder.name != package:
            project.started_flow(package, flow)
        return project

    def _first_flow(self, package):
        return STOCK_FLOW if package == "stock-flows" else pp.FLOW

    def with_flow(self, package_version, flow):
        """The project of the version has the flow `flow` (`fcon new flow <local name>` when it has not)."""
        package, _ = pp.split(package_version)
        project = self._project(package, self._first_flow(package))
        local = flow.split(".", 1)[1]
        if not (project.folder / "src" / package.replace("-", "_") / (local.replace("-", "_") + ".py")).exists():
            answer = project.fcon(NEW, FLOW, local)
            assert answer.exit_code == pc.FINE, answer

    def without_flow(self, package_version, flow):
        """The project of the version no longer has the flow `flow`: its module and its test removed."""
        package, _ = pp.split(package_version)
        project = self._project(package, self._first_flow(package))
        module = flow.split(".", 1)[1].replace("-", "_")
        source = project.folder / "src" / package.replace("-", "_")
        (source / (module + ".py")).unlink()
        (project.folder / "tests" / ("test_%s.py" % module)).unlink(missing_ok=True)
        if not [each for each in source.glob("*.py") if each.name != "__init__.py"]:
            answer = project.fcon(NEW, FLOW, "price-feed")  # a version declares one flow at least
            assert answer.exit_code == pc.FINE, answer

    def with_flow_taken_over(self, package_version, flow, taker):
        """The project's flow `flow` is now `taker`, a flow of its own: the same dataset and the same destination."""
        package, _ = pp.split(package_version)
        project = self._project(package, self._first_flow(package))
        old, new = flow.split(".", 1)[1], taker.split(".", 1)[1]
        module = project.folder / "src" / package.replace("-", "_") / (old.replace("-", "_") + ".py")
        text = module.read_text(encoding="utf-8")
        assert 'fc.Flow("%s"' % old in text, text
        module.write_text(text.replace('fc.Flow("%s"' % old, 'fc.Flow("%s"' % new), encoding="utf-8")

    def with_secret(self, package_version, connection, secret, needed=True):
        """The project's destination is of the connection `connection`, which needs the secret `secret`, or can do without."""
        package, _ = pp.split(package_version)
        project = self._project(package, self._first_flow(package))
        module = project.folder / pc.FLOW_MODULE
        text = module.read_text(encoding="utf-8")
        code = _SECRET_DESTINATION % {"connection": connection, "secret": secret,
                                      "kind": "fc.Secret" if needed else "fc.Secret | None"}  # fmt: skip
        text = text.replace("\nSAMPLE", code + "\n\nSAMPLE", 1).replace(_DESTINATION, 'ShopApi("orders-sync-destination")')
        module.write_text(text, encoding="utf-8")

    def with_pushed_orders(self, package_version, fetches):
        """The project's orders are pushed by the shop as events; its source can fetch one by its key when `fetches`."""
        package, _ = pp.split(package_version)
        project = self._project(package, self._first_flow(package))
        source, can = ("FetchingShop", ", which it can fetch by their key") if fetches else ("Shop", "")
        (project.folder / pc.FLOW_MODULE).write_text(_PUSHED_ORDERS % {"source": source, "can": can}, encoding="utf-8")
        for test in (project.folder / "tests").glob("test_orders_sync.py"):  # of the sample flow, which reads
            test.unlink()
        self.world.screen.note("%s: the orders pushed as events%s" % (package_version, can))

    def installed(self, environment, package_version):
        """The version, as the project stands, built, published and installed, a worker running."""
        package, _ = pp.split(package_version)
        self._project(package, self._first_flow(package))
        self.publishing.environment(environment)
        self.publishing.build(package_version, libraries=[pp.LIBRARY])
        self.publishing.publish(environment)
        problem = self.publishing.published()
        assert problem is None, problem
        self.installing.checksums[package_version] = pp.checksum_of(self.publishing.file)
        self.installing.worker_running(environment)
        self.installing.install(environment, package_version)
        problem = self.installing.installed(package_version)
        assert problem is None, problem

    def recorded_waiting(self, environment, package_version, flow, waited_flow):
        """The version recorded by hand, its flow `flow` waiting for the dataset `waited_flow` produces."""
        package, version = pp.split(package_version)
        waited_package, local = waited_flow.split(".", 1)
        self.publishing.environment(environment)
        declared = {
            "package": package,
            "version": version,
            "flows": [
                {
                    "name": flow,
                    "dataset": "%s.%s" % (package, DATASET_OF % flow.split(".", 1)[1]),
                    "ready": {"datasets": [{"dataset": "%s.%s" % (waited_package, DATASET_OF % local), "route": None}],
                              "period": "day"},  # fmt: skip
                }
            ],
            "datasets": [],
            "routes": [],
        }
        result = self.catalog.record(declared)
        assert result.ended_well(), result
        self.world.screen.note("%s recorded by hand: %s waits for %s's data" % (package_version, flow, waited_flow))

    # -- the operator's commands -----------------------------------------------------------

    def _fcon(self, *arguments):
        self.answer = self.installing._fcon(*arguments)  # noqa: SLF001 - the same terminal and token
        return self.answer

    def switch(self, environment, package, version, reason=None):
        """`fcon switch <package> <version> --env <environment>` (with `--reason` when given)."""
        return self._fcon(SWITCH, package, version, pi.ENV_FLAG, environment,
                          *([pi.REASON_FLAG, reason] if reason else []))  # fmt: skip

    def restart(self, environment, package):
        """`fcon switch <package> --restart --env <environment>`."""
        return self._fcon(SWITCH, package, RESTART_FLAG, pi.ENV_FLAG, environment)

    def packages(self, environment):
        """`fcon packages --env <environment> --json`: the packages as listed, by name."""
        answer = self._fcon(PACKAGES, pi.ENV_FLAG, environment, JSON_FLAG)
        assert answer.exit_code == pc.FINE, answer
        return {each["package"]: each for each in answer.json()["packages"]}

    def switched_on(self, environment, package_version):
        """The version switched on: installed (a worker running), switched to, and listed so once a worker started it."""
        package, version = pp.split(package_version)
        if package_version not in self.installing.checksums:
            self.installed(environment, package_version)
        self.installing.worker_running(environment)
        self.switch(environment, package, version)
        problem = self.shows(environment, package_version, waited=True)
        assert problem is None, problem

    def set_flow(self, flow, value):
        """`fcon settings set <flow> on <value>` on the server's machine; the result."""
        self.answer = self.catalog.set(flow, "switch", value)
        return self.answer

    def _started_without_worker(self, environment, package, version, query, **values):
        """The switch to the version asked for with no worker running, then its state row written as `query` says."""
        self.installing.no_worker(environment)
        self.switch(environment, package, version)
        [(state_id, _)] = self._rows(_STATE, package=package)
        with psycopg.connect(self.world.scenario_database, autocommit=True) as connection:
            connection.execute(query, {"id": state_id, **values})

    def failed_to_start(self, environment, package, version, times):
        """The version installed and switched to, its state row as `times` failed starts leave it, still in progress."""
        self.installed(environment, "%s %s" % (package, version))
        self._started_without_worker(environment, package, version, _FAILING, times=times, error=A_FAILED_START)
        self.world.screen.note("the switch of %s to %s failed to start %d times" % (package, version, times))

    def failed_ten_times(self, environment, package, version, error):
        """The switch to the version asked for, then its state row as ten failed starts leave it."""
        self._started_without_worker(environment, package, version, _FAILED, error=error)
        self.world.screen.note("the switch of %s to %s failed ten times: %s" % (package, version, error))

    def queued_run(self, flow, package_version, later=False):
        """A run of the flow by hand with its plan task on the version (waiting an hour when `later`)."""
        package, version = pp.split(package_version)
        asked = {"package": package, "flow": flow.split(".", 1)[1], "version": version}
        if later:
            asked["delay_s"] = LATER_S
        run = self.workers.engine_work("queue-run", asked)
        self.runs[flow] = run["run_id"]

    def failed_delivery(self, flow, package_version):
        """A deliver task of the flow on the version, failed."""
        _, version = pp.split(package_version)
        self.task = self.workers.engine_work("failed-delivery", {"flow": flow, "version": version, "error": "refused"})[
            "task_id"
        ]

    def waiting_delivery(self, flow):
        """A delivery of the flow's one route, waiting: no worker takes it before the switch."""
        package, local = flow.split(".", 1)
        self.installing._stop_worker()  # noqa: SLF001 - none claims it between its making and its wait
        asked = {"package": package, "dataset": DATASET_OF % local, "route": DESTINATION_OF % local, "delay_s": LATER_S}
        self.delivery = self.workers.engine_work("waiting-delivery", asked)["delivery_id"]
        self.world.screen.note("a delivery of %s is waiting (%s)" % (flow, self.delivery))

    def retry(self, environment, on_switched_on=False):
        """`fcon retry <task> --env <environment>` (with `--on-switched-on-version`)."""
        return self._fcon(RETRY, self.task, pi.ENV_FLAG, environment, *([ON_SWITCHED_ON_FLAG] if on_switched_on else []))

    def uninstall(self, environment, package_version):
        answer = self.installing.uninstall(environment, package_version)
        assert answer.exit_code == pc.FINE, answer

    # -- what came back ---------------------------------------------------------------------

    def shows(self, environment, package_version, *, target=None, failed_with=None, withdrawn=False, waited=False):
        """Why `fcon packages` does not show the version switched on (with its checksum), and the rest, if it does not.

        With `waited`, it is asked again until it does or `SWITCHED_WITHIN_S` pass.
        """
        package, version = pp.split(package_version)
        deadline = time.monotonic() + (SWITCHED_WITHIN_S if waited else 0)
        while True:
            listed = self.packages(environment).get(package)
            problem = _shown_problem(listed, version, self.installing.checksums.get(package_version),
                                     target, failed_with, withdrawn)  # fmt: skip
            if problem is None or time.monotonic() >= deadline:
                return problem if problem is None else "%s: %s" % (problem, self.workers.output())
            time.sleep(1)

    def shows_no_switch(self, environment, package, live=None):
        """Why `fcon packages` shows a switch of the package in progress or failed, or another version than `live`
        switched on (None: none), if it does."""
        listed = self.packages(environment).get(package)
        if listed is None or (listed["live"], listed["target"], listed["state"]) != (live, None, NO_SWITCH):
            return "expected %s switched on and no switch of %s: %s" % (live or "none", package, json.dumps(listed))
        return None

    def is_switching(self, environment, package, version, failed_starts=0):
        """Why `fcon packages` does not show the package switching to the version, that many starts of it failed."""
        listed = self.packages(environment).get(package)
        found = listed and (listed["target"], listed["state"], listed["failed_starts"])
        if found != (version, SWITCHING, failed_starts):
            return "expected %s switching to %s, %d failed starts: %s" % (
                package, version, failed_starts, json.dumps(listed))  # fmt: skip
        return None

    def state_in_words(self, environment, package):
        """The STATE column of the package's line in `fcon packages --env <environment>`: "" when it says nothing."""
        answer = self._fcon(PACKAGES, pi.ENV_FLAG, environment)
        lines = answer.out.splitlines()
        headings = [line for line in lines if tuple(re.split(r"\s{2,}", line.strip())) == STATE_HEADINGS]
        found = [line for line in lines if line.split(" ", 1)[0] == package]
        assert answer.exit_code == pc.FINE and len(headings) == len(found) == 1, "no line of %s: %r" % (package, answer)
        return found[0][headings[0].index(STATE_HEADINGS[-1]) :].strip()  # the columns line up under their headings

    def audited_switch(self, package, before, after):
        """Why the audit log holds no switch of the package from `before` to `after` by the operator's token, if none."""
        ids = {each: str(self._one(_VERSION_ID, package=package, version=each)) for each in (before, after)}
        found = self._one(_SWITCH_AUDITED, before=ids[before], after=ids[after])
        return None if found else "no switch of %s from %s to %s is in the audit log" % (package, before, after)

    def eventually(self, check, *arguments, **named):
        """Why `check` still fails after a switch has had `SWITCHED_WITHIN_S` to take effect, if it does."""
        deadline = time.monotonic() + SWITCHED_WITHIN_S
        while (problem := check(*arguments, **named)) is not None and time.monotonic() < deadline:
            time.sleep(1)
        return problem

    def run_on(self, flow, package_version):
        """Why the tasks of the flow's run that had not finished are not all on the version, if they are not."""
        _, version = pp.split(package_version)
        run_id = {**self.installing.runs, **self.runs}[flow]
        found = [row[0] for row in self._rows(_RUN_TASK_VERSIONS, run_id=run_id)]
        return None if found == [version] else "the run of %s has tasks on %r" % (flow, found)

    def run_cancelled(self, flow):
        state = self._one(_RUN_STATE, run_id=self.runs[flow])
        return None if state == "cancelled" else "the run of %s is %s" % (flow, state)

    def delivery_sent_by(self, package_version):
        """Why the waiting delivery was not sent, once, by the version, if it was not."""
        _, version = pp.split(package_version)
        self._rows(_SEND_NOW, id=self.delivery, version=version)
        state, _ = self._rows(_DELIVERY, id=self.delivery)[0]
        tasks = self._rows(_DELIVERY_TASKS, id=self.delivery)
        attempts = self._one(_SENT_TIMES, id=self.delivery)
        if (state, tasks, attempts) == (APPLIED, [("done", version)], 1):
            return None
        return "the delivery is %s, its tasks %r, sent %d times" % (state, tasks, attempts)

    def delivery_skipped(self):
        """Why the waiting delivery is not skipped, saying its route left the code, if it is not."""
        state, reason = self._rows(_DELIVERY, id=self.delivery)[0]
        return None if state == SKIPPED and ROUTE_LEFT in (reason or "") else "the delivery is %s: %s" % (state, reason)

    def flow_held(self, flow, package_version=None, *, switch=None, in_code=True):
        """Why the catalog does not hold the flow in the code (or out of it) at the version, switched so, if it does not."""
        rows = self._rows(_FLOW, name=flow)
        if len(rows) != 1:
            return "the catalog holds %r for %s" % (rows, flow)
        is_in_code, value, version = rows[0]
        if is_in_code != in_code or (switch is not None and value != switch):
            return "the catalog holds %s as %r" % (flow, rows[0])
        if package_version is not None and version != pp.split(package_version)[1]:
            return "%s is at %s, not %s" % (flow, version, package_version)
        return None

    def next_run_on(self, flow, package_version):
        """Why a new run of the flow would not start on the version (its catalog entry's), if it would not."""
        return self.flow_held(flow, package_version)

    def task_on(self, package_version):
        """Why the retried task is not on the version, if it is not (a worker may have taken it since)."""
        _, version = pp.split(package_version)
        rows = self._rows(_TASK_VERSION, id=self.task)
        return None if [row[1] for row in rows] == [version] else "the task is %r" % (rows,)

    def _ended(self, code, *phrases):
        """Why the latest command did not exit with `code`, saying each phrase, if it did not."""
        answer = self.answer
        text = answer.output + getattr(answer, "errors", "")  # a server's command's Answer, or a catalog's Result
        missing = [phrase for phrase in phrases if phrase not in text]
        if answer.exit_code != code or missing or "Traceback" in text:
            return "expected exit %d saying %r: %r" % (code, missing, answer)
        return None

    def says(self, *phrases):
        return self._ended(pc.FINE, *phrases)

    def refused(self, *phrases):
        return self._ended(pp.REFUSED, *phrases)



def _shown_problem(listed, version, checksum, target, failed_with, withdrawn):  # noqa: PLR0913 - what a line shows
    """Why the package's listing is not as asked, if it is not."""
    if listed is None or listed["live"] != version:
        return "the package is listed as %s" % json.dumps(listed)
    if checksum is not None and listed["checksum"] != checksum:
        return "the checksum listed is %s, not %s" % (listed["checksum"], checksum)
    if target is not None and listed["target"] != target:
        return "the switch is to %s, not %s" % (listed["target"], target)
    if failed_with is not None and (listed["state"] != "failed" or listed["last_error"] != failed_with):
        return "the switch is %s with %r" % (listed["state"], listed["last_error"])
    if target is not None and failed_with is None and listed["state"] != "switching":
        return "the package is %s, not switching" % listed["state"]
    if withdrawn and not listed["live_withdrawn"]:
        return "the version switched on is not flagged as withdrawn"
    return None
