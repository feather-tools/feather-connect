"""The worker's supervisor (engine-workers, design decision 3; ADR 0031): `fcon worker` runs it until told to stop.

It adds the worker's row and starts the heartbeat on a thread of its own. Until the stop event a
stop signal sets, its main thread claims tasks across tenants while it runs fewer than its tasks
at once, and runs each on a thread of its own, its lease renewed (`renewal.py`). Plan and seal
tasks run no package code, so any worker claims them and runs them here, against the store alone
(`plans.py`, `seals.py`; engine-tasks, decision 1). A read or deliver task, only of a package
version the worker hosts, runs in a host of its version taken from the worker's pool (`pool.py`),
its read written by `reads.py`, its delivery sent by `deliveries.py`; a hosted seal task, of a
pushed slice, likewise, its events sealed by `event_seals.py`. Each kind is run by its entry in `_SUPERVISED` or `_HOSTED`, and the
worker claims the kinds those name. Before a task, it claims an install of any tenant
(`installs.py`; package-install), then a connection's test asked for on a page, for a version it
hosts, and runs it on a thread of its own (`connection_tests.py`). At its start and every hour it
cleans its cache of environments (`environment_cache.py`). A thread of its own refreshes the
installed versions it hosts from the registry beside the folders it was given, and starts a
switch's target (`versions.py`; package-switch); its heartbeat says what it hosts now. Its claim
takes hosted tasks of its own tenant only. Once stopped, it lets the tasks it is running end,
stops its hosts, and marks its row stopped.
"""

import logging
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from functools import partial
from importlib.metadata import version
from pathlib import Path
from uuid import UUID

from fcon_sdk.boundary.lockdown import HostLimits
from fcon_server.connections.sealing import EncryptionKey
from fcon_server.engine.attempts import retry_database_error
from fcon_server.engine.claims import ClaimedTask, claim
from fcon_server.engine.errors import LeaseLostError
from fcon_server.engine.settings import Settings, default_settings
from fcon_server.engine.triggers import URGENT
from fcon_server.hosting.process import AS_THE_WORKER, HostSetup
from fcon_server.store.context import Context, bind
from fcon_server.store.errors import StoreError
from fcon_server.store.transaction import Store
from fcon_server.worker.connection_tests import claim_test, run_test_request
from fcon_server.worker.deliveries import run_deliver
from fcon_server.worker.environment_cache import CLEAN_EVERY_S, clean_cache, default_cache, registry_kept
from fcon_server.worker.event_seals import run_event_seal
from fcon_server.worker.heartbeats import Hosted, beat, start_worker, stop_worker
from fcon_server.worker.hosts import Host, HostedCode, stopped_past
from fcon_server.worker.installs import Installer, claim_install, run_install
from fcon_server.worker.load_check import load_check
from fcon_server.worker.plans import run_plan
from fcon_server.worker.pool import HostPool
from fcon_server.worker.reads import RunningTask, package_of, run_read
from fcon_server.worker.renewal import Renewal
from fcon_server.worker.seals import run_seal
from fcon_server.worker.versions import REFRESH_EVERY_S, RegistryHosting, registry_source

log = logging.getLogger("fcon.worker")

CODE_VERSION = version("fcon-server")  # the product's code a worker runs, shown in the list of workers
READ_TIME_LIMIT_S = 3600.0  # an operator's setting, FCON_WORKER_READ_TIME_LIMIT (design decision 3)
# Plan and seal through `statement_timeout`, since no host runs them (engine-tasks, decision 8);
# worker settings until the operator settings (#34) take them.
PLAN_TIME_LIMIT_S = 600.0
SEAL_TIME_LIMIT_S = 600.0
DELIVER_TIME_LIMIT_S = 900.0  # each block's: its host is stopped past it (engine-tasks, decision 8)
TASKS_AT_ONCE = 4  # an operator's setting, FCON_WORKER_TASKS (design decision 3)
# A host's limits: FCON_HOST_MEMORY_MB, FCON_HOST_PROCESSES, FCON_HOST_OPEN_FILES (host-isolation, decision 6).
HOST_LIMITS = HostLimits(memory_mb=4096, processes=256, open_files=1024)
BEAT_EVERY_S = 10.0  # a heartbeat's period (#42 round 3): three missed, and the worker is shown as gone
# On Windows a wait with no timeout keeps the main thread from running a signal handler, so the
# stop signal's handler, which sets `stop`, would never run: the main thread waits in slices.
STOP_CHECK_S = 0.5


