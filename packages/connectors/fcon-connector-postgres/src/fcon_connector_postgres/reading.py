"""The Postgres connector's sources: a table's rows (`TableSource`) and a query's (`QuerySource`) (connector-postgres, design 5).

A read runs on the read side, in a read-only, repeatable-read transaction, through a named
server-side cursor, `block_size` rows per block. With a cursor column it reads the rows whose
value is at or after the last position less the look-back, in the order of that column and the
key, each block's position its last cursor value (a first read takes the rows without one first,
so a read the hub saves part way leaves none behind); the hub's fingerprints drop the rows read
again. Without one it reads every row, in the key's order. `fetch` reads the rows of some keys
instead, as they are now, for an event that only names its record (urgent-work-first, 3). A query is read as a subquery, so the
same filter and order apply. The table's and columns' names are quoted; the query is the flow's
own code, trusted like the rest of it (Threats). Bound through the package's `table` and `query`
streams.
"""

from abc import ABC, abstractmethod
from collections.abc import Iterator, Sequence
from datetime import timedelta
from itertools import batched
from typing import LiteralString, cast

from psycopg import sql
from psycopg.cursor import Cursor
from psycopg.rows import DictRow, dict_row

from fcon_connector_postgres.connecting import connected, identifier, side_settings
from fcon_connector_postgres.current import rows_by_key
from fcon_connector_postgres.errors import Where
from fcon_connector_postgres.values import kept, position_of, resumed_at
from fcon_sdk.changes import Block
from fcon_sdk.connectors import Context, Source
from fcon_sdk.errors import FlowCodeError
from fcon_sdk.values import Deleted, Partition, Position, is_count

BLOCK_SIZE = 500  # rows per block unless the flow sets it (design decision 5)


class _RowSource(Source, ABC):
    """What the table and query sources share: the key, the cursor column and its look-back, the block size, the read."""

    def __init__(  # the flow's options, as the kit makes the source with them
        self,
        *,
        key: str,
        cursor: str | None = None,
        overlap: timedelta | None = None,
        delete_cap: float = 0.2,
        block_size: int = BLOCK_SIZE,
    ) -> None:
        if not is_count(block_size, least=1):
            raise FlowCodeError(
                "bad-block-size",
                "the Postgres stream",
                f"a block size of {block_size!r} is not a whole number from 1 up",
                "Give the rows per block, such as block_size=500.",
            )
        self.key = key
        self.cursor = cursor
        self.overlap = overlap
        self.delete_cap = delete_cap  # the dataset's, for its full reads; the read itself does not use it
        self.block_size = block_size

    @abstractmethod
    def _rows(self) -> sql.Composable:
        """The rows read, as a FROM clause names them: the table, or the query as a subquery."""

    @abstractmethod
    def _where(self, ctx: Context) -> Where:
        """What a read works on, for its reasons and log line."""

    def read(self, ctx: Context, pos: Position | None, partition: Partition | None = None) -> Iterator[Block]:
        """The blocks of a read from `pos`: by the cursor column when there is one, else every row; the last has `last=True`.

        Raises `Retry` or `Fail` for what Postgres said. `partition` is not used: the streams
        read no slices of their own.
        """
        with (
            connected(ctx, self._where(ctx)) as connection,
            connection.cursor(name="fcon_read", row_factory=dict_row) as rows,
        ):
            rows.execute(*self._statement(pos))
            yield from self._blocks(rows, pos)

    def fetch(self, ctx: Context, keys: Sequence[str]) -> Iterator[Block]:
        """The rows of `keys` as they are now, `block_size` keys a query and a block, all of one moment; the last has `last=True`.

        A key with no row, or one its column can't hold, is `Deleted`. A row whose key is spelled
        otherwise than it was asked (1001 for `01001`) is given, and nothing is said of the key asked
        for. Raises `Retry` or `Fail` for what Postgres said: an error is never "not there".
        """
        batches = list(batched(dict.fromkeys(keys), self.block_size, strict=False)) or [()]
        with connected(ctx, self._where(ctx)) as connection:
            for number, batch in enumerate(batches, start=1):
                found = rows_by_key(connection, self._rows(), self.key, batch, fetching=True) if batch else []
                there = {asked for asked, _ in found}
                gone = [Deleted(key) for key in batch if key not in there]
                yield Block([record for _, record in found], deletes=gone, last=number == len(batches))

    def _statement(self, pos: Position | None) -> tuple[sql.Composed, tuple[object, ...]]:
        """The read's statement and its parameters: from the position less the look-back, or every row."""
        order: list[sql.Composable] = [identifier(self.key)]
        filtered = sql.SQL("")
        params: tuple[object, ...] = ()
        if self.cursor is not None:
            by_change = identifier(self.cursor)
            order.insert(0, by_change if pos is not None else sql.SQL("{} NULLS FIRST").format(by_change))
            if pos is not None:
                filtered = sql.SQL(" WHERE {} >= %s").format(identifier(self.cursor))
                params = (resumed_at(pos, self.overlap),)
        statement = sql.SQL("SELECT * FROM {} AS r{} ORDER BY {}").format(
            self._rows(), filtered, sql.SQL(", ").join(order)
        )
        return statement, params

    def _blocks(self, rows: Cursor[DictRow], pos: Position | None) -> Iterator[Block]:
        """The rows in blocks of `block_size`, each with its position; one last block, empty when nothing was read."""
        batch = rows.fetchmany(self.block_size)
        while True:
            following = rows.fetchmany(self.block_size) if len(batch) == self.block_size else []
            pos = self._position(batch, pos)
            yield Block([{name: kept(value) for name, value in row.items()} for row in batch], pos, last=not following)
            if not following:
                return
            batch = following

    def _position(self, batch: list[DictRow], pos: Position | None) -> Position:
        """Where a read is after `batch`: its last cursor value, else where it was; None for a read without a cursor."""
        if self.cursor is None:
            return None
        values = [row[self.cursor] for row in batch if row[self.cursor] is not None]
        return position_of(values[-1]) if values else pos


