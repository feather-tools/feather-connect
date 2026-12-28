"""The DuckDB connector's sources: a table's rows (`TableSource`) and a query's (`QuerySource`) (connector-duckdb, design 3).

A read runs on the read side and takes its rows out in one go (`connecting.rows_of`), then gives
them in blocks of `block_size`. With a cursor column it reads the rows whose value is at or after the
last position less the look-back, in the order of that column and the key, each block's position its
last cursor value (a first read takes the rows without one first, so a read the hub saves part way
leaves none behind); the hub's fingerprints drop the rows read again. Without one it reads every
row, in the key's order. `fetch` reads the rows of some keys instead, as they are now, for an event
that only names its record (urgent-work-first, 3). A query is read as a subquery, so the same filter
and order apply; it is the flow's own code, trusted like the rest of it (Threats). Bound through the
package's `table` and `query` streams.
"""

from abc import ABC, abstractmethod
from collections.abc import Iterator, Sequence
from datetime import timedelta
from itertools import batched

from fcon_connector_duckdb.connecting import Connection, connected, rows_of
from fcon_connector_duckdb.current import columns_of, row_of, rows_by_key
from fcon_connector_duckdb.errors import Where, about_table
from fcon_connector_duckdb.settings import DuckDBSettings, side_settings
from fcon_connector_duckdb.statements import Sql, filled, quoted, table_name, trusted
from fcon_connector_duckdb.values import text_of
from fcon_sdk.changes import Block, Fail
from fcon_sdk.connectors import Context, Source
from fcon_sdk.errors import FlowCodeError
from fcon_sdk.kit.tables import BLOCK_SIZE, DELETE_CAP, position_of, resumed_at
from fcon_sdk.values import Deleted, Partition, Position, is_count


class _RowSource(Source, ABC):
    """What the table and query sources share: the key, the cursor column and its look-back, the block size, the read."""

    def __init__(  # the flow's options, as the kit makes the source with them
        self,
        *,
        key: str,
        cursor: str | None = None,
        overlap: timedelta | None = None,
        delete_cap: float = DELETE_CAP,
        block_size: int = BLOCK_SIZE,
    ) -> None:
        if not is_count(block_size, least=1):
            raise FlowCodeError(
                "bad-block-size",
                "the DuckDB stream",
                f"a block size of {block_size!r} is not a whole number from 1 up",
                "Give the rows per block, such as block_size=500.",
            )
        self.key = key
        self.cursor = cursor
        self.overlap = overlap
        self.delete_cap = delete_cap  # the dataset's, for its full reads; the read itself does not use it
        self.block_size = block_size

    @abstractmethod
    def _rows(self) -> Sql:
        """The rows read, as a FROM clause names them: the table, or the query as a subquery."""

    @abstractmethod
    def _where(self, settings: DuckDBSettings) -> Where:
        """What a read works on, for its reasons and log line."""

    def read(self, ctx: Context, pos: Position | None, partition: Partition | None = None) -> Iterator[Block]:
        """The blocks of a read from `pos`: by the cursor column when there is one, else every row; the last has `last=True`.

        Raises `Retry` or `Fail` for what DuckDB said. `partition` is not used: the streams read no
        slices of their own.
        """
        settings = side_settings(ctx)
        with rows_of(ctx, settings, self._where(settings), lambda opened: self._statement(opened, pos)) as rows:
            types = {name: str(column_type) for name, column_type, *_ in rows.description or []}
            yield from self._blocks(rows, types, pos)

    def fetch(self, ctx: Context, keys: Sequence[str]) -> Iterator[Block]:
        """The rows of `keys` as they are now, all of one moment, `block_size` keys a block; the last has `last=True`.

        A key with no row, or one its column can't hold, is `Deleted`. A row whose key is spelled
        otherwise than it was asked (1001 for `01001`) is given, and nothing is said of the key asked
        for. Raises `Retry` or `Fail` for what DuckDB said: an error is never "not there".
        """
        batches = list(batched(dict.fromkeys(keys), self.block_size, strict=False)) or [()]
        settings = side_settings(ctx)
        blocks: list[Block] = []
        with connected(ctx, settings, self._where(settings), read_only=True) as connection:
            connection.begin()  # one moment for every batch, on MotherDuck too
            for number, batch in enumerate(batches, start=1):
                found = rows_by_key(connection, self._rows(), self.key, batch, fetching=True) if batch else []
                there = {asked for asked, _ in found}
                gone = [Deleted(key) for key in batch if key not in there]
                blocks.append(Block([record for _, record in found], deletes=gone, last=number == len(batches)))
        yield from blocks  # the file is closed before the hub stores the first

    def _statement(self, connection: Connection, pos: Position | None) -> tuple[Sql, list[object]]:
        """The read's statement and its parameters: from the position less the look-back, or every row.

        Raises `Fail` when the rows lack the key or the cursor column.
        """
        types = columns_of(connection, self._rows())
        if lacking := [name for name in (self.key, self.cursor) if name is not None and name not in types]:
            raise Fail(f"there is no column {', '.join(lacking)} in what is read")
        if self.cursor is None:
            return filled("SELECT * FROM {rows} AS r ORDER BY {key}", rows=self._rows(), key=quoted(self.key)), []
        if pos is None:
            first = "SELECT * FROM {rows} AS r ORDER BY {cursor} NULLS FIRST, {key}"
            return filled(first, rows=self._rows(), cursor=quoted(self.cursor), key=quoted(self.key)), []
        later = "SELECT * FROM {rows} AS r WHERE {cursor} >= CAST(? AS {type}) ORDER BY {cursor}, {key}"
        statement = filled(
            later,
            rows=self._rows(),
            cursor=quoted(self.cursor),
            type=trusted(types[self.cursor]),
            key=quoted(self.key),
        )
        return statement, [text_of(resumed_at(pos, self.overlap))]

    def _blocks(self, rows: Connection, types: dict[str, str], pos: Position | None) -> Iterator[Block]:
        """The rows in blocks of `block_size`, each with its position; one last block, empty when nothing was read."""
        batch = rows.fetchmany(self.block_size)
        while True:
            following = rows.fetchmany(self.block_size) if len(batch) == self.block_size else []
            records = [row_of(types, values) for values in batch]
            pos = self._position(records, pos)
            yield Block(records, pos, last=not following)
            if not following:
                return
            batch = following

    def _position(self, records: list[dict[str, object]], pos: Position | None) -> Position:
        """Where a read is after the records: their last cursor value, else where it was; None for a read without a cursor."""
        if self.cursor is None:
            return None
        values = [record[self.cursor] for record in records if record[self.cursor] is not None]
        return position_of(values[-1]) if values else pos


