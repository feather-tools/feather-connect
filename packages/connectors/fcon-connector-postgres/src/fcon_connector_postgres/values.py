"""Values as the Postgres connector reads and writes them (connector-postgres, design 5).

`kept` gives a value read from Postgres as Feather Connect keeps it (`fcon_sdk.kit.tables.kept`): one
of another type (a UUID, an interval, bytes) as Postgres spells it. `written` gives a record's value
as a write's parameter. Pure rules: the reading and writing modules call them; they never connect.
"""

from psycopg.types.json import Jsonb

from fcon_sdk.kit import tables


def kept(value: object) -> object:
    """A value read from Postgres as Feather Connect keeps it; one of another type as its text."""
    return tables.kept(value, _spelled)


def _spelled(value: object) -> str:
    """The text of a value Feather Connect has no type for: bytes as Postgres spells a bytea."""
    return "\\x" + value.hex() if isinstance(value, bytes) else str(value)


def written(value: object) -> object:
    """A record's value as a parameter of a write: a JSON object or list as JSON, any other as it is."""
    if isinstance(value, dict | list):
        return Jsonb(value)
    return value
