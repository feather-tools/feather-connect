"""What the Administration pages' routes share: the answer to a form, and the texts an address or a form gives.

A change goes through its service, which decides who may and audits it. One that works is answered
with a redirect (303); a refused one with a page and the refusal's text: the status its refusal is
listed with, 409 for a change someone else made since the page was read, 403 for a role that may
not, 404 for a user, a token or an index the tenant has not. These changes ask no reason, as the
commands that make them (`fcon users`, `fcon tokens`, `fcon registry`) ask none (design decision 8).
"""

from collections.abc import Callable, Mapping
from typing import Annotated, cast

from fastapi import Depends, Request
from fastapi.responses import RedirectResponse, Response
from starlette.exceptions import HTTPException

from fcon_server.api.environment import is_plain_text
from fcon_server.run_pages import CHANGED_SINCE_READ, as_sentence, plain
from fcon_server.setting_forms import Refused, shown
from fcon_server.store.clock import Clock
from fcon_server.store.errors import ChangedBySomeoneElseError, NotFoundError
from fcon_server.users.managing import NoSuchUserError
from fcon_server.users.rights import RetiredRoleError, Role, role_given
from fcon_server.users.tokens import NoSuchTokenError

ADD_FIELD, YES = "add", "yes"  # `?add=yes` opens a page's form to add
LONGEST_TEXT = 200  # characters of a name typed in an address or a form


def clock_of(request: Request) -> Clock:
    """The app's clock."""
    return cast(Clock, request.app.state.clock)


def asks_to_add(request: Request) -> bool:
    """Whether the address opens the form to add."""
    return request.query_params.get(ADD_FIELD) == YES


def asked_text(request: Request, field: str) -> str:
    """A text the address gives, or "" for none or one no name can be: too long, or with a control character."""
    text = request.query_params.get(field, "")
    return text if is_plain_text(text, LONGEST_TEXT) else ""


def typed_text(text: str) -> str:
    """A form's one-line text; answers 400 for one its own field can't send."""
    if not is_plain_text(text, LONGEST_TEXT):
        raise HTTPException(400)
    return text


def _name_in(name: str) -> str:
    """The name in an address, or "", which nobody has, for one no name can be."""
    return plain(name)


NameInAddress = Annotated[str, Depends(_name_in)]


class RoleRefusedError(Exception):
    """The role a form gives is not one, or is retired."""


def role_in(typed: str) -> Role:
    """The role a form gives; raises `RoleRefusedError` for one retired or that is none, which its own list can't send."""
    try:
        return role_given(typed)
    except RetiredRoleError as retired:
        raise RoleRefusedError(str(retired)) from None
    except ValueError:
        raise RoleRefusedError("choose one of the roles in the list") from None


def page_of(work: Callable[[], Response]) -> Response:
    """The page `work` gives; 403 for a role that may not see it, 404 for what the tenant has not."""

    def found() -> Response:
        """The page, or that there is none."""
        try:
            return work()
        except NoSuchUserError, NoSuchTokenError:
            raise NotFoundError from None

    return shown(found)


def answer_form(
    work: Callable[[], object], what: str, done: str, refused: Refused, refusals: Mapping[type[Exception], int]
) -> Response:
    """Runs a form's change of the `what`; answers a redirect to `done`, or `refused(text, status)`.

    `refusals` are the service's own, each with its status; its words are the text, made a sentence when they are not one.
    """

    def changed() -> Response:
        """The answer to the change, whatever came of it."""
        try:
            work()
        except ChangedBySomeoneElseError:
            return refused(CHANGED_SINCE_READ.format(what), 409)
        except tuple(refusals) as refusal:
            said = str(refusal)
            return refused(said if said.endswith(".") else as_sentence(refusal), refusals[type(refusal)])
        return RedirectResponse(done, status_code=303)

    return page_of(changed)
