"""Writing a block in one transaction when DuckDB refuses some of its rows (connector-duckdb, design decision 2).

DuckDB has no savepoints: a row that breaks a constraint undoes the whole transaction. So the block is
tried whole, and only when that is refused is it tried in halves, each try undone again, until the
refused rows are known; the others are then written in one transaction. Called by the writers.
"""

from collections.abc import Callable, Sequence

import duckdb

from fcon_connector_duckdb.connecting import Connection
from fcon_connector_duckdb.errors import ROW_REFUSED, message
from fcon_connector_duckdb.table import Prepared

type Write[T] = Callable[[Sequence[Prepared]], T]  # writes the changes on the connection, in the transaction open


def written_apart[T](connection: Connection, changes: Sequence[Prepared], write: Write[T]) -> tuple[T, dict[str, str]]:
    """What `write` gave for the rows DuckDB takes, committed together, and why it refused each other one, by `change_id`.

    An error that is not about a row's data is raised, nothing written.
    """
    try:
        return _committed(connection, changes, write), {}
    except ROW_REFUSED:
        refused: dict[str, str] = {}
        taken = _taken(_Trial(connection, write, refused), [], changes)
    return _committed(connection, taken, write), refused


def _committed[T](connection: Connection, changes: Sequence[Prepared], write: Write[T]) -> T:
    """Writes the changes in one transaction and commits it; undone when anything is raised."""
    connection.begin()
    try:
        result = write(changes)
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


class _Trial[T]:
    """Tries changes and undoes them again, keeping why a single one is refused."""

    def __init__(self, connection: Connection, write: Write[T], refused: dict[str, str]) -> None:
        self.connection = connection
        self.write = write
        self.refused = refused

    def refusal(self, changes: Sequence[Prepared]) -> str | None:
        """Why DuckDB refuses the changes together, or None when it takes them; nothing stays written."""
        self.connection.begin()
        try:
            self.write(changes)
        except ROW_REFUSED as err:
            return message(err)
        finally:
            _undone(self.connection)
        return None


def _taken[T](trial: _Trial[T], taken: list[Prepared], changes: Sequence[Prepared]) -> list[Prepared]:
    """`taken` and those of `changes` DuckDB takes with them, in order, the refused ones kept in the trial."""
    if not changes:
        return taken
    why = trial.refusal([*taken, *changes])
    if why is None:
        return [*taken, *changes]
    if len(changes) == 1:
        trial.refused[changes[0].change.change_id] = why
        return taken
    half = len(changes) // 2
    return _taken(trial, _taken(trial, taken, changes[:half]), changes[half:])
