"""`fetch` is never taken away from a pushed dataset (newest-version-wins, design decision 6; the owner, 26-Dec-2026).

A pushed dataset's events only name their record once its source can fetch one by its key, so a
version whose source for it can't, when the dataset's last definition could, would leave those
events with nothing to read. `fetch_taken_away` names each such dataset of a kept version, against
the definition its entry points to now: the switch-on check (`fcon_server.registry.switch_readiness`)
refuses the switch, a restart and a switch back alike, and recording (`fcon_server.catalog.recording`)
refuses to move the entries, for `fcon catalog record` and going live.
"""

from dataclasses import dataclass
from uuid import UUID

from fcon_server.store.transaction import Transaction

KEEP_FETCH = "Keep `fetch` in the source, or put that data in a new dataset."
GO_BACK_FIX = "To go back, switch the flow off and publish a fix that keeps `fetch`."


@dataclass(frozen=True)
class _Name:
    name: str


# A pushed dataset of the kept version whose source can't fetch, whose entry's last definition's could.
_TAKEN_AWAY = """
    SELECT kept.name FROM fcon.catalog_definition AS kept
    JOIN fcon.catalog_entry AS entry ON entry.tenant_id = kept.tenant_id AND entry.id = kept.entry_id
    JOIN fcon.catalog_definition AS last
        ON last.tenant_id = entry.tenant_id AND last.entry_id = entry.id
            AND last.package_version_id = entry.package_version_id
    WHERE kept.tenant_id = %(tenant_id)s AND entry.tenant_id = %(tenant_id)s AND last.tenant_id = %(tenant_id)s
        AND kept.package_version_id = %(version_id)s AND entry.kind = 'dataset'
        AND kept.definition -> 'change' ->> 'kind' = 'events'
        AND NOT coalesce(kept.definition -> 'source' -> 'implements' ? 'fetch', false)
        AND coalesce(last.definition -> 'source' -> 'implements' ? 'fetch', false)
    ORDER BY kept.name
"""


def taken_away(dataset: str) -> str:
    """What is wrong with a version that takes `fetch` away from the pushed dataset."""
    return f"the source of {dataset} can't fetch a record by its key, as its last version could"


def fetch_taken_away(tx: Transaction, version_id: UUID) -> list[str]:
    """The pushed datasets of the kept version whose source can't fetch by key, when their last definition could."""
    return [row.name for row in tx.fetch_all(_Name, _TAKEN_AWAY, {"version_id": version_id})]


class FetchTakenAwayError(Exception):
    """A version's source for a pushed dataset can't fetch by key, when the dataset's last definition could."""

    def __init__(self, dataset: str) -> None:
        super().__init__(taken_away(dataset))
        self.dataset = dataset
        self.fix = KEEP_FETCH


def refuse_taking_fetch_away(tx: Transaction, version_id: UUID) -> None:
    """Raises `FetchTakenAwayError` for the first pushed dataset the kept version takes `fetch` away from."""
    for dataset in fetch_taken_away(tx, version_id):
        raise FetchTakenAwayError(dataset)
