"""Writing a block in one transaction when DuckDB refuses some of its rows (connector-duckdb, design decision 2).

DuckDB has no savepoints: a row that breaks a constraint undoes the whole transaction. So the block is
tried whole, and only when that is refused is it tried in halves, each try undone again, until the
refused rows are known; the others are then written in one transaction. The tries end after
`TRIED_FOR_S`, since the file stays locked while they last. Called by the writers.
"""

import time
from collections.abc import Callable, Sequence

import duckdb

from fcon_connector_duckdb.connecting import Connection
from fcon_connector_duckdb.errors import ROW_REFUSED, message
from fcon_connector_duckdb.table import Prepared
from fcon_sdk.changes import Fail

TRIED_FOR_S = 120.0  # how long refused rows are looked for: well inside the 15 minutes the hub gives a block
TOO_MANY_REFUSED = (
    "DuckDB refuses so many of the block's rows that they could not all be found in {seconds:.0f} s, nothing was "
    "written: {found} found so far, the first because of: {why}"
)

type Write[T] = Callable[[Sequence[Prepared]], T]  # writes the changes on the connection, in the transaction open


def written_apart[T](
    connection: Connection, changes: Sequence[Prepared], *, write: Write[T], attempt: Write[object]
) -> tuple[T, dict[str, str]]:
    """What `write` gave for the rows DuckDB takes, committed together, and why it refused each other one, by `change_id`.

    `attempt` writes the same rows for a try that is undone. Raises `Fail` when finding the refused
    ones takes too long; an error that is not about a row's data is raised as it is. Nothing is written then.
    """
    try:
        return committed(connection, lambda: write(changes)), {}
    except ROW_REFUSED:
        refused: dict[str, str] = {}
        trial = _Trial(connection, attempt, refused)
        if trial.refusal([]) is not None:  # refused with no row at all, as a slice's removal may be: no row's fault
            raise
        taken = _taken(trial, [], changes)
    return committed(connection, lambda: write(taken)), refused


def committed[T](connection: Connection, work: Callable[[], T]) -> T:
    """What `work` gave, done in one transaction and committed; undone when anything is raised."""
    connection.begin()
    try:
        result = work()
        connection.commit()
    except BaseException:
        _undone(connection)
        raise
    return result


def _undone(connection: Connection) -> None:
    """Rolls the transaction back; one DuckDB has already ended has nothing left to undo."""
    try:
        connection.rollback()
    except duckdb.TransactionException:
        return


class _Trial:
    """Tries changes and undoes them again, keeping why a single one is refused."""

    def __init__(self, connection: Connection, attempt: Write[object], refused: dict[str, str]) -> None:
        self.connection = connection
        self.attempt = attempt
        self.refused = refused
        self.give_up_at = time.monotonic() + TRIED_FOR_S

    def refusal(self, changes: Sequence[Prepared]) -> str | None:
        """Why DuckDB refuses the changes together, or None when it takes them; nothing stays written.

        Raises `Fail` once the time for tries is over.
        """
        self.connection.begin()
        try:
            self.attempt(changes)
        except ROW_REFUSED as err:
            if time.monotonic() > self.give_up_at:
                why = next(iter(self.refused.values()), message(err))
                raise Fail(TOO_MANY_REFUSED.format(seconds=TRIED_FOR_S, found=len(self.refused), why=why)) from None
            return message(err)
        finally:
            _undone(self.connection)
        return None


def _taken(trial: _Trial, taken: list[Prepared], changes: Sequence[Prepared]) -> list[Prepared]:
    """`taken` and those of `changes` DuckDB takes with them, in order, the refused ones kept in the trial."""
    why = trial.refusal([*taken, *changes])
    if why is None:
        return [*taken, *changes]
    if len(changes) == 1:
        trial.refused[changes[0].change.change_id] = why
        return taken
    half = len(changes) // 2
    return _taken(trial, _taken(trial, taken, changes[:half]), changes[half:])