@dataclass(frozen=True)
class WorkerSettings:
    """How a worker runs: tasks at once, each kind's time limit, its heartbeat's period, the engine's numbers (leases, tries).

    `encryption_key` (FCON_ENCRYPTION_KEY) opens the secrets its read and deliver tasks' connections
    hold; without it they are left out (connection-secrets decision 7). `sign_in_allow_http`
    (FCON_SIGN_IN_ALLOW_HTTP) lets an OAuth2 sign-in call a plain http token address, only for
    development with simulated systems (oauth2-tokens, design decision 3). `cache` (FCON_WORKER_CACHE)
    holds the environments of the versions it installs (package-install, decision 8).
    `host_users` (FCON_HOST_USERS, set by the image) is the size of the pool of host users, None on
    a developer's machine; `hosts_unisolated` (FCON_HOSTS_UNISOLATED) runs a production worker's
    hosts as itself on purpose; `host_limits` what each host may use; `hosts` how its hosts start,
    decided as it starts (`fcon_server.hosting.isolation.prepare_hosts`; host-isolation, decisions 2 and 6).
    """

    tasks_at_once: int = TASKS_AT_ONCE
    read_time_limit_s: float = READ_TIME_LIMIT_S
    plan_time_limit_s: float = PLAN_TIME_LIMIT_S
    seal_time_limit_s: float = SEAL_TIME_LIMIT_S
    deliver_time_limit_s: float = DELIVER_TIME_LIMIT_S
    beat_every_s: float = BEAT_EVERY_S
    engine: Settings = field(default_factory=default_settings)
    encryption_key: EncryptionKey | None = field(default=None, repr=False)
    sign_in_allow_http: bool = False
    cache: Path = field(default_factory=default_cache)
    refresh_every_s: float = REFRESH_EVERY_S
    host_users: int | None = None
    hosts_unisolated: bool = False
    host_limits: HostLimits = HOST_LIMITS
    hosts: HostSetup = AS_THE_WORKER


def _beat_until(  # noqa: PLR0913  # the worker, when to stop, how often, and what it hosts now
    store: Store,
    context: Context,
    worker_id: UUID,
    stop: threading.Event,
    beat_every_s: float,
    hosts: HostPool,
) -> None:
    """Marks the worker as heard from, with what it hosts now, every `beat_every_s` until `stop` is set.

    The heartbeat thread's work. A beat that fails (the database out of reach) is logged and tried
    again at the next one, so a worker that is running is not shown as gone once the database is back.
    """
    while not stop.wait(beat_every_s):
        try:
            beat(store, context, worker_id, tuple(hosts.code_of))
        except StoreError as err:
            log.warning("worker %s: a heartbeat failed, tried again in %.0f s: %s", worker_id, beat_every_s, err)


type _Supervised = Callable[[Store, Context, RunningTask, WorkerSettings], None]
type _Hosted = Callable[[Store, Context, RunningTask, Host, HostedCode, WorkerSettings], None]


@dataclass(frozen=True)
class _HostedKind:
    """How the supervisor runs a kind of task in a host: its effect, and the task's time limit, past which the host is stopped.

    None for a kind that times its own steps: a deliver task holds each block to its limit, an
    event seal its host to its fetch's or the seal's.
    """

    run: _Hosted
    time_limit_s: Callable[[WorkerSettings], float] | None


# Each a lambda, so the module's function is looked up when the task runs.
_SUPERVISED: Mapping[str, _Supervised] = {
    "plan": lambda store, context, task, settings: run_plan(store, context, task, settings.plan_time_limit_s),
    "seal": lambda store, context, task, settings: run_seal(store, context, task, settings.seal_time_limit_s),
}
_HOSTED: Mapping[str, _HostedKind] = {
    "read": _HostedKind(
        lambda store, context, task, host, code, _: run_read(store, context, task, host, code),
        lambda settings: settings.read_time_limit_s,
    ),
    "deliver": _HostedKind(
        lambda store, context, task, host, code, settings: run_deliver(
            store, context, task, host, code, block_time_limit_s=settings.deliver_time_limit_s
        ),
        None,
    ),
}
CLAIMED_KINDS = (*_SUPERVISED, *_HOSTED)  # the kinds a worker claims
# A hosted seal task, of a pushed slice, runs in its package's host (events-and-readiness, decision 3);
# it times its host itself, a fetch to the dataset's fetch time limits (adversarial A13).
_EVENT_SEAL = _HostedKind(
    lambda store, context, task, host, code, settings: run_event_seal(
        store, context, task, host, code, settings.seal_time_limit_s
    ),
    None,
)


def _hosted_kind(claimed: ClaimedTask) -> _HostedKind:
    """How the claimed task runs in a host: a hosted seal as an event seal, any other by its kind."""
    return _EVENT_SEAL if claimed.is_hosted else _HOSTED[claimed.kind]


