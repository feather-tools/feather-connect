"""The API's routes of deliveries and set-aside records, for `fcon deliveries` (#209, point 12b, design decisions 1, 2, 3 and 5).

Seeing: a route's deliveries and set-aside records, a page at a time, newest first, and one
delivery with its attempts and what may supersede it; for an operator. Acting: retry, skip and
supersede a delivery (`delivery.moves`), send a set-aside record again or dismiss it
(`delivery.acting`). Each move names the row version it read and carries the body's reason, which
the audit records keep under the token's user; skip, supersede and dismiss always need one. A
caller without the right is refused before the body is read. What is shown is what the pages show:
a slice's personal part hidden from one who may not see personal data, a record's own key shown.
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends
from starlette.requests import Request

from fcon_server.api import bodies
from fcon_server.api.bodies import Body, Calling, allowed, store_of
from fcon_server.api.environment import Environment, is_plain_text
from fcon_server.api.errors import bad_request
from fcon_server.dashboard.paging import Key, parse_key
from fcon_server.delivery import acting, browsing, moves
from fcon_server.delivery.acting import SetAsideRead
from fcon_server.delivery.browsing import Narrowed
from fcon_server.delivery.moves import DeliveryRead
from fcon_server.delivery.one_delivery import ShownDelivery, show_delivery
from fcon_server.route_views import DELIVERY_STATES, SET_ASIDE_STATES
from fcon_server.users.rights import Action

LONGEST_ROUTE_NAME = 300  # characters: a route's full name asked for is never longer
DELIVERY_VERSION = "the delivery's row_version, as fcon deliveries show gives it"
RECORD_VERSION = "the record's row_version, as fcon deliveries set-aside gives it"


def _route(name: str) -> str:
    """The route's full name from the address; 422 for one no route could have."""
    if not is_plain_text(name, LONGEST_ROUTE_NAME):
        raise bad_request(
            f"the route is not a route's full name: at most {LONGEST_ROUTE_NAME} characters, no control character",
            "Give the route's full name, as fcon status shows it.",
        )
    return name


def _narrowed(state: str | None, states: tuple[str, ...]) -> Narrowed:
    """A list narrowed to `state`; 422 for a state the list has not."""
    if state is not None and state not in states:
        raise bad_request(f"state is not one of {', '.join(states)}", "Give one of them, or leave it out.")
    return Narrowed(state)


def _before(text: str | None) -> Key | None:
    """Where a page starts, from an earlier page's `older`; 422 for a text that is not one."""
    key = parse_key(text)
    if text and key is None:
        raise bad_request("before is not a page's place", "Send the older an earlier page gave, or leave it out.")
    return key


def _older(key: Key | None) -> str | None:
    """Where the next page starts, as `before` takes it; None on the last page."""
    return None if key is None else key.text()


def _by(body: dict[str, object]) -> UUID:
    """The body's `by`: the id of the later delivery that supersedes; 422 for anything else."""
    try:
        return UUID(str(body.get("by")))
    except ValueError:
        raise bad_request(
            "by is not a delivery's id", "Send the later delivery's id, as fcon deliveries list gives it."
        ) from None


def _add_seeing(routes: APIRouter) -> None:
    """Adds the routes that list a route's deliveries and set-aside records and show one delivery."""

    @routes.get("/routes/{route}/deliveries")
    def route_deliveries(
        request: Request, caller: Calling, route: str, state: str | None = None, before: str | None = None
    ) -> dict[str, object]:
        """A page of the route's deliveries, newest first, in a state if asked; `older` is where the next starts."""
        page = browsing.route_deliveries(
            store_of(request), caller, _route(route), _narrowed(state, DELIVERY_STATES), _before(before)
        )
        return {"deliveries": page.deliveries, "older": _older(page.older)}

    @routes.get("/deliveries/{delivery_id}")
    def delivery(request: Request, caller: Calling, delivery_id: UUID) -> ShownDelivery:
        """A delivery: its route, slice, version, state and why, its counts and attempts, and what may supersede it."""
        return show_delivery(store_of(request), caller, delivery_id)

    @routes.get("/routes/{route}/set-aside")
    def set_aside(
        request: Request, caller: Calling, route: str, state: str | None = None, before: str | None = None
    ) -> dict[str, object]:
        """A page of the records set aside on the route, newest first, in a state if asked."""
        page = browsing.set_aside_page(
            store_of(request), caller, _route(route), _narrowed(state, SET_ASIDE_STATES), _before(before)
        )
        return {"records": page.records, "older": _older(page.older)}


