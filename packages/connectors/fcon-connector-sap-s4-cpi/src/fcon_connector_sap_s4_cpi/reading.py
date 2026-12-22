"""What the streams share: a read by change time, a list of everything, their log lines, SAP's related records.

`SapSource` is a stream's source: `read` gives the blocks of what changed since the position,
`list_all` every record, each through one `ODataClient` with its own correlation id, the entity
set, the rows of a page and the record its subclass gives (a stream whose SAP has no change time
reads in its own way, design decision 3b). Each read's start is logged with its correlation id; a failed
read is logged naming the connection, what it read and who refused, never a token, a secret or a
record's value (design decision 5). `related` reads an expanded navigation's records.
"""

from abc import ABC, abstractmethod
from collections.abc import Generator, Iterator
from contextlib import contextmanager
from typing import cast

from fcon_connector_sap_s4_cpi.odata import ODataClient, Row
from fcon_connector_sap_s4_cpi.paging import (
    EntitySet,
    LatestChange,
    blocks,
    by_key,
    changed_since,
    held_blocks,
    last_change,
    nowhere,
)
from fcon_connector_sap_s4_cpi.settings import SapS4CpiSettings
from fcon_sdk.changes import Block, Fail, Record
from fcon_sdk.connectors import Context, Source
from fcon_sdk.values import Partition, Position


def related(row: Row, navigation: str) -> list[Row]:
    """The records of an expanded navigation (`{"results": [...]}`); none when SAP gave none.

    Raises `Fail` naming the navigation when it is not a list of records.
    """
    given = row.get(navigation)
    if given is None:
        return []
    results = cast(Row, given).get("results") if isinstance(given, dict) else None
    if not isinstance(results, list) or not all(isinstance(each, dict) for each in cast(list[object], results)):
        raise Fail(f"SAP gave a {navigation} that is not a list of records")
    return cast(list[Row], results)


def side_settings(ctx: Context) -> SapS4CpiSettings:
    """The side's settings the hub gave the call: always the package's connection's, for a bound stream."""
    return cast(SapS4CpiSettings, ctx.settings)


class SapSource(Source, ABC):
    """A stream's source: its reads by change time and its lists, logged; the subclass gives what it reads and its record."""

    what: str  # what the stream reads, in reasons and log lines: "the products"

    @abstractmethod
    def entity_set(self, ctx: Context) -> EntitySet:
        """What the stream reads, with the side's settings in `ctx`."""

    @abstractmethod
    def record(self, ctx: Context, row: Row) -> Record:
        """SAP's row as the stream's record."""

    def rows(self, ctx: Context, page: list[Row]) -> list[Row]:
        """The rows of a page SAP gave, one record each: the page itself, unless the stream's rows hold several."""
        return page

    def read(self, ctx: Context, pos: Position | None, partition: Partition | None = None) -> Iterator[Block]:
        """The blocks of what SAP changed since `pos` less ten minutes, each at its last row's change time.

        The first time, every record by key, the last block at the greatest change time seen and
        the others at none, since the hub may seal a long read part way (design decision 3c).
        `partition` is not used: a slice of the prices is its own source (design decision 9).
        """
        client = ODataClient(ctx, f"reading {self.what}")
        with self.logged(ctx, client):
            entity_set = self.entity_set(ctx)
            if pos is None:
                latest = LatestChange()
                pages = (latest.seen(self.rows(ctx, page)) for page in by_key(client, entity_set))
                yield from held_blocks(pages, lambda row: self.record(ctx, row), None, after=latest.position)
            else:
                pages = (self.rows(ctx, page) for page in changed_since(client, entity_set, cast(str, pos)))
                yield from blocks(pages, lambda row: self.record(ctx, row), pos, at=last_change)

    def list_all(self, ctx: Context) -> Iterator[Block]:
        """Every record, by key, for a scheduled full comparison."""
        client = ODataClient(ctx, f"listing {self.what}")
        with self.logged(ctx, client):
            pages = (self.rows(ctx, page) for page in by_key(client, self.entity_set(ctx)))
            yield from blocks(pages, lambda row: self.record(ctx, row), None, at=nowhere)

    @contextmanager
    def logged(self, ctx: Context, client: ODataClient) -> Generator[None]:
        """Logs the start of the client's read with its correlation id, and its failure with why.

        A source the connection's test makes is bound to no connection: it reads through the one tested.
        """
        connection = self.connection or "the connection being tested"
        ctx.log.info("%s through %s, correlation id %s", client.what, connection, client.correlation_id)
        try:
            yield
        except Fail as err:
            ctx.log.warning(
                "%s through %s failed, correlation id %s: %s",
                client.what,
                connection,
                client.correlation_id,
                err.reason,
            )
            raise
