"""The flows, datasets and routes the code declares now, as the overview's pages draw and count them (dashboard-pages).

Each with its latest recorded definition, whether it is on, and until when it is paused: the
operator's value, else the code's, else the product's default, as `fcon settings` gives them. And
each route's open work: what waits, is held, failed or is set aside. Reads only, in the caller's
transaction; the services that call it check who asks.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from fcon_server.catalog.known_settings import NONE, Kind, setting_named
from fcon_server.store.transaction import Transaction


@dataclass(frozen=True)
class Entry:
    """A flow, dataset or route in the code: its definition, and its switch and pause as set now, None when nobody set one."""

    id: UUID
    kind: str
    name: str
    definition: dict[str, Any]
    switch: str | None
    pause: str | None

    @property
    def is_on(self) -> bool:
        """Whether a flow or route is switched on."""
        return (self.switch or setting_named(Kind(self.kind), "on").default) == "on"

    def paused_until(self, now: datetime) -> datetime | None:
        """When the pause of a route ends; None for one not paused at `now`."""
        if self.pause is None or self.pause == NONE:
            return None
        until = datetime.fromisoformat(self.pause)
        return until if until > now else None

    @property
    def dataset(self) -> str | None:
        """The dataset a flow reads or a route sends, by name; None when the definition names none."""
        found = self.definition.get("dataset")
        return found if isinstance(found, str) else None


_IN_CODE = """
    SELECT e.id, e.kind, e.name, d.definition,
        coalesce(switch.value, d.definition -> 'settings' ->> 'on') AS switch,
        coalesce(pause.value, d.definition -> 'settings' ->> 'paused-until') AS pause
    FROM fcon.catalog_entry e
    JOIN fcon.catalog_definition d
        ON d.tenant_id = %(tenant_id)s AND d.package_version_id = e.package_version_id AND d.entry_id = e.id
    LEFT JOIN fcon.operator_setting switch
        ON switch.tenant_id = %(tenant_id)s AND switch.entry_id = e.id AND switch.setting = 'on'
    LEFT JOIN fcon.operator_setting pause
        ON pause.tenant_id = %(tenant_id)s AND pause.entry_id = e.id AND pause.setting = 'paused-until'
    WHERE e.tenant_id = %(tenant_id)s AND e.is_in_code AND e.kind IN ('flow', 'dataset', 'route')
    ORDER BY e.name COLLATE "und-x-icu"
"""


def entries_in_code(tx: Transaction) -> list[Entry]:
    """Every flow, dataset and route the code declares now, sorted by name."""
    return tx.fetch_all(Entry, _IN_CODE)


@dataclass(frozen=True)
class OpenWork:
    """A route's open work: its deliveries still to end, its holds waiting for a person, its failed deliveries, its open set-aside records."""

    waiting: int = 0
    held: int = 0
    failed: int = 0
    set_aside: int = 0

    def plus(self, other: OpenWork) -> OpenWork:
        """The two routes' open work together."""
        return OpenWork(
            self.waiting + other.waiting,
            self.held + other.held,
            self.failed + other.failed,
            self.set_aside + other.set_aside,
        )


@dataclass(frozen=True)
class _RouteWork(OpenWork):
    """A route's open work as the query gives it; the route is the empty UUID's for none."""

    route_id: UUID | None = None


# Deliveries by the partial index `delivery_open`, records set aside by `set_aside_record_open`, holds by `hold_waiting`.
_OPEN_WORK = """
    SELECT route_id, sum(waiting)::integer AS waiting, sum(held)::integer AS held, sum(failed)::integer AS failed,
        sum(set_aside)::integer AS set_aside
    FROM (
        SELECT route_id, count(*) FILTER (WHERE state IN ('waiting', 'applying', 'reversing')) AS waiting, 0 AS held,
            count(*) FILTER (WHERE state = 'failed') AS failed, 0 AS set_aside
        FROM fcon.delivery
        WHERE tenant_id = %(tenant_id)s AND state IN ('waiting', 'applying', 'reversing', 'failed')
        GROUP BY route_id
        UNION ALL
        SELECT route_id, 0, count(*), 0, 0 FROM fcon.hold
        WHERE tenant_id = %(tenant_id)s AND state = 'waiting' GROUP BY route_id
        UNION ALL
        SELECT route_id, 0, 0, 0, count(*) FROM fcon.set_aside_record
        WHERE tenant_id = %(tenant_id)s AND state = 'open' GROUP BY route_id
    ) AS work
    GROUP BY route_id
"""


def open_work(tx: Transaction) -> Mapping[UUID | None, OpenWork]:
    """Each route's open work, by its id; under None what has no route, such as a record set aside as it was read."""
    found = tx.fetch_all(_RouteWork, _OPEN_WORK)
    return {row.route_id: OpenWork(row.waiting, row.held, row.failed, row.set_aside) for row in found}
