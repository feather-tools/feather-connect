"""The read-only `fcon data` commands of the delivery ledger: what a developer sees of a route's deliveries (#36).

`deliveries`, `follow`, `set-aside` and `waiting`, as text or `--json` (one object each, a list under its name). Like `fcon data read`, they
read the database directly, as `system:fcon-data` in the request's tenant; they change nothing.
Every move of a delivery or a set-aside record, and correcting a record's id at the destination,
is the server's, audited under the person or token who asked: the dashboard, and
`fcon deliveries` (fcon_cli.server_deliveries; #209). Only workers deliver. A route the catalog
has not is a problem through the error helper.
"""

import json
from collections.abc import Callable
from dataclasses import asdict, is_dataclass
from datetime import datetime
from typing import Any, TextIO, cast
from uuid import UUID

from fcon_cli import problems
from fcon_cli.data import ACTOR, printable
from fcon_cli.problems import ProblemError
from fcon_cli.services import open_store
from fcon_cli.settings import DatabaseSettings
from fcon_server.delivery import listing
from fcon_server.store.context import Context
from fcon_server.store.ids import new_id
from fcon_server.store.transaction import Transaction
from fcon_server.users.tenant import request_tenant


def _context() -> Context:
    """The command's context: `system:fcon-data` in the request's tenant."""
    return Context(tenant_id=request_tenant(), actor=ACTOR, request_id=f"cli-{new_id()}")


def _plain(value: object) -> object:
    """A value as JSON shows it: a dataclass as its fields, an id or a time as its text."""
    if is_dataclass(value) and not isinstance(value, type):
        return {name: _plain(each) for name, each in asdict(value).items()}
    if isinstance(value, dict):
        return {str(name): _plain(each) for name, each in cast(dict[object, object], value).items()}
    if isinstance(value, (list, tuple)):
        return [_plain(each) for each in cast(list[object], value)]
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    return value


def _run[T](settings: DatabaseSettings, work: Callable[[Transaction], T]) -> T:
    """Runs `work` in a transaction; says a route the catalog has not as a problem."""
    store = open_store(settings)
    try:
        with store.transaction(_context()) as tx:
            return work(tx)
    except LookupError as err:
        raise ProblemError(problems.not_found(str(err))) from None


def _show(value: object, out: TextIO, *, as_json: bool, lines: Callable[[Any], list[str]], named: str = "") -> None:
    """Prints the value as one JSON object, a list under the field `named`, or as the lines given."""
    printable(out)
    if as_json:
        plain = _plain(value)
        print(json.dumps({named: plain} if named else plain, ensure_ascii=False, default=str), file=out)
        return
    for line in lines(value):
        print(line, file=out)


# -- seeing -----------------------------------------------------------------------------


def _delivery_lines(found: listing.RouteDeliveries) -> list[str]:
    """A route's deliveries, a line each."""
    return [
        f"{each.id}  {each.slice}  commit {each.commit_number}  {each.kind}  {each.state}"
        + (f"  ({each.reason})" if each.reason else "")
        + "".join(f"  {rule}: {count} matched" for rule, count in sorted(each.matched_by_rule.items()))
        for each in found.deliveries
    ]


def show_deliveries(settings: DatabaseSettings, name: str, out: TextIO, *, as_json: bool) -> None:
    """`fcon data deliveries <route>`: the route's starts and deliveries."""
    found = _run(settings, lambda tx: listing.deliveries(tx, name))
    _show(found, out, as_json=as_json, lines=_delivery_lines)


def follow(settings: DatabaseSettings, name: str, key: str, out: TextIO, *, as_json: bool) -> None:
    """`fcon data follow <key> --route <route>`: the record as received, sent and answered."""
    found = _run(settings, lambda tx: listing.follow(tx, name, key, may_see_personal_data=True))
    _show(found, out, as_json=as_json, lines=lambda each: [json.dumps(_plain(each), ensure_ascii=False, default=str)])


def show_set_aside(settings: DatabaseSettings, name: str, out: TextIO, *, as_json: bool) -> None:
    """`fcon data set-aside <route>`: the records set aside on the route."""
    found = _run(settings, lambda tx: listing.set_aside(tx, name))
    _show(
        found,
        out,
        as_json=as_json,
        lines=lambda rows: [f"{r.id}  {r.key}  {r.state}  {r.reason}" for r in rows],
        named="set_aside",
    )


def show_waiting(settings: DatabaseSettings, name: str, out: TextIO, *, as_json: bool) -> None:
    """`fcon data waiting <route>`: the records waiting for approval or a parent."""
    found = _run(settings, lambda tx: listing.waiting(tx, name))
    _show(
        found,
        out,
        as_json=as_json,
        lines=lambda rows: [f"{r.id}  {r.key}  {r.waits_for}  {r.state}" for r in rows],
        named="waiting",
    )