def _run_task(store: Store, context: Context, claimed: ClaimedTask, hosts: HostPool, settings: WorkerSettings) -> None:
    """A task thread's work: runs the claimed task as its kind says, in its tenant, bound for the log, its lease renewed.

    A store error, a lost lease among them, gives the task up: nothing more is written, and the
    sweeper returns it.
    """
    task_context = replace(context, tenant_id=claimed.tenant_id)
    supervised = None if claimed.is_hosted else _SUPERVISED.get(claimed.kind)
    with bind(task_context):  # every log line of the task names its tenant (convention 11)
        if supervised is not None:
            _run_supervised(store, task_context, claimed, supervised, settings)
        else:
            _run_hosted(store, task_context, claimed, hosts, settings)


def _run_supervised(
    store: Store, context: Context, claimed: ClaimedTask, supervised: _Supervised, settings: WorkerSettings
) -> None:
    """Runs a plan or seal task here, with no host: its lease renewed, its time limit its transactions' own."""
    renewal = Renewal(store, context, claimed, settings.engine, lambda: None)  # its fenced end writes nothing then
    renewal.start()
    try:
        supervised(store, context, RunningTask(claimed, settings.engine, renewal.given_up), settings)
    except StoreError as err:
        _after_database_error(store, context, claimed, settings.engine, err)
    finally:
        renewal.finish()


def _run_hosted(
    store: Store, context: Context, claimed: ClaimedTask, hosts: HostPool, settings: WorkerSettings
) -> None:
    """Runs a task of package code with a host of its tenant and version from the pool, its lease renewed.

    A lost lease (a renewal or a block finding the claim someone else's) gives the task up: its
    host is stopped and nothing more is written; the sweeper returns it. Past its kind's time
    limit its host is stopped, and the task tried again.
    """
    kind = _hosted_kind(claimed)
    hosted = Hosted(package_of(store, context, claimed), claimed.package_version)
    host = hosts.take(claimed.tenant_id, hosted)  # gives its slot back itself when a host fails to start
    try:
        renewal = Renewal(store, context, claimed, settings.engine, lambda: host.stop("lease_lost"))
        task = RunningTask(
            claimed,
            settings.engine,
            renewal.given_up,
            settings.encryption_key,
            settings.sign_in_allow_http,
            renewal.send_within,
        )
        limit_s = None if kind.time_limit_s is None else kind.time_limit_s(settings)
        renewal.start()
        try:
            with stopped_past(host, limit_s):
                kind.run(store, context, task, host, hosts.code(hosted), settings)
        except StoreError as err:
            _after_database_error(store, context, claimed, settings.engine, err)
        finally:
            renewal.finish()
    finally:
        hosts.give_back(claimed.tenant_id, hosted, host)


def _after_database_error(
    store: Store, context: Context, claimed: ClaimedTask, engine: Settings, err: StoreError
) -> None:
    """Ends a task its run left on a database error: queued again spending no try, or failed past the limit in time.

    A claim lost, or a database still failing, gives it up instead: the sweeper returns it once its
    lease has run out (#202 group 1 D). So does a deliver task: its own run ends it with its delivery
    (`deliveries._after_store_error`), and one that gets here could not.
    """
    if isinstance(err, LeaseLostError) or claimed.kind == "deliver":  # another worker's now, or a delivery's own to end
        log.warning("task %s: given up: %s", claimed.id, err)
        return
    try:
        with store.transaction(context) as tx:
            retry_database_error(tx, claimed, engine, str(err))
    except (StoreError, LeaseLostError) as again:
        log.warning("task %s: given up: %s; then %s", claimed.id, err, again)


def _claimed(
    store: Store, context: Context, code_of: Mapping[Hosted, HostedCode], settings: Settings, *, only_urgent: bool
) -> ClaimedTask | None:
    """The next task the worker runs, claimed; None when there is none, or the database is out of reach.

    Plan and seal tasks whatever the worker hosts, read and deliver tasks only of the versions it hosts,
    of its own tenant: a worker hosting no package still plans and seals (engine-tasks, decision 1).
    With `only_urgent`, only work started by hand or by an event (ADR 0056).
    """
    hosted = [(each.package, each.version) for each in code_of]
    try:
        with store.transaction(context) as tx:
            return claim(
                tx,
                settings,
                hosted=hosted,
                kinds=CLAIMED_KINDS,
                hosted_tenant=context.tenant_id,
                only_urgent=only_urgent,
            )
    except StoreError as err:
        log.warning("a claim failed, tried again in %.1f s: %s", STOP_CHECK_S, err)
        return None


@dataclass(frozen=True)
class _Work:
    """Work a worker runs on a thread of its own, and whether a person or an event started it (ADR 0056)."""

    thread: threading.Thread
    is_urgent: bool = False


def _is_last_place_kept(running: Sequence[_Work], tasks_at_once: int) -> bool:
    """Whether the worker's one free place is kept for urgent work: every other runs something else.

    So a long comparison never fills a worker (ADR 0056). A worker of one task at a time keeps none.
    """
    return tasks_at_once > 1 and len(running) == tasks_at_once - 1 and not any(each.is_urgent for each in running)


