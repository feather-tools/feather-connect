"""A route's table transforms: one block's upserts shaped at once as an Arrow table (#49; design decision 3, `fcon_core`).

A table transform, `fn(table, ctx)`, gets the pieces the route's record transforms made of the
block's upserts, as one table in the host boundary's column encoding (`boundary.columns`), and
returns a table. Its rows go back to the source changes by the dataset's key column: the n-th row
of a key is that key's piece n. Deletes never reach it: a table cannot leave a delete out or
carry its last content. The in-memory engine and the package host both call it, between running
the record transforms and numbering the pieces (`core.route_pieces`). Never sends anything.
"""

# pyarrow ships no type information, so pyright cannot follow its calls; the tests check every way in and out.
# pyright: reportMissingTypeStubs=false, reportUnknownMemberType=false, reportUnknownVariableType=false
# pyright: reportUnknownArgumentType=false

from collections.abc import Mapping, Sequence
from dataclasses import replace
from typing import Any

import pyarrow as pa

from fcon_sdk.boundary.columns import column, value_of
from fcon_sdk.changes import Change
from fcon_sdk.connectors import Context
from fcon_sdk.declarations import Transform

type Made = list[tuple[Change, list[Change]]]  # each source change beside the pieces made of it so far


def _table_of(records: Sequence[Mapping[str, object]]) -> Any:
    """The records as one Arrow table, a column per field any of them has, in the order the fields first appear."""
    names = list(dict.fromkeys(name for record in records for name in record))
    columns = [column(name, [record.get(name) for record in records]) for name in names]
    return pa.Table.from_arrays([array for _, array in columns], schema=pa.schema([field for field, _ in columns]))


def _rows_of(table: Any) -> list[dict[str, Any]]:
    """The table's rows as records, each value as it went in (JSON text read back)."""
    fields = {field.name: field for field in table.schema}
    return [{name: value_of(fields[name], value) for name, value in row.items()} for row in table.to_pylist()]


def _checked(result: Any, key_field: str) -> Any:
    """`result` when it is a table with the key column; raises `TypeError` otherwise, a programming error."""
    if not isinstance(result, pa.Table):
        raise TypeError(f"a table transform returned {result!r}, not an Arrow table")
    if key_field not in result.column_names:
        raise TypeError(f"a table transform returned a table without {key_field}, the dataset's key")
    return result


def _rows_by_key(table: Any, key_field: str, keys: set[str]) -> dict[str, list[dict[str, Any]]]:
    """The table's rows grouped by their key as text, in order; raises `TypeError` for a key not in `keys`."""
    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in _rows_of(table):
        key = str(row[key_field])
        if key not in keys:
            raise TypeError(f"a table transform returned the key {key}, which the block did not have")
        grouped.setdefault(key, []).append(row)
    return grouped


def table_transformed(made: Made, transforms: Sequence[Transform], ctx: Context, key_field: str) -> Made:
    """`made` with each upsert's pieces replaced by the rows of its key, once the route's table transforms ran in order.

    `key_field` is the dataset's key. Deletes, and a block with no upsert piece, are returned
    untouched, and the transforms are not called. Raises `TypeError`, a programming error that
    fails the delivery, when a transform returns something other than a table, a table without
    the key column, or a key the block did not have.
    """
    upserts = [piece for change, pieces in made if change.op == "upsert" for piece in pieces]
    if not transforms or not upserts:
        return made
    table = _table_of([piece.record or {} for piece in upserts])
    for transform in transforms:
        table = _checked(transform(table, ctx), key_field)
    rows = _rows_by_key(table, key_field, {change.key for change, _ in made if change.op == "upsert"})
    return [
        (change, [replace(change, record=row) for row in rows.get(change.key, [])] if change.op == "upsert" else pieces)
        for change, pieces in made
    ]