class TableSource(_RowSource):
    """A table's rows, by its name (`orders` or `shop.orders`), keyed by `key`, found changed by `cursor` or read whole."""

    def __init__(  # noqa: PLR0913  # the flow's options, as the kit makes the source with them
        self,
        *,
        table: str,
        key: str,
        cursor: str | None = None,
        overlap: timedelta | None = None,
        delete_cap: float = 0.2,
        block_size: int = BLOCK_SIZE,
    ) -> None:
        super().__init__(key=key, cursor=cursor, overlap=overlap, delete_cap=delete_cap, block_size=block_size)
        self.table = table

    def _rows(self) -> sql.Composable:
        """The table, its name quoted."""
        return identifier(self.table)

    def _where(self, ctx: Context) -> Where:
        """The read side, reading the table."""
        return Where("read", side_settings(ctx), self.table)


class QuerySource(_RowSource):
    """The rows a query gives (`sql`), keyed by `key`, found changed by `cursor` or read whole."""

    def __init__(  # noqa: PLR0913  # the flow's options, as the kit makes the source with them
        self,
        *,
        sql: str,
        key: str,
        cursor: str | None = None,
        overlap: timedelta | None = None,
        delete_cap: float = 0.2,
        block_size: int = BLOCK_SIZE,
    ) -> None:
        super().__init__(key=key, cursor=cursor, overlap=overlap, delete_cap=delete_cap, block_size=block_size)
        self.sql = sql

    def _rows(self) -> sql.Composable:
        """The query as a subquery; a `%` in it is kept as it is, not read as a parameter."""
        return sql.SQL("({})").format(sql.SQL(cast(LiteralString, self.sql.replace("%", "%%"))))

    def _where(self, ctx: Context) -> Where:
        """The read side, running the query."""
        return Where("read", side_settings(ctx), None)
