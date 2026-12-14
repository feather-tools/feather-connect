"""Keeping a task's log lines in the database (basic-dashboard, design decision 1; ADR 0037).

The lines a task's package logs, masked by `PackageLog`, are written to `fcon.task_log_line` a
batch at a time, set-based, with no audit record, in a short transaction of their own. Each line
names its task, its run and the number of the attempt that logged it. The dashboard
reads them back (`fcon_server.dashboard.logs`).
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from fcon_server.engine.claims import ClaimedTask
from fcon_server.hosting.session import LogLine
from fcon_server.store.context import Context
from fcon_server.store.ids import new_id
from fcon_server.store.transaction import Store

_NEW_LINES = """
    CREATE TEMPORARY TABLE IF NOT EXISTS new_log_line (
        tenant_id text NOT NULL, id uuid NOT NULL, logged_at timestamptz NOT NULL, level text NOT NULL,
        logger text NOT NULL, message text NOT NULL
    ) ON COMMIT DROP
"""
_WRITE_LINES = """
    INSERT INTO fcon.task_log_line
        (tenant_id, id, task_id, run_id, attempt, logged_at, level, logger, message, created_at, created_by)
    SELECT n.tenant_id, n.id, %(task_id)s, %(run_id)s, %(attempt)s, n.logged_at, n.level, n.logger, n.message,
        %(stamped_at)s, %(stamped_by)s
    FROM pg_temp.new_log_line n WHERE n.tenant_id = %(tenant_id)s
"""


@dataclass(frozen=True)
class _Number:
    """An attempt's number."""

    number: int


# The attempt under way follows the task's ended ones, as the engine numbers it when it ends.
_THIS_ATTEMPT = """
    SELECT count(*) + 1 AS number FROM fcon.task_attempt WHERE tenant_id = %(tenant_id)s AND task_id = %(task_id)s
"""


class TaskLogLines:
    """Where one claimed task's log lines are kept: the store, in the task's tenant.

    Made as the attempt starts, it reads that attempt's number then, so lines written as the
    attempt ends still name it, not the next.
    """

    def __init__(self, store: Store, context: Context, claimed: ClaimedTask) -> None:
        self._store = store
        self._context = context
        self._claimed = claimed
        with store.transaction(context) as tx:
            found = tx.fetch_one(_Number, _THIS_ATTEMPT, {"task_id": claimed.id})
        self._attempt = found.number if found else 1

    def now(self) -> datetime:
        """The time a line comes, by the store's clock."""
        return self._store.clock.now()

    def keep(self, lines: Sequence[LogLine]) -> None:
        """Writes the lines in one transaction; raises the store's errors."""
        rows = [(new_id(), line.logged_at, line.level, line.logger, line.message) for line in lines]
        task = {"task_id": self._claimed.id, "run_id": self._claimed.run_id, "attempt": self._attempt}
        with self._store.transaction(self._context) as tx:
            tx.execute(_NEW_LINES)
            tx.copy_rows("new_log_line", ["id", "logged_at", "level", "logger", "message"], rows)
            tx.execute(_WRITE_LINES, {**tx.stamp(), **task})
