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
    made_since,
    nowhere,
    placed,
    resumed,
)
from fcon_connector_sap_s4_cpi.settings import SapS4CpiSettings
from fcon_sdk.changes import Block, Fail, Record
from fcon_sdk.connectors import Context, Source
from fcon_sdk.values import Partition, Position


def related(row: Row, navigation: str) -> list[Row]:
    """The records of an expanded navigation (`{"results": [...]}`), all of them.

    Raises `Fail` naming the navigation when SAP left it out, gave only a part of it, or gave
    something else: taken for none, a full comparison would delete what it holds.
    """
    given = row.get(navigation)
    expanded = cast(Row, given) if isinstance(given, dict) else {}
    if expanded.get("__next") is not None:
        raise Fail(f"SAP gave only a part of {navigation}")
    results = expanded.get("results")
    if not isinstance(results, list) or not all(isinstance(each, dict) for each in cast(list[object], results)):
        raise Fail(f"SAP gave a {navigation} that is not a list of records")
    return cast(list[Row], results)


def related_one(row: Row, navigation: str) -> Row:
    """The one record of an expanded navigation; raises `Fail` naming it when SAP left it out or only named its address."""
    given = row.get(navigation)
    if not isinstance(given, dict) or "__deferred" in given:
        raise Fail(f"SAP gave {navigation} in a shape that is not a record")
    return cast(Row, given)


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

    @abstractmethod
    def reads(self, ctx: Context) -> str:
        """What the side's settings and the stream's options have it read, kept in its position (`paging.resumed`)."""

    def rows(self, ctx: Context, page: list[Row]) -> list[Row]:
        """The rows of a page SAP gave, one record each: the page itself, unless the stream's rows hold several."""
        return page

    def read(self, ctx: Context, pos: Position | None, partition: Partition | None = None) -> Iterator[Block]:
        """The blocks of what SAP changed since `pos` less ten minutes, each at its last row's change time.

        The first time, every record by key, the last block at the greatest change time seen and
        the others at none, since the hub may seal a long read part way (design decision 3c).
        So too when `pos` is of something else than the stream now reads. The records made since
        come first, by their creation day, at `pos`: SAP gives one never changed no change time.
        `partition` is not used: a slice of the prices is its own source (design decision 9).
        """
        client = ODataClient(ctx, f"reading {self.what}")
        began, of = ctx.clock(), self.reads(ctx)
        since = resumed(pos, of)
        with self.logged(ctx, client):
            entity_set = self.entity_set(ctx)
            if since is None:
                latest = LatestChange()
                pages = (latest.seen(self.rows(ctx, page)) for page in by_key(client, entity_set))
                yield from held_blocks(
                    pages, lambda row: self.record(ctx, row), None, after=lambda: placed(latest.until(began), of)
                )
            else:
                for page in by_key(client, made_since(entity_set, since)):
                    yield Block([self.record(ctx, row) for row in self.rows(ctx, page)], pos, last=False)
                pages = (self.rows(ctx, page) for page in changed_since(client, entity_set, since))
                yield from blocks(
                    pages, lambda row: self.record(ctx, row), pos, at=lambda page: placed(last_change(page), of)
                )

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
