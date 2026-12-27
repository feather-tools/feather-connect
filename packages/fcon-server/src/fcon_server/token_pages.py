"""The API tokens page: the tokens, one made and shown once, and one revoked (dashboard-pages, design decision 14).

The routes read and change through `fcon_server.users.tokens`, as `fcon tokens` does, which refuses
anyone but an administrator and audits each change. A new token is in the answer to the form that
made it, 200 and not a redirect, and nowhere else: the server keeps only its hash, and every page is
answered with `no-store`. Revoking is confirmed on a page of its own; it is one way, so it needs no
version of the token.
"""

from typing import Annotated

from fastapi import APIRouter, Form, Request
from fastapi.responses import RedirectResponse, Response

from fcon_server import token_views as views
from fcon_server.administration_forms import (
    NameInAddress,
    RoleRefusedError,
    answer_form,
    asked_text,
    asks_to_add,
    page_of,
    role_in,
    typed_text,
)
from fcon_server.pages import render
from fcon_server.run_pages import caller_of, store_of, who_of
from fcon_server.run_views import AFTER_FIELD, TOKENS_PATH, address
from fcon_server.users.accounts import ACTIVE
from fcon_server.users.managing import NoSuchUserError, list_users
from fcon_server.users.tokens import (
    REVOKED,
    ExpiryOutOfRangeError,
    MadeToken,
    NewToken,
    NoSuchTokenError,
    PublishingNeedsAnOperatorError,
    RoleNotAllowedError,
    TokenNameNotAllowedError,
    TokenNameTakenError,
    UserDisabledError,
    make_token,
    revoke_token,
    show_token,
    tokens_page,
)

REVOKE_PATH = TOKENS_PATH + "/{name}/revoke"
NAME_RULE = "A token's name is 1 to 64 lowercase letters, digits and . _ -, starting with a letter or digit."
DAYS_RULE = "Type for how many days it works, as a whole number."
_REFUSALS: dict[type[Exception], int] = {
    RoleRefusedError: 400,
    ExpiryOutOfRangeError: 400,
    RoleNotAllowedError: 400,
    PublishingNeedsAnOperatorError: 400,
    TokenNameTakenError: 409,
    UserDisabledError: 409,
}


class _FieldRefusedError(Exception):
    """A field of the form is not one a token can have; its text says the rule."""


def _tokens_page(request: Request, also: views.TokensShown, status_code: int = 200) -> Response:
    """The page of tokens after the name `also` gives, with what it shows besides."""
    found = tokens_page(store_of(request), caller_of(request), also.after or None)
    return render("tokens.html", views.tokens_view(who_of(request), found, also), status_code, request=request)


def _making(request: Request, typed: views.TypedToken) -> views.MakeTokenForm:
    """The form to make a token, with what was typed."""
    users = list_users(store_of(request), caller_of(request))
    return views.make_form(typed, [user.name for user in users if user.state == ACTIVE])


def _just_revoked(request: Request) -> str | None:
    """The name of the token the address says was just revoked, when it was."""
    try:
        token = show_token(store_of(request), caller_of(request), asked_text(request, views.REVOKED_FIELD))
    except NoSuchTokenError:
        return None
    return token.name if token.state == REVOKED else None


def _make(request: Request, typed: views.TypedToken) -> MadeToken:
    """Makes the token typed; raises a refusal whose text the page can say."""
    if not typed.days.strip().isascii() or not typed.days.strip().isdigit():
        raise _FieldRefusedError(DAYS_RULE)
    new = NewToken(
        typed.name,
        typed.user,
        role_in(typed.role),
        typed.may_see_personal_data,
        min(int(typed.days), 10_000),  # any more is refused alike
        typed.may_decide_holds,
        typed.may_only_publish,
    )
    try:
        return make_token(store_of(request), caller_of(request), new)
    except TokenNameNotAllowedError:
        raise _FieldRefusedError(NAME_RULE) from None
    except NoSuchUserError:
        raise _FieldRefusedError("Choose the person the token acts as.") from None


def _answer_make(request: Request, typed: views.TypedToken) -> Response:
    """Makes the token and answers with it, this once; or with the form open again and the refusal's text."""
    made: list[MadeToken] = []

    def refused(text: str, status: int) -> Response:
        """The page with the form open again."""
        return _tokens_page(request, views.TokensShown(making=_making(request, typed), alert=text), status)

    answer = answer_form(
        lambda: made.append(_make(request, typed)),
        "tokens",
        TOKENS_PATH,
        refused,
        _REFUSALS | {_FieldRefusedError: 400},
    )
    return _tokens_page(request, views.TokensShown(made=made[0])) if made else answer


def router() -> APIRouter:
    """The routes of the API tokens page."""
    routes = APIRouter()

    @routes.get(TOKENS_PATH)
    def tokens_list_page(request: Request) -> Response:
        """The tokens by name, and the form to make one when the address opens it."""

        def found() -> Response:
            """The page the address asks for."""
            making = _making(request, views.TypedToken()) if asks_to_add(request) else None
            after = asked_text(request, AFTER_FIELD)
            return _tokens_page(request, views.TokensShown(after, making, revoked=_just_revoked(request)))

        return page_of(found)

    @routes.post(TOKENS_PATH)
    def make_form(  # noqa: PLR0913  # the form's seven fields
        request: Request,
        role: Annotated[str, Form()] = "",
        name: Annotated[str, Form()] = "",
        days: Annotated[str, Form()] = "",
        user: Annotated[str, Form()] = "",
        personal_data: Annotated[str, Form()] = "",
        holds: Annotated[str, Form()] = "",
        publish: Annotated[str, Form()] = "",
    ) -> Response:
        """Makes a token; it is shown in this answer and never again."""
        typed = views.TypedToken(
            typed_text(name),
            typed_text(user),
            role,
            typed_text(days),
            bool(personal_data),
            bool(holds),
            bool(publish),
        )
        return _answer_make(request, typed)

    @routes.get(REVOKE_PATH)
    def confirm_page(request: Request, name: NameInAddress) -> Response:
        """What stops working when the token is revoked, to confirm."""

        def found() -> Response:
            """The confirmation of the token's revoke."""
            token = show_token(store_of(request), caller_of(request), name)
            return render("confirm.html", views.revoke_view(who_of(request), token), request=request)

        return page_of(found)

    @routes.post(REVOKE_PATH)
    def revoke_form(request: Request, name: NameInAddress) -> Response:
        """Revokes the token; one revoked already stays so."""

        def revoked() -> Response:
            """A redirect to the tokens, which say that it is revoked."""
            revoke_token(store_of(request), caller_of(request), name)
            return RedirectResponse(address(TOKENS_PATH, ((views.REVOKED_FIELD, name),)), status_code=303)

        return page_of(revoked)

    return routes
