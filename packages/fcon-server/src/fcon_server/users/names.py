"""Who an actor is, for a page (packages-flows-workers-pages): a user's name in place of `user:<id>`.

A row keeps who wrote it as an actor (`fcon_server.store.context`): `user:<id>`, `token:<id>` or
`system:<name>`. A page shows the user's display name, or name, and the token's name; any other
actor, and one no longer known, as it is kept.
"""

from collections.abc import Collection, Mapping
from dataclasses import dataclass

from fcon_server.store.transaction import Transaction


@dataclass(frozen=True)
class _Named:
    """An actor and the name it is shown by."""

    actor: str
    name: str


_NAMES = """
    SELECT 'user:' || id AS actor, coalesce(nullif(display_name, ''), name) AS name FROM fcon.user
    WHERE tenant_id = %(tenant_id)s AND 'user:' || id = ANY(%(actors)s::text[])
    UNION ALL
    SELECT 'token:' || id, 'token ' || name FROM fcon.api_token
    WHERE tenant_id = %(tenant_id)s AND 'token:' || id = ANY(%(actors)s::text[])
"""


def names_of(tx: Transaction, actors: Collection[str]) -> Mapping[str, str]:
    """Each of `actors` with the name a page shows it by."""
    found = tx.fetch_all(_Named, _NAMES, {"actors": sorted(set(actors))})
    return {actor: actor for actor in actors} | {row.actor: row.name for row in found}
