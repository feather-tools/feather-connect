"""The Users pages: the users, one added, a user and their role, rights and state (dashboard-pages, design decision 10).

The routes read and change through `fcon_server.users.managing` and `fcon_server.users.accounts`,
as `fcon users` does, which refuse anyone but an administrator, keep one active administrator, and
audit each change and refusal. A first password is typed twice, never put back, and works for one
sign-in; so does a password an administrator gives when one is lost, which also signs the person out
everywhere (the owner, 25-Dec-2026).
"""

from collections.abc import Callable
from typing import Annotated, Literal

from fastapi import APIRouter, Form, Request
from fastapi.responses import Response

from fcon_server import user_views as views
from fcon_server.administration_forms import (
    NameInAddress,
    RoleRefusedError,
    answer_form,
    asked_text,
    asks_to_add,
    clock_of,
    page_of,
    role_in,
    typed_text,
)
from fcon_server.pages import CHOICE_REFUSALS, render
from fcon_server.run_pages import caller_of, store_of, who_of
from fcon_server.run_views import AFTER_FIELD, USERS_PATH, address
from fcon_server.users.accounts import NameNotAllowedError, NameTakenError, NewUser, WeakPasswordError, add_user
from fcon_server.users.choosing import ChoiceProblem
from fcon_server.users.managing import (
    Grants,
    LastAdministratorError,
    disable_user,
    enable_user,
    reset_password,
    set_grants,
    set_role,
    show_user,
    users_page,
)
from fcon_server.users.rules import PasswordProblem, normal_name

USER_PATH = USERS_PATH + "/{name}"
NAME_RULE = "A name is 1 to 64 lowercase letters, digits and . _ - @ +; an email address works."


class _PasswordRefusedError(Exception):
    """A password typed for someone else breaks a rule, or was not typed the same twice."""

    def __init__(self, problem: PasswordProblem | ChoiceProblem) -> None:
        super().__init__(CHOICE_REFUSALS[problem])


class _NameRefusedError(Exception):
    """The name breaks the name rules."""

    def __init__(self) -> None:
        super().__init__(NAME_RULE)


_ADDING: dict[type[Exception], int] = {
    _PasswordRefusedError: 400,
    _NameRefusedError: 400,
    RoleRefusedError: 400,
    NameTakenError: 409,
}


def _users_page(
    request: Request, typed: views.TypedUser | None, alert: str | None = None, status_code: int = 200
) -> Response:
    """The page of users the address asks for, the form open with what was `typed`, a refusal's text if any."""
    after = asked_text(request, AFTER_FIELD)
    found = users_page(store_of(request), caller_of(request), after or None)
    view = views.users_view(who_of(request), found, after, typed, alert)
    return render("users.html", view, status_code, request=request)


def _user_page(request: Request, name: str, alert: str | None = None, status_code: int = 200) -> Response:
    """A user's page, with a refusal's text if any."""
    user = show_user(store_of(request), caller_of(request), name)
    changed = request.query_params.get(views.CHANGED_FIELD, "")
    return render("user.html", views.user_view(who_of(request), user, changed, alert), status_code, request=request)


def _add(request: Request, typed: views.TypedUser, password: str, again: str) -> None:
    """Adds the user typed, with the first password typed twice."""
    if password != again:
        raise _PasswordRefusedError(ChoiceProblem.DIFFERENT)
    new = NewUser(
        typed.name,
        password,
        role_in(typed.role),
        is_hold_approver=typed.may_decide_holds,
        is_personal_data_reader=typed.may_see_personal_data,
    )
    try:
        add_user(store_of(request), caller_of(request), new)
    except NameNotAllowedError:
        raise _NameRefusedError from None
    except WeakPasswordError as refused:
        raise _PasswordRefusedError(refused.problem) from None


def _reset(request: Request, name: str, typed: tuple[str, str], version: int) -> None:
    """Gives the user the password typed twice, for one sign-in, and signs them out everywhere."""
    password, again = typed
    if password != again:
        raise _PasswordRefusedError(ChoiceProblem.DIFFERENT)
    try:
        reset_password(store_of(request), clock_of(request), caller_of(request), name, password, version)
    except WeakPasswordError as refused:
        raise _PasswordRefusedError(refused.problem) from None


