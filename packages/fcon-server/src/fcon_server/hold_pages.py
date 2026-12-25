"""The dashboard's Holds pages: the list, a hold, what a decision will do, and the decision (dashboard-pages, approvals).

Every route goes through a service that lets an approver only (`require_hold_approver`): anyone else is
answered 403, audited, whatever their role. A button leads to `/holds/{id}/confirm`, which changes
nothing; its forms post to `/holds/{id}/decide`, with the part by its names, the kinds it decides, the
reason and the hold's row version. A decision is answered with a redirect back to the hold (303); a
refused one with a page and why: 409 for a hold decided or changed since it was read, so a second press
decides nothing; 400 for a reason or a tick that is missing, or a part the hold does not have; 404 for
another tenant's hold, or none.
"""

from collections.abc import Callable
from dataclasses import replace
from typing import Annotated, cast
from uuid import UUID

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse, Response
from starlette.exceptions import HTTPException

from fcon_server import hold_views as views
from fcon_server.api.environment import NeedsAReasonError, is_plain_text, require_a_reason
from fcon_server.dashboard.hold_list import STATES, HoldsFilter, hold_key, holds_page
from fcon_server.dashboard.hold_review import BYS, Asked, By, review_hold
from fcon_server.delivery import deciding, hold_changes
from fcon_server.delivery.deciding import (
    DecisionNeedsReasonError,
    HoldDecidedError,
    MixedApprovalError,
    NoSuchHoldError,
    NotDecidedInPartError,
)
from fcon_server.delivery.holds import one_hold
from fcon_server.delivery.parts import BOTH, Kind, NothingOfItWaitsError, Part, group_of
from fcon_server.hold_views import Asking
from fcon_server.pages import no_approver_page, not_allowed_page, render
from fcon_server.run_pages import (
    CHANGED_SINCE_READ,
    as_sentence,
    caller_of,
    environment_of,
    now_of,
    store_of,
    who_of,
    with_reason,
)
from fcon_server.run_views import HOLDS_PATH, address
from fcon_server.store.errors import ChangedBySomeoneElseError
from fcon_server.store.tables import HOLD
from fcon_server.users.rights import GrantMissingError, NotAllowedError, require_hold_approver

HOLD_PATH = HOLDS_PATH + "/{hold_id}"
LONGEST_ROUTE = 500  # characters of a route's name in an address
MOST_KEYS = 2 * hold_changes.HOLD_PAGE  # a page's records, with room for one shown as it was
DECIDED_ALREADY = "The hold was decided already: here it is as it is now."
NOTHING_TICKED = "Tick at least one change first."
NOT_IN_IT = "Nothing of that waits in the hold: here it is as it is now."
DELETES_NOT_TICKED = "The delivery deletes records too and goes whole: tick the box to send it, or go back."


def _shown(work: Callable[[], Response]) -> Response:
    """The page `work` gives; 403 for one who is no approver, 404 for a hold the tenant has not."""
    try:
        return work()
    except GrantMissingError:
        return no_approver_page()
    except NotAllowedError:
        return not_allowed_page()
    except NoSuchHoldError:
        raise HTTPException(404) from None


def _id(hold_id: str) -> UUID:
    """The id in an address; one that is not an id answers not found."""
    try:
        return UUID(hold_id)
    except ValueError:
        raise HTTPException(404) from None


def _by(text: str) -> By:
    """How an address or a form groups the changes; by reason for one it can't be."""
    return text if text in BYS else "reason"


def _asked(request: Request) -> Asked:
    """How the address asks for a hold's page."""
    query = request.query_params
    only = query.get(views.ONLY_FIELD) or None
    return Asked(_by(query.get(views.BY_FIELD, "")), only, query.get(views.FROM_FIELD, ""))


def _hold_page(
    request: Request, hold_id: UUID, asked: Asked, alert: str | None = None, status_code: int = 200
) -> Response:
    """The hold's page as asked, with a refused decision's text and status if any."""
    review = review_hold(store_of(request), caller_of(request), hold_id, asked)
    done = request.query_params.get(views.DONE_FIELD, "")
    view = views.hold_view(who_of(request), review, now_of(request), alert, done)
    return render("hold.html", view, status_code, request=request)


def _confirm_page(
    request: Request, hold_id: UUID, asking: Asking, alert: str | None = None, status_code: int = 200
) -> Response:
    """What the decision asked for would do; changes nothing."""
    store, caller = store_of(request), caller_of(request)
    covered = deciding.covered(store, caller, hold_id, asking.part, asking.version)
    view = views.confirm_view(who_of(request), one_hold(store, caller, hold_id), asking, covered, alert)
    return render("hold_confirm.html", view, status_code, request=request)


