"""Checking how a package version's connectors sign in, when it is recorded (oauth2-tokens design decision 1; issue 88, A5; ADR 0057).

A connector bound from a connector package whose connection signs in with OAuth2, or offers an
operator a choice of sign-in, carries the declaration as names (`sign_in`), and its settings
schema marks each field it names `x-fcon-sign-in`. The definitions file was written by code that
is not trusted, so each declaration is checked again by the kit's rules (`fcon_sdk.kit.sign_in`,
`sign_in_choice`), and its marks against its names: a sign-in field left unmarked would be handed to the package's host.

One connection signs in one way, or offers one choice: two connectors of the version on one connection, or a connector
of another package in the code on it, that sign in differently, or one of them not at all, are
refused, comparing the declarations' canonical JSON. A version naming a connection takes the
tenant's sign-in lock till its transaction ends, so two packages naming one connection record one
after the other and the second sees the first. Called by `fcon_server.catalog.recording`.
"""

import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, cast

from fcon_sdk.errors import FlowCodeError
from fcon_sdk.kit.sign_in import SIGN_IN_MARK
from fcon_sdk.kit.sign_in_choice import sign_in_from_json
from fcon_server.catalog.definitions import PackageDefinitions
from fcon_server.store.transaction import Transaction

type Json = Mapping[str, Any]

SIGN_IN_LOCK_CLASS = 88  # the advisory lock class of a tenant's connections' sign-ins (issue 88); webhooks' is 58
_SIGN_IN_LOCK = "SELECT pg_advisory_xact_lock(%(lock_class)s, hashtext(%(tenant_id)s))"


class SignInDeclarationError(Exception):
    """A connector's sign-in breaks a rule of the kit: `code` names the rule, `fix` says what to do."""

    def __init__(self, name: str, refused: FlowCodeError) -> None:
        super().__init__(f"{name}: {refused.message}")
        self.code = refused.code
        self.fix = refused.fix


class SignInConflictError(Exception):
    """A connection signs in another way in another package in the code, or in the version itself (`sign-in-differs`)."""

    def __init__(self, connection: str, package: str) -> None:
        super().__init__(f"{connection} already signs in another way in {package}")
        self.code = "sign-in-differs"


@dataclass(frozen=True)
class _OtherUse:
    """A connector of another package's entry in the code on one of the version's connections, as the query reads it."""

    package: str
    connector: dict[str, Any]


# Every connector of the other packages' datasets and routes in the code that names one of the
# connections: a dataset's source, each of its table's rows' sources, a route's destination.
_OTHER_USES = """
    SELECT e.package, c.connector FROM fcon.catalog_entry e
    JOIN fcon.catalog_definition d
        ON d.tenant_id = e.tenant_id AND d.package_version_id = e.package_version_id AND d.entry_id = e.id
    CROSS JOIN LATERAL (
        SELECT d.definition -> 'source' AS connector
        UNION ALL SELECT d.definition -> 'destination'
        UNION ALL SELECT r -> 'source' FROM jsonb_array_elements(
            CASE jsonb_typeof(d.definition -> 'slices' -> 'rows')
                WHEN 'array' THEN d.definition -> 'slices' -> 'rows' ELSE '[]'::jsonb END
        ) AS r
    ) c
    WHERE e.tenant_id = %(tenant_id)s AND d.tenant_id = %(tenant_id)s AND e.is_in_code
        AND e.kind IN ('dataset', 'route') AND e.package <> %(package)s
        AND c.connector ->> 'connection' = ANY(%(connections)s)
    ORDER BY e.package, e.name
"""


def _canonical(sign_in: object) -> str | None:
    """A declaration's canonical JSON, keys sorted and no spaces, so two equal ones compare equal; None for no sign-in."""
    return None if sign_in is None else json.dumps(sign_in, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _connectors(body: Json) -> list[Json]:
    """The connectors a definition reaches its system through: its source or destination, and its table's rows' sources.

    The file is not trusted, so an item that is not an object is left out.
    """
    table = body.get("slices")
    rows = cast(Json, table).get("rows") if isinstance(table, Mapping) else None
    found: list[object] = [body.get("source"), body.get("destination")]
    if isinstance(rows, list):
        found += [cast(Json, row).get("source") for row in cast(list[object], rows) if isinstance(row, Mapping)]
    return [cast(Json, each) for each in found if isinstance(each, Mapping)]


def _checked(name: str, connector: Json) -> str | None:
    """The canonical JSON of the connector's sign-in, checked by the kit's rules and against its schema's marks.

    None when it signs in no way. Raises `SignInDeclarationError`.
    """
    spelled = connector.get("sign_in")
    if spelled is None:
        return None
    schema = cast(Json, connector.get("settings_schema") or {})
    try:
        sign_in = sign_in_from_json(spelled, name)
        sign_in.check_fields(schema, name)
    except FlowCodeError as err:
        raise SignInDeclarationError(name, err) from None
    properties = cast(Json, schema["properties"])  # read by `check_fields`, which found the sign-in's fields in it
    marked = frozenset(
        field
        for field, described in properties.items()
        if isinstance(described, Mapping) and cast(Json, described).get(SIGN_IN_MARK) is True
    )
    if marked != sign_in.named_fields():
        named = ", ".join(sorted(marked ^ sign_in.named_fields()))
        refused = FlowCodeError(
            "sign-in-field-not-marked",
            name,
            f"the settings schema marks the sign-in's fields wrongly: {named}",
            "Record definitions written by the kit, which marks each field the sign-in names.",
        )
        raise SignInDeclarationError(name, refused)
    return _canonical(sign_in.as_json())


def _declared(definitions: PackageDefinitions) -> dict[str, str | None]:
    """How each connection the version names signs in, by the canonical JSON of its sign-in (None for no sign-in).

    Raises `SignInDeclarationError`, and `SignInConflictError` for two connectors of the version
    that sign in to one connection differently.
    """
    declared: dict[str, str | None] = {}
    for definition in definitions.definitions:
        for connector in _connectors(definition.body):
            sign_in = _checked(definition.name, connector)
            connection = connector.get("connection")
            if not isinstance(connection, str):
                continue
            if declared.setdefault(connection, sign_in) != sign_in:
                raise SignInConflictError(connection, definitions.package)
    return declared


def refuse_bad_sign_ins(tx: Transaction, definitions: PackageDefinitions) -> None:
    """Refuses a version whose connector's sign-in breaks a rule, or signs in to a connection unlike another use of it.

    Raises `SignInDeclarationError` or `SignInConflictError`. Holds the tenant's sign-in lock till
    the transaction ends when the version names a connection.
    """
    declared = _declared(definitions)
    if not declared:
        return
    tx.execute(_SIGN_IN_LOCK, {"lock_class": SIGN_IN_LOCK_CLASS})
    params = {"package": definitions.package, "connections": sorted(declared)}
    for other in tx.fetch_all(_OtherUse, _OTHER_USES, params):
        connection = str(other.connector["connection"])
        if _canonical(other.connector.get("sign_in")) != declared[connection]:
            raise SignInConflictError(connection, other.package)