def _next_work(
    store: Store, context: Context, hosts: HostPool, settings: WorkerSettings, *, only_urgent: bool
) -> _Work | None:
    """The worker's next work, not started: an install, a connection's test, else a task; None when none.

    With `only_urgent`, a task only when a person or an event started it.
    """
    code_of = hosts.code_of  # the versions hosted now, as one claim reads them
    install = claim_install(store, context)
    if install is not None:
        return _Work(
            threading.Thread(
                target=run_install,
                args=(store, context, install, installer_of(settings)),
                name=f"fcon-install-{install.id}",
            )
        )
    test = claim_test(store, context, tuple(code_of))
    if test is not None:
        return _Work(
            threading.Thread(
                target=run_test_request,
                args=(store, context, test, code_of[test.hosted], settings.encryption_key, settings.hosts),
                kwargs={"allow_http": settings.sign_in_allow_http},
                name=f"fcon-test-{test.id}",
            )
        )
    claimed = _claimed(store, context, code_of, settings.engine, only_urgent=only_urgent)
    if claimed is None:
        return None
    thread = threading.Thread(
        target=_run_task, args=(store, context, claimed, hosts, settings), name=f"fcon-task-{claimed.id}"
    )
    return _Work(thread, claimed.trigger in URGENT)


def _host_versions_until(hosting: RegistryHosting, stop: threading.Event, refresh_every_s: float) -> None:
    """Refreshes the registry's versions the worker hosts, at once and every `refresh_every_s`, until `stop` is set."""
    while True:
        hosting.refresh()
        if stop.wait(refresh_every_s):
            return


def _clean_cache(store: Store, context: Context, cache: Path) -> None:
    """Removes the environments of the cache no one needs (`clean_cache`); a failure is logged and tried at the next."""
    try:
        clean_cache(cache, registry_kept(store, context), store.clock.now())
    except (StoreError, OSError) as err:
        log.warning("the environments' cache was not cleaned, tried again in an hour: %s", err)


def host_pool(folders: Mapping[Hosted, HostedCode], settings: WorkerSettings) -> HostPool:
    """The worker's pool of hosts, started as its setup says; with a pool of users, an idle host is stopped to free one."""
    hosts = HostPool(folders, settings.tasks_at_once, settings.hosts)
    if settings.hosts.users is not None:
        settings.hosts.users.make_room = hosts.stop_one_idle
    return hosts


def installer_of(settings: WorkerSettings) -> Installer:
    """How the worker installs: in its cache, its load checks run as its hosts do."""
    return Installer(settings.cache, load=partial(load_check, setup=settings.hosts))


def run_worker(
    store: Store,
    context: Context,
    code: tuple[HostedCode, ...],
    stop: threading.Event,
    settings: WorkerSettings = WorkerSettings(),  # frozen, so one shared default is safe
) -> None:
    """Runs a worker hosting the package versions whose `code` it is given until `stop` is set.

    Once stopped, its row says so, and the list of workers leaves it out.
    """
    worker_id = start_worker(store, context, CODE_VERSION, tuple(each.hosted for each in code), settings.hosts.mode)
    folders = {each.hosted: each for each in code}
    hosts = host_pool(folders, settings)
    beating = threading.Event()  # set once the running tasks have ended: a stopping worker beats until then
    heartbeat = threading.Thread(
        target=_beat_until,
        args=(store, context, worker_id, beating, settings.beat_every_s, hosts),
        name="fcon-heartbeat",
        daemon=True,
    )
    heartbeat.start()
    installer = installer_of(settings)
    hosting = RegistryHosting(
        registry_source(store, context, installer), context.tenant_id, hosts, folders, load=installer.load
    )
    versions = threading.Thread(
        target=_host_versions_until, args=(hosting, stop, settings.refresh_every_s), name="fcon-versions"
    )
    versions.start()
    running: list[_Work] = []
    cleaned_at: float | None = None
    while not stop.is_set():
        if cleaned_at is None or time.monotonic() - cleaned_at >= CLEAN_EVERY_S:
            _clean_cache(store, context, settings.cache)
            cleaned_at = time.monotonic()
        running = [each for each in running if each.thread.is_alive()]
        is_full = len(running) >= settings.tasks_at_once
        only_urgent = _is_last_place_kept(running, settings.tasks_at_once)
        work = None if is_full else _next_work(store, context, hosts, settings, only_urgent=only_urgent)
        if work is None:
            stop.wait(STOP_CHECK_S)
            continue
        work.thread.start()
        running.append(work)
    for each in running:
        each.thread.join()
    versions.join()
    beating.set()
    hosts.stop_all()
    heartbeat.join()
    stop_worker(store, context, worker_id)
