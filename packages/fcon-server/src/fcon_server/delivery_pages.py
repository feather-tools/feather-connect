"""The dashboard's page of one delivery, and its Retry, Skip and Supersede (dashboard-pages, #174; #209).

It reads through `fcon_server.delivery.one_delivery` and retries the delivery's failed task as
`fcon retry` does (`fcon_server.api.runs`); Skip and Supersede go through
`fcon_server.delivery.moves`. Each decides who may, and takes the reason typed and the version the
page read. The answers are paged and narrowed as the address asks.
"""

from collections.abc import Callable
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Form, Request
from fastapi.responses import Response

from fcon_server import delivery_views as views
from fcon_server.api import runs as api_runs
from fcon_server.api.environment import is_plain_text
from fcon_server.delivery import moves
from fcon_server.delivery.moves import DeliveryRead
from fcon_server.delivery.one_delivery import AnswersWanted, delivery_answers, place_of, show_delivery
from fcon_server.pages import render
from fcon_server.route_views import delivery_path
from fcon_server.run_pages import act, caller_of, environment_of, id_in, store_of, who_of
from fcon_server.run_views import AFTER_FIELD, DELIVERIES_PATH
from fcon_server.setting_forms import shown
from fcon_server.store.errors import ChangedBySomeoneElseError
from fcon_server.store.transaction import Store
from fcon_server.users.rights import Caller

DELIVERY_PATH = DELIVERIES_PATH + "/{delivery_id}"
LONGEST_KEY = 200  # characters of a record's key a page looks for


def _asked(request: Request) -> views.AnswersAsked:
    """How the address asks for the answers; an unknown outcome, or a key no record can have, narrows nothing."""
    query = request.query_params
    outcome, key = query.get(views.OUTCOME_FIELD, ""), query.get(views.KEY_FIELD, "").strip()
    return views.AnswersAsked(
        outcome if outcome in views.OUTCOMES else None,
        key if is_plain_text(key, LONGEST_KEY) else "",
        query.get(AFTER_FIELD, ""),
    )


type _UndoMove = Callable[[Store, Caller, DeliveryRead], None]  # `moves.reverse_again` or `moves.give_up_reverse`


def _undo(request: Request, read: DeliveryRead, reason: str, move: _UndoMove) -> Response:
    """Moves the stuck undo of the delivery read as `move` does, saying why, and answers its page."""

    def work(caller: Caller) -> str:
        """Moves the undo and gives the delivery's page."""
        move(store_of(request), caller, read)
        return delivery_path(read.id)

    return act(request, reason, work, lambda text, status: _delivery_page(request, read.id, text, status), "delivery")


def _delivery_page(request: Request, delivery_id: UUID, alert: str | None = None, status_code: int = 200) -> Response:
    """The delivery with a page of its answers, with a refusal's text if any."""
    store, caller, asked = store_of(request), caller_of(request), _asked(request)
    delivery = show_delivery(store, caller, delivery_id)
    wanted = AnswersWanted(asked.outcome, asked.key or None, place_of(asked.after))
    page = delivery_answers(store, caller, delivery_id, wanted)
    view = views.delivery_view(who_of(request), delivery, page, asked, alert)
    return render("delivery.html", view, status_code, request=request)


def router() -> APIRouter:
    """The routes of a delivery's page and its Retry, Skip and Supersede."""
    routes = APIRouter()

    @routes.get(DELIVERY_PATH)
    def delivery_page(request: Request, delivery_id: str) -> Response:
        """A delivery: its counts, its attempts, what the destination answered and what was sent."""
        return shown(lambda: _delivery_page(request, id_in(delivery_id)))

    @routes.post(DELIVERY_PATH + "/retry")
    def retry_form(
        request: Request,
        delivery_id: str,
        task: Annotated[str, Form()],
        version: Annotated[int, Form()],
        reason: Annotated[str, Form()] = "",
    ) -> Response:
        """Requeues the failed delivery's task at the version its page read, and answers its page."""
        delivery, task_id = id_in(delivery_id), id_in(task)

        def work(caller: Caller) -> str:
            """Retries the task, while it is still the delivery's last, and gives the delivery's page."""
            last = show_delivery(store_of(request), caller, delivery).last_task
            if last is None or last.id != task_id:
                raise ChangedBySomeoneElseError
            api_runs.retry(store_of(request), caller, environment_of(request), task_id, version)
            return delivery_path(delivery)

        return act(
            request, reason, work, lambda text, status: _delivery_page(request, delivery, text, status), "delivery"
        )

    @routes.post(DELIVERY_PATH + "/skip")
    def skip_form(
        request: Request, delivery_id: str, version: Annotated[int, Form()], reason: Annotated[str, Form()] = ""
    ) -> Response:
        """Skips the delivery at the version its page read, saying why, and answers its page."""
        read = DeliveryRead(id_in(delivery_id), version)

        def work(caller: Caller) -> str:
            """Skips the delivery and gives its page."""
            moves.skip(store_of(request), caller, read)
            return delivery_path(read.id)

        return act(
            request, reason, work, lambda text, status: _delivery_page(request, read.id, text, status), "delivery"
        )

    @routes.post(DELIVERY_PATH + "/supersede")
    def supersede_form(
        request: Request,
        delivery_id: str,
        version: Annotated[int, Form()],
        by: Annotated[str, Form()],
        reason: Annotated[str, Form()] = "",
    ) -> Response:
        """Supersedes the delivery at the version its page read by the later one chosen, saying why, and answers its page."""
        read, by_id = DeliveryRead(id_in(delivery_id), version), id_in(by)

        def work(caller: Caller) -> str:
            """Supersedes the delivery and gives its page."""
            moves.supersede(store_of(request), caller, read, by_id)
            return delivery_path(read.id)

        return act(
            request, reason, work, lambda text, status: _delivery_page(request, read.id, text, status), "delivery"
        )

    _add_undo_routes(routes)
    return routes


def _add_undo_routes(routes: APIRouter) -> None:
    """Adds the forms that try a stuck undo again or give it up (#202 group 2 D)."""

    @routes.post(DELIVERY_PATH + "/undo-again")
    def undo_again_form(
        request: Request, delivery_id: str, version: Annotated[int, Form()], reason: Annotated[str, Form()] = ""
    ) -> Response:
        """Tries the stuck undo of the delivery again at the version its page read, saying why, and answers its page."""
        return _undo(request, DeliveryRead(id_in(delivery_id), version), reason, moves.reverse_again)

    @routes.post(DELIVERY_PATH + "/give-up-undo")
    def give_up_undo_form(
        request: Request, delivery_id: str, version: Annotated[int, Form()], reason: Annotated[str, Form()] = ""
    ) -> Response:
        """Gives up the stuck undo of the delivery at the version its page read, saying why, and answers its page."""
        return _undo(request, DeliveryRead(id_in(delivery_id), version), reason, moves.give_up_reverse)