def _asking(  # noqa: PLR0913  # the fields of a form that names a part of a hold
    version: Annotated[int, Form()],
    decision: Annotated[str, Form()] = "",
    by: Annotated[str, Form()] = "",
    rule: Annotated[str | None, Form()] = None,
    group: Annotated[str | None, Form()] = None,
    key: Annotated[list[str] | None, Form()] = None,
    approve_one: Annotated[str | None, Form()] = None,
    reject_one: Annotated[str | None, Form()] = None,
) -> Asking:
    """What a form asks to decide; 400 for a group or a decision that is none, or more keys than a page has.

    A record's own button names its key, whatever is ticked.
    """
    one = approve_one if approve_one is not None else reject_one
    if one is not None:
        key, decision = [one], views.REJECT if approve_one is None else views.APPROVE
    named = None if group is None else group_of(group)
    keys = frozenset(key or ())
    if decision not in (views.APPROVE, views.REJECT) or (group is not None and named is None) or len(keys) > MOST_KEYS:
        raise HTTPException(400)
    part = Part(rule or None, keys, named)
    return Asking(decision == views.APPROVE, part, version, _by(by))


type _Asking = Annotated[Asking, Depends(_asking)]


def _kinds(kinds: list[str] | None) -> frozenset[Kind] | None:
    """The kinds a form decides, None when it names none; 400 for one that is none."""
    named = frozenset(kinds or ())
    if not named <= BOTH:
        raise HTTPException(400)
    return cast(frozenset[Kind], named) or None


def _refused(request: Request, hold_id: UUID, asking: Asking, work: Callable[[], Response]) -> Response:
    """What `work` answers; or the hold as it is now, with why nothing was decided."""
    asked = Asked(_by(asking.by))
    try:
        return work()
    except ChangedBySomeoneElseError:
        return _hold_page(request, hold_id, asked, CHANGED_SINCE_READ.format("hold"), 409)
    except HoldDecidedError:
        return _hold_page(request, hold_id, asked, DECIDED_ALREADY, 409)
    except NothingOfItWaitsError, NotDecidedInPartError:
        return _hold_page(request, hold_id, asked, NOT_IN_IT, 400)


def _decide(request: Request, hold_id: UUID, asking: Asking, reason: str) -> Response:
    """Makes the decision, with the reason typed; the confirmation again when a reason or a tick is missing."""
    store = store_of(request)
    require_hold_approver(store, caller_of(request))
    caller = with_reason(caller_of(request), reason)
    try:
        require_a_reason(store, caller, environment_of(request), (HOLD, str(hold_id)))
        deciding.decide(
            store, caller, hold_id, asking.part, approve=asking.approve, reason=reason, row_version=asking.version
        )
    except (NeedsAReasonError, DecisionNeedsReasonError) as refusal:
        return _confirm_page(request, hold_id, _whole_kinds(asking), as_sentence(refusal), 400)
    except MixedApprovalError:
        return _confirm_page(request, hold_id, _whole_kinds(asking), DELETES_NOT_TICKED, 400)
    done = views.APPROVE if asking.approve else views.REJECT
    back = address(views.hold_path(hold_id), ((views.BY_FIELD, asking.by), (views.DONE_FIELD, done)))
    return RedirectResponse(back, status_code=303)


def _whole_kinds(asking: Asking) -> Asking:
    """What was asked for, of whichever kinds, so that the confirmation offers each again."""
    return replace(asking, part=replace(asking.part, kinds=None))


def router() -> APIRouter:
    """The routes of the Holds pages."""
    routes = APIRouter()

    @routes.get(HOLDS_PATH)
    def list_page(request: Request) -> Response:
        """The holds, those waiting first, narrowed and paged as the address asks."""
        query = request.query_params
        state = query.get(views.STATE_FIELD)
        route = query.get(views.ROUTE_FIELD, "")
        narrowed = HoldsFilter(
            route if route and is_plain_text(route, LONGEST_ROUTE) else None, state if state in STATES else None
        )
        after = hold_key(query.get(views.AFTER_FIELD))

        def shown() -> Response:
            """The page of holds."""
            page = holds_page(store_of(request), caller_of(request), narrowed, after)
            view = views.holds_view(
                who_of(request), page, now_of(request), narrowed, "" if after is None else after.text
            )
            return render("holds.html", view, request=request)

        return _shown(shown)

    @routes.get(HOLD_PATH)
    def hold_page(request: Request, hold_id: str) -> Response:
        """A hold: what would happen, in groups, the biggest change first."""
        return _shown(lambda: _hold_page(request, _id(hold_id), _asked(request)))

    @routes.post(HOLD_PATH + "/confirm")
    def confirm_page(request: Request, hold_id: str, asking: _Asking, what: Annotated[str, Form()] = "") -> Response:
        """What the decision asked for would do, with the forms that make it; changes nothing."""
        hold = _id(hold_id)
        if what == views.SELECTED and not asking.part.keys:
            return _shown(lambda: _hold_page(request, hold, Asked(_by(asking.by)), NOTHING_TICKED, 400))
        return _shown(lambda: _refused(request, hold, asking, lambda: _confirm_page(request, hold, asking)))

    @routes.post(HOLD_PATH + "/decide")
    def decide_form(
        request: Request,
        hold_id: str,
        asking: _Asking,
        reason: Annotated[str, Form()] = "",
        kinds: Annotated[list[str] | None, Form()] = None,
    ) -> Response:
        """Decides the part the form names, at the row version its page read."""
        hold, part = _id(hold_id), replace(asking.part, kinds=_kinds(kinds))
        decided = replace(asking, part=part)
        return _shown(lambda: _refused(request, hold, asking, lambda: _decide(request, hold, decided, reason)))

    return routes
