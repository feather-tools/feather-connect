"""SQL text put together safely: every name quoted, every value a parameter (connector-duckdb, Threats).

DuckDB's Python package has no way to compose SQL, so this does it: `filled` puts pieces into a
statement written in the code, and takes only pieces of the type `Sql`, which `quoted`, `table_name`
and `trusted` make. So a table's or column's name can't reach a statement unquoted. Pure text: never
connects.
"""

from collections.abc import Iterable
from typing import LiteralString, NewType

Sql = NewType("Sql", str)  # text that is safe to put into a statement


def quoted(name: str) -> Sql:
    """A column's, schema's or table's name as SQL, in double quotes, one inside it doubled."""
    return Sql('"' + name.replace('"', '""') + '"')


def table_name(name: str) -> Sql:
    """A table's name as SQL, each part quoted: `orders` or `reports.orders`."""
    return Sql(".".join(quoted(part) for part in name.split(".")))


def trusted(text: str) -> Sql:
    """SQL that is not a name: a column's type as DuckDB itself spells it, or a query the flow's code gives."""
    return Sql(text)


def filled(statement: LiteralString, **pieces: Sql) -> Sql:
    """The statement with each `{piece}` put in."""
    return Sql(statement.format(**pieces))


def listed(pieces: Iterable[Sql]) -> Sql:
    """The pieces with a comma between them."""
    return Sql(", ".join(pieces))
