"""The `fcon data` commands of the delivery ledger: seeing a route's deliveries and acting on them (#36).

Seeing: `deliveries`, `follow`, `xref`, `set-aside` and `waiting`, as text or `--json`. Acting:
`retry`, `skip`, `supersede`, `replay`, `reverse`, `resend`, `dismiss`, and `xref --set`. Like
`fcon data read`, they act on the database directly, as `system:fcon-data` in the request's
tenant; a reason given goes on the audit records. Every refusal is a problem through the error
helper. `fcon data deliver` is fcon_cli.delivering.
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
from fcon_server.delivery import listing, operating, resending
from fcon_server.delivery.ledger import StateMoveError
from fcon_server.delivery.operating import OperationRefusedError
from fcon_server.store.context import Context
from fcon_server.store.errors import ChangedBySomeoneElseError
from fcon_server.store.ids import new_id
from fcon_server.store.transaction import Transaction
from fcon_server.users.tenant import request_tenant


def _context(reason: str | None = None) -> Context:
    """The command's context: `system:fcon-data` in the request's tenant, with the reason given."""
    return Context(tenant_id=request_tenant(), actor=ACTOR, request_id=f"cli-{new_id()}", reason=reason)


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


def _run[T](settings: DatabaseSettings, work: Callable[[Transaction], T], reason: str | None = None) -> T:
    """Runs `work` in a transaction; says each refusal of the ledger as a problem."""
    store = open_store(settings)
    try:
        with store.transaction(_context(reason)) as tx:
            return work(tx)
    except (OperationRefusedError, StateMoveError) as err:
        raise ProblemError(problems.move_refused(str(err))) from None
    except LookupError as err:
        raise ProblemError(problems.not_found(str(err))) from None
    except ChangedBySomeoneElseError:
        raise ProblemError(problems.move_refused("it changed meanwhile; run the command again")) from None


def _show(value: object, out: TextIO, *, as_json: bool, lines: Callable[[Any], list[str]]) -> None:
    """Prints the value as JSON, or as the lines given."""
    printable(out)
    if as_json:
        print(json.dumps(_plain(value), ensure_ascii=False, default=str), file=out)
        return
    for line in lines(value):
        print(line, file=out)


def an_id(text: str, what: str) -> UUID:
    """An id as typed; raises `ProblemError` when the text is not one."""
    try:
        return UUID(text)
    except ValueError:
        raise ProblemError(problems.not_found(f"{text} is not a {what}'s id")) from None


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


def show_xref(settings: DatabaseSettings, name: str, key: str, out: TextIO, *, as_json: bool) -> None:
    """`fcon data xref <route> <key>`: the destination's id of the key's record."""
    found = _run(settings, lambda tx: listing.cross_references(tx, name, key))
    if not found:
        raise ProblemError(problems.not_found(f"the route holds no cross-reference of {key}"))
    _show(found[0], out, as_json=as_json, lines=lambda each: [f"{each.key}  {each.dest_id}  {each.delivery_id}"])


def set_xref(settings: DatabaseSettings, where: tuple[str, str], dest_id: str, reason: str, out: TextIO) -> None:
    """`fcon data xref <route> <key> --set <id> --reason <text>`: corrects the destination's id of the key."""
    name, key = where
    _run(settings, lambda tx: resending.correct_cross_reference(tx, listing.route_id(tx, name), key, dest_id), reason)
    print(f"{key} on {name} now has the id {dest_id}", file=out)


def show_set_aside(settings: DatabaseSettings, name: str, out: TextIO, *, as_json: bool) -> None:
    """`fcon data set-aside <route>`: the records set aside on the route."""
    found = _run(settings, lambda tx: listing.set_aside(tx, name))
    _show(found, out, as_json=as_json, lines=lambda rows: [f"{r.id}  {r.key}  {r.state}  {r.reason}" for r in rows])


def show_waiting(settings: DatabaseSettings, name: str, out: TextIO, *, as_json: bool) -> None:
    """`fcon data waiting <route>`: the records waiting for approval or a parent."""
    found = _run(settings, lambda tx: listing.waiting(tx, name))
    _show(found, out, as_json=as_json, lines=lambda rows: [f"{r.id}  {r.key}  {r.waits_for}  {r.state}" for r in rows])


# -- acting -------------------------------------------------------------------------------


def retry(settings: DatabaseSettings, delivery: str, out: TextIO) -> None:
    """`fcon data retry <delivery>`: a failed delivery waits again."""
    delivery_id = an_id(delivery, "delivery")
    _run(settings, lambda tx: operating.retry(tx, delivery_id))
    print(f"delivery {delivery_id} waits again", file=out)


def skip(settings: DatabaseSettings, delivery: str, reason: str, out: TextIO) -> None:
    """`fcon data skip <delivery> --reason <text>`: skipped, and its catch-up made when it needs one."""
    delivery_id = an_id(delivery, "delivery")
    made = _run(settings, lambda tx: operating.skip(tx, delivery_id, reason), reason)
    print(f"delivery {delivery_id} skipped" + (f"; catch-up {made} made" if made else ""), file=out)


def supersede(settings: DatabaseSettings, delivery: str, by: str, out: TextIO) -> None:
    """`fcon data supersede <delivery> --by <delivery>`: a failed delivery superseded by a later one."""
    failed_id, by_id = an_id(delivery, "delivery"), an_id(by, "delivery")
    _run(settings, lambda tx: operating.supersede(tx, failed_id, by_id), f"superseded by {by_id}")
    print(f"delivery {failed_id} superseded by {by_id}", file=out)


def replay(settings: DatabaseSettings, delivery: str, reason: str, out: TextIO) -> None:
    """`fcon data replay <delivery> --reason <text>`: the delivery's version sent again."""
    delivery_id = an_id(delivery, "delivery")
    made = _run(settings, lambda tx: operating.replay(tx, delivery_id, reason), reason)
    print(f"replay {made} of delivery {delivery_id} made", file=out)


def reverse(settings: DatabaseSettings, delivery: str, reason: str, out: TextIO) -> None:
    """`fcon data reverse <delivery> --reason <text>`: an applied delivery is reversed by the next deliver."""
    delivery_id = an_id(delivery, "delivery")
    _run(settings, lambda tx: operating.reverse(tx, delivery_id, reason), reason)
    print(f"delivery {delivery_id} is to be reversed", file=out)


def resend(settings: DatabaseSettings, set_aside: str, out: TextIO) -> None:
    """`fcon data resend <set-aside record>`: the record sent again by the next deliver."""
    record_id = an_id(set_aside, "set-aside record")
    made = _run(settings, lambda tx: resending.resend(tx, record_id), "sent again")
    print(f"set-aside record {record_id} goes again in delivery {made}", file=out)


def dismiss(settings: DatabaseSettings, set_aside: str, reason: str, out: TextIO) -> None:
    """`fcon data dismiss <set-aside record> --reason <text>`: the record closed, saying why."""
    record_id = an_id(set_aside, "set-aside record")
    _run(settings, lambda tx: resending.dismiss(tx, record_id, reason), reason)
    print(f"set-aside record {record_id} dismissed", file=out)
