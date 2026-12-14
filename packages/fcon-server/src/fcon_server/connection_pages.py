"""The dashboard's Connections pages: the list, a connection's page, and its forms (connection-pages).

The routes call the connections service (`fcon_server.connections.viewing` and `.changing`),
which decides who may see and change (design decision 3), build the view
(`fcon_server.connection_views`) and render its template. A form's change that works is answered
with a redirect back to the connection's page, saying what changed; a refused one with the page
itself and the refusal's text: 409 when the value was changed since it was read, 400 for any
other refusal, 403 for a role that may not, 404 for a connection the code does not name
(decision 1). The reason typed goes on the change's context, for its audit record. A secret's
value is passed to the service only: no answer holds it.
"""

from collections.abc import Callable
from dataclasses import replace
from typing import Annotated, cast

from fastapi import APIRouter, Form, Request
from fastapi.responses import RedirectResponse, Response
from starlette.exceptions import HTTPException

from fcon_server import connection_views as views
from fcon_server.connections import changing, viewing
from fcon_server.connections.changing import Changed, Target
from fcon_server.connections.refusals import ChangedSinceReadError, ConnectionRefusedError, NoSuchConnectionError
from fcon_server.connections.sealing import EncryptionKey
from fcon_server.pages import not_allowed_page, render
from fcon_server.run_pages import caller_of, store_of, who_of
from fcon_server.run_views import CONNECTIONS_PATH, address
from fcon_server.users.rights import Caller, NotAllowedError

CONNECTION_PATH = CONNECTIONS_PATH + "/{name}"


def _encryption_key(request: Request) -> EncryptionKey | None:
    """The app's key for connections' secrets, or None when the server has none."""
    return cast(EncryptionKey | None, request.app.state.encryption_key)


def _refusal_text(refused: Exception) -> str:
    """A refusal's own words, as a sentence."""
    text = str(refused)
    return f"{text[:1].upper()}{text[1:]}."


def _connection_page(
    request: Request, name: str, asked: views.Asked, refused: str | None = None, status_code: int = 200
) -> Response:
    """The connection's page as `asked`, with a refusal's text and status if any; 403 or 404 when it cannot be shown."""
    try:
        shown = viewing.show_connection(store_of(request), caller_of(request), name)
    except NotAllowedError:
        return not_allowed_page()
    except NoSuchConnectionError:
        raise HTTPException(404) from None
    view = views.connection_view(who_of(request), shown, asked, refused)
    return render("connection.html", view, status_code, request=request)


def _change(
    request: Request, target: Target, reason: str, reopened: views.Asked, work: Callable[[Caller], Changed]
) -> Response:
    """Runs one change as the caller, with the reason typed; answers a redirect to the page, or the page with the refusal.

    `reopened` is how the page opens again on a refusal other than "changed since read", which
    opens no form: the value in force is shown instead.
    """
    try:
        work(_with_reason(caller_of(request), reason))
    except NotAllowedError:
        return not_allowed_page()
    except NoSuchConnectionError:
        raise HTTPException(404) from None
    except ChangedSinceReadError as refused:
        return _connection_page(request, target.connection, views.Asked(), _refusal_text(refused), 409)
    except ConnectionRefusedError as refused:
        return _connection_page(request, target.connection, reopened, _refusal_text(refused), 400)
    changed = address(views.connection_path(target.connection), ((views.CHANGED_FIELD, target.name),))
    return RedirectResponse(changed, status_code=303)


def _with_reason(caller: Caller, reason: str) -> Caller:
    """The caller with the reason typed in its context, for the change's audit record."""
    return replace(caller, context=replace(caller.context, reason=reason))


def router() -> APIRouter:
    """The routes of the Connections pages."""
    routes = APIRouter()

    @routes.get(CONNECTIONS_PATH)
    def list_page(request: Request) -> Response:
        """Every connection the code names: what uses it, what is set, its last test."""
        try:
            shown = viewing.list_connections(store_of(request), caller_of(request))
        except NotAllowedError:
            return not_allowed_page()
        return render("connections.html", views.list_view(who_of(request), shown), request=request)

    @routes.get(CONNECTION_PATH)
    def connection_page(request: Request, name: str) -> Response:
        """A connection's values in force and their sources, with the form the address opens."""
        query = request.query_params
        asked = views.Asked(
            edit=query.get(views.EDIT_FIELD, ""),
            secret=query.get(views.SECRET_FIELD, ""),
            changed=query.get(views.CHANGED_FIELD, ""),
        )
        return _connection_page(request, name, asked)

    @routes.post(CONNECTION_PATH + "/settings/{setting}")
    def setting_form(  # noqa: PLR0913  # the address's two names and the form's four fields
        request: Request,
        name: str,
        setting: str,
        change: Annotated[str, Form()] = views.SET_CHANGE,
        value: Annotated[str, Form()] = "",
        reason: Annotated[str, Form()] = "",
        version: Annotated[int | None, Form()] = None,
    ) -> Response:
        """Sets the setting to the value typed, or clears the operator's value, at the version the page read."""
        target = Target(name, setting, version)
        if change == views.CLEAR_CHANGE:
            return _change(
                request,
                target,
                reason,
                views.Asked(),
                lambda caller: changing.clear_setting(store_of(request), caller, target),
            )
        return _change(
            request,
            target,
            reason,
            views.Asked(edit=setting, typed=value, version=version),
            lambda caller: changing.set_setting(store_of(request), caller, target, value),
        )

    @routes.post(CONNECTION_PATH + "/secrets/{secret}")
    def secret_form(  # noqa: PLR0913  # the address's two names and the form's three fields
        request: Request,
        name: str,
        secret: str,
        value: Annotated[str, Form()] = "",
        reason: Annotated[str, Form()] = "",
        version: Annotated[int | None, Form()] = None,
    ) -> Response:
        """Sets or replaces the secret, sealed under the server's key, at the version the page read."""
        target = Target(name, secret, version)
        return _change(
            request,
            target,
            reason,
            views.Asked(secret=secret, version=version),
            lambda caller: changing.set_secret(store_of(request), caller, target, value, key=_encryption_key(request)),
        )

    return routes