class TableSource(_RowSource):
    """A table's rows, by its name (`orders` or `reports.orders`), keyed by `key`, found changed by `cursor` or read whole."""

    def __init__(  # noqa: PLR0913  # the flow's options, as the kit makes the source with them
        self,
        *,
        table: str,
        key: str,
        cursor: str | None = None,
        overlap: timedelta | None = None,
        delete_cap: float = DELETE_CAP,
        block_size: int = BLOCK_SIZE,
    ) -> None:
        super().__init__(key=key, cursor=cursor, overlap=overlap, delete_cap=delete_cap, block_size=block_size)
        self.table = table

    def _rows(self) -> Sql:
        """The table, its name quoted."""
        return table_name(self.table)

    def _where(self, settings: DuckDBSettings) -> Where:
        """The read side, reading the table."""
        return about_table(settings, self.table)


class QuerySource(_RowSource):
    """The rows a query gives (`sql`), keyed by `key`, found changed by `cursor` or read whole."""

    def __init__(  # noqa: PLR0913  # the flow's options, as the kit makes the source with them
        self,
        *,
        sql: str,
        key: str,
        cursor: str | None = None,
        overlap: timedelta | None = None,
        delete_cap: float = DELETE_CAP,
        block_size: int = BLOCK_SIZE,
    ) -> None:
        super().__init__(key=key, cursor=cursor, overlap=overlap, delete_cap=delete_cap, block_size=block_size)
        self.sql = sql

    def _rows(self) -> Sql:
        """The query as a subquery, on lines of its own, so a comment at its end hides nothing."""
        return trusted(f"(\n{self.sql}\n)")

    def _where(self, settings: DuckDBSettings) -> Where:
        """The read side, running the query."""
        return Where(settings, "the query")