def _add_delivery_moves(routes: APIRouter, environment: Environment) -> None:
    """Adds the routes that retry, skip and supersede a delivery."""

    @routes.post("/deliveries/{delivery_id}/retry")
    def retry(
        request: Request,
        caller: Calling,
        delivery_id: UUID,
        _: Annotated[None, Depends(allowed(Action.RETRY_TASKS))],
        body: Body,
    ) -> ShownDelivery:
        """Tries the failed delivery again, at the row version the body names, with its reason; gives it as it is now."""
        read = DeliveryRead(delivery_id, bodies.row_version(body, DELIVERY_VERSION))
        with_reason = bodies.with_reason(caller, body)
        moves.retry(store_of(request), with_reason, environment, read)
        return show_delivery(store_of(request), caller, delivery_id)

    @routes.post("/deliveries/{delivery_id}/skip")
    def skip(
        request: Request,
        caller: Calling,
        delivery_id: UUID,
        _: Annotated[None, Depends(allowed(Action.ACT_ON_DELIVERIES))],
        body: Body,
    ) -> dict[str, object]:
        """Skips the delivery at the row version the body names, saying the body's reason; gives it, and its catch-up."""
        read = DeliveryRead(delivery_id, bodies.row_version(body, DELIVERY_VERSION))
        made = moves.skip(store_of(request), bodies.with_reason(caller, body), read)
        return {"delivery": show_delivery(store_of(request), caller, delivery_id), "catch_up": made}

    @routes.post("/deliveries/{delivery_id}/supersede")
    def supersede(
        request: Request,
        caller: Calling,
        delivery_id: UUID,
        _: Annotated[None, Depends(allowed(Action.ACT_ON_DELIVERIES))],
        body: Body,
    ) -> ShownDelivery:
        """Supersedes the failed delivery by the body's `by`, at the row version it names, saying its reason."""
        read = DeliveryRead(delivery_id, bodies.row_version(body, DELIVERY_VERSION))
        moves.supersede(store_of(request), bodies.with_reason(caller, body), read, _by(body))
        return show_delivery(store_of(request), caller, delivery_id)


def _add_set_aside_moves(routes: APIRouter, environment: Environment) -> None:
    """Adds the routes that send a set-aside record again or dismiss it."""

    @routes.post("/routes/{route}/set-aside/{record_id}/send-again")
    def send_again(
        request: Request,
        caller: Calling,
        route: str,
        record_id: UUID,
        _: Annotated[None, Depends(allowed(Action.ACT_ON_SET_ASIDE))],
        body: Body,
    ) -> dict[str, str]:
        """Sends the open set-aside record again, at the row version the body names, with its reason where needed."""
        read = SetAsideRead(_route(route), record_id, bodies.row_version(body, RECORD_VERSION))
        acting.send_again(store_of(request), bodies.with_reason(caller, body), environment, read)
        return {"record": str(record_id), "state": "retrying"}

    @routes.post("/routes/{route}/set-aside/{record_id}/dismiss")
    def dismiss(
        request: Request,
        caller: Calling,
        route: str,
        record_id: UUID,
        _: Annotated[None, Depends(allowed(Action.ACT_ON_SET_ASIDE))],
        body: Body,
    ) -> dict[str, str]:
        """Dismisses the open set-aside record, at the row version the body names, saying the body's reason."""
        read = SetAsideRead(_route(route), record_id, bodies.row_version(body, RECORD_VERSION))
        acting.dismiss(store_of(request), bodies.with_reason(caller, body), read)
        return {"record": str(record_id), "state": "dismissed"}


def add_delivery_routes(routes: APIRouter, environment: Environment) -> None:
    """Adds the routes of deliveries and set-aside records to the API's routes, for the server's `environment`."""
    _add_seeing(routes)
    _add_delivery_moves(routes, environment)
    _add_set_aside_moves(routes, environment)
