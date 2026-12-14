"""A task's log and a run's whole log (R7.4, R7.15, R7.21; basic-dashboard, design decisions 1 and 2).

The lines the worker kept (`fcon_server.worker.log_lines`), in the order written: by time, then
id. Each names its task, the slice it worked on and a deliver task's route. A run's log can be
narrowed to warnings and errors. Pages follow on by key.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import LiteralString
from uuid import UUID

from fcon_server.dashboard.paging import Key
from fcon_server.dashboard.runs import RunRow, run_row
from fcon_server.dashboard.tasks import task_of_run
from fcon_server.store.transaction import Store
from fcon_server.users.rights import Action, Caller, require

LOG_PAGE = 100  # lines a page shows
PROBLEMS = ("WARNING", "ERROR", "CRITICAL")  # the levels "warnings and errors" keeps


@dataclass(frozen=True)
class LogLineRow:
    """A kept log line, with the task that logged it, that task's kind, its slice and a delivery's route."""

    id: UUID
    logged_at: datetime
    level: str
    logger: str
    message: str
    attempt: int
    task_id: UUID
    task_kind: str
    partition: str | None
    route: str | None

    @property
    def is_problem(self) -> bool:
        """Whether the line is a warning or an error."""
        return self.level in PROBLEMS


@dataclass(frozen=True)
class LogPage:
    """A page of log lines, and the key the next page follows on from; None when there is none."""

    lines: tuple[LogLineRow, ...]
    following: Key | None


@dataclass(frozen=True)
class RunLog:
    """A run, and a page of its whole log."""

    run: RunRow
    page: LogPage


_LINES: LiteralString = """
    SELECT l.id, l.logged_at, l.level, l.logger, l.message, l.attempt, l.task_id, t.kind AS task_kind,
        p.values_key AS partition, route.name AS route
    FROM fcon.task_log_line l
    JOIN fcon.task t ON t.tenant_id = %(tenant_id)s AND t.id = l.task_id
    LEFT JOIN fcon.delivery d ON d.tenant_id = %(tenant_id)s AND d.id = t.delivery_id
    LEFT JOIN fcon.partition p ON p.tenant_id = %(tenant_id)s AND p.id = coalesce(t.partition_id, d.partition_id)
    LEFT JOIN fcon.catalog_entry route ON route.tenant_id = %(tenant_id)s AND route.id = d.route_id
    WHERE l.tenant_id = %(tenant_id)s
"""
_PAGED: LiteralString = """
        AND (NOT %(problems_only)s OR l.level = ANY(%(problems)s))
        AND (%(after_at)s::timestamptz IS NULL OR (l.logged_at, l.id) > (%(after_at)s, %(after_id)s))
    ORDER BY l.logged_at, l.id
    LIMIT %(limit)s
"""
_RUN_LINES = _LINES + " AND l.run_id = %(run_id)s" + _PAGED
_TASK_LINES = _LINES + " AND l.task_id = %(task_id)s" + _PAGED


def _params(after: Key | None, *, problems_only: bool) -> dict[str, object]:
    """The paging and narrowing values the queries take."""
    return {
        "problems_only": problems_only,
        "problems": list(PROBLEMS),
        "after_at": None if after is None else after.at,
        "after_id": None if after is None else after.id,
        "limit": LOG_PAGE + 1,
    }


def _page(rows: list[LogLineRow]) -> LogPage:
    """The first `LOG_PAGE` rows, and the key of the last when more follow."""
    shown = tuple(rows[:LOG_PAGE])
    return LogPage(shown, Key(shown[-1].logged_at, shown[-1].id) if len(rows) > LOG_PAGE else None)


def run_log(
    store: Store, caller: Caller, run_id: UUID, after: Key | None = None, *, problems_only: bool = False
) -> RunLog:
    """The run `run_id` and a page of its whole log after `after`; raises `NotFoundError` when the tenant has no such run."""
    require(store, caller, Action.SEE_RUNS)
    with store.transaction(caller.context) as tx:
        run = run_row(tx, run_id)
        rows = tx.fetch_all(LogLineRow, _RUN_LINES, {"run_id": run_id, **_params(after, problems_only=problems_only)})
    return RunLog(run, _page(rows))


def task_log(store: Store, caller: Caller, run_id: UUID, task_id: UUID, after: Key | None = None) -> LogPage:
    """A page of the task's own log after `after`; raises `NotFoundError` as `task_of_run`."""
    require(store, caller, Action.SEE_RUNS)
    with store.transaction(caller.context) as tx:
        task_of_run(tx, run_id, task_id)
        rows = tx.fetch_all(LogLineRow, _TASK_LINES, {"task_id": task_id, **_params(after, problems_only=False)})
    return _page(rows)