def _changed_path(name: str, changed: str) -> str:
    """The user's page, saying what was just changed."""
    return address(views.user_path(normal_name(name)), ((views.CHANGED_FIELD, changed),))


def _changed(request: Request, name: str, what: str, work: Callable[[], object]) -> Response:
    """Runs a change of the user; answers a redirect to their page, or the page with the refusal's text."""
    return answer_form(
        work,
        f"user {normal_name(name)}",
        _changed_path(name, what),
        lambda text, status: _user_page(request, name, text, status),
        {LastAdministratorError: 409, RoleRefusedError: 400, _PasswordRefusedError: 400},
    )


def router() -> APIRouter:
    """The routes of the Users pages."""
    routes = APIRouter()

    @routes.get(USERS_PATH)
    def users_list_page(request: Request) -> Response:
        """The users by name, and the form to add one when the address opens it."""
        return page_of(lambda: _users_page(request, views.TypedUser() if asks_to_add(request) else None))

    @routes.post(USERS_PATH)
    def add_form(  # noqa: PLR0913  # the form's six fields
        request: Request,
        role: Annotated[str, Form()] = "",
        name: Annotated[str, Form()] = "",
        password: Annotated[str, Form()] = "",
        password_again: Annotated[str, Form()] = "",
        holds: Annotated[str, Form()] = "",
        personal_data: Annotated[str, Form()] = "",
    ) -> Response:
        """Adds a user; a refused form comes back with what was typed, but the password."""
        typed = views.TypedUser(typed_text(name), role, bool(holds), bool(personal_data))
        return answer_form(
            lambda: _add(request, typed, password, password_again),
            "user",
            _changed_path(typed.name, views.ADDED),
            lambda text, status: _users_page(request, typed, text, status),
            _ADDING,
        )

    @routes.get(USER_PATH)
    def user_page(request: Request, name: NameInAddress) -> Response:
        """A user: their role, rights and state, each with the form that changes it."""
        return page_of(lambda: _user_page(request, name))

    @routes.post(USER_PATH + "/role")
    def role_form(
        request: Request, name: NameInAddress, version: Annotated[int, Form()], role: Annotated[str, Form()] = ""
    ) -> Response:
        """Gives the user another role."""
        return _changed(
            request, name, "role", lambda: set_role(store_of(request), caller_of(request), name, role_in(role), version)
        )

    @routes.post(USER_PATH + "/rights")
    def rights_form(
        request: Request,
        name: NameInAddress,
        right: Annotated[Literal["holds", "personal-data"], Form()],
        to: Annotated[Literal["yes", "no"], Form()],
        version: Annotated[int, Form()],
    ) -> Response:
        """Gives the user a right besides their role, or takes it back."""
        given = to == "yes"
        grants = Grants(may_decide_holds=given) if right == views.HOLDS else Grants(may_see_personal_data=given)
        return _changed(
            request, name, "rights", lambda: set_grants(store_of(request), caller_of(request), name, grants, version)
        )

    @routes.post(USER_PATH + "/state")
    def state_form(
        request: Request,
        name: NameInAddress,
        to: Annotated[Literal["active", "disabled"], Form()],
        version: Annotated[int, Form()],
    ) -> Response:
        """Disables the user, ending every session of theirs, or lets them sign in again."""
        store, caller = store_of(request), caller_of(request)
        if to == "active":
            return _changed(request, name, "state", lambda: enable_user(store, caller, name, version))
        return _changed(request, name, "state", lambda: disable_user(store, clock_of(request), caller, name, version))

    @routes.post(USER_PATH + "/password")
    def password_form(
        request: Request,
        name: NameInAddress,
        version: Annotated[int, Form()],
        password: Annotated[str, Form()] = "",
        password_again: Annotated[str, Form()] = "",
    ) -> Response:
        """Gives a user who lost their password one that works for one sign-in, and signs them out everywhere."""
        return _changed(request, name, "password", lambda: _reset(request, name, (password, password_again), version))

    return routes
