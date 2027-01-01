"""What the plan and seal tasks share: the supervisor runs them against the store alone, under a time limit.

Neither runs package code, so neither has a host to stop: each transaction of theirs is held to
the task's time limit by `statement_timeout` (engine-tasks, decision 8), and a statement over it
is cancelled, which rolls the transaction back. A database error tries the task again later, as a
passing error. Each such task's ending is logged in one line naming its tenant, task, run and
kind, never its claim token.
"""

import logging

from psycopg import errors as pg_errors

from fcon_server.engine.attempts import PassingError, retry, retry_database_error
from fcon_server.engine.claims import ClaimedTask
from fcon_server.store.context import Context
from fcon_server.store.errors import StoreError
from fcon_server.store.transaction import Store, Transaction
from fcon_server.worker.reads import OVER_TIME, RunningTask

log = logging.getLogger("fcon.worker")


def limit_time(tx: Transaction, seconds: float) -> None:
    """Holds the rest of the transaction's statements to `seconds` each (`SET LOCAL statement_timeout`)."""
    tx.execute("SELECT set_config('statement_timeout', %(timeout)s, true)", {"timeout": f"{round(seconds * 1000)}ms"})


def retry_after(store: Store, context: Context, task: RunningTask, err: StoreError) -> str:
    """Ends the task's attempt on the database error `err`, as a passing error, and gives the task's new state.

    A statement cancelled over the time limit says so, and spends a try; any other error says what the
    store says, and spends none, up to a limit in time (`retry_database_error`, #202 group 1 D).
    Raises `LeaseLostError` when the claim's token is no longer the task's.
    """
    with store.transaction(context) as tx:
        if isinstance(err.__cause__, pg_errors.QueryCanceled):
            return retry(tx, task.claimed, task.settings, PassingError(OVER_TIME))
        return retry_database_error(tx, task.claimed, task.settings, str(err))


def log_ended(claimed: ClaimedTask, state: str) -> None:
    """Logs the task's ending: its tenant, kind, id, run and the state it ended in."""
    log.info("tenant %s: %s task %s of run %s %s", claimed.tenant_id, claimed.kind, claimed.id, claimed.run_id, state)
