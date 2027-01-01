"""The dashboard's Connections pages: the list, a connection's page, and its forms (connection-pages).

The routes call the connections service (`fcon_server.connections.viewing` and `.changing`),
which decides who may see and change (design decision 3), build the view
(`fcon_server.connection_views`) and render its template. A form's change that works is answered
with a redirect back to the connection's page, saying what changed; a refused one with the page
itself and the refusal's text: 409 when the value was changed since it was read, 400 for any
other refusal, 403 for a role that may not, 404 for a connection neither the
code nor an installed version names, holding no value (decision 1). A side's sign-in form, on a
connection whose operator chooses it, is saved whole or not at all (`connections.choosing`); a
refused one opens again with what was typed, except secrets, also when the side was changed since
it was read, its card then beside it as it is now (http-connector, design decision 3). The reason typed goes on the change's context, for its audit record. A secret's
value is passed to the service only: no answer holds it. Test connection queues a test for a
worker (run-actions, design decisions 3 and 4) and is answered with a redirect back to the page,
which shows "Testing…"; with no live worker to run it, with the page and the refusal (409).
"""

from collections.abc import Callable, Mapping
from typing import Annotated, cast

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse, Response
from starlette.exceptions import HTTPException

from fcon_server import connection_views as views
from fcon_server import side_views
from fcon_server.connections import changing, test_requests, viewing
from fcon_server.connections.changing import Changed, Target
from fcon_server.connections.choosing import SideChoice, choose_sign_in
from fcon_server.connections.named import SIDES
from fcon_server.connections.refusals import ChangedSinceReadError, ConnectionRefusedError, NoSuchConnectionError
from fcon_server.connections.sealing import EncryptionKey
from fcon_server.pages import not_allowed_page, render
from fcon_server.run_pages import as_sentence, caller_of, store_of, who_of, with_reason
from fcon_server.run_views import CONNECTIONS_PATH, address
from fcon_server.users.rights import Caller, NotAllowedError

CONNECTION_PATH = CONNECTIONS_PATH + "/{name}"


def _encryption_key(request: Request) -> EncryptionKey | None:
    """The app's key for connections' secrets, or None when the server has none."""
    return cast(EncryptionKey | None, request.app.state.encryption_key)


def _allow_http(request: Request) -> bool:
    """Whether a side may sign in over plain http: the server's development setting, FCON_SIGN_IN_ALLOW_HTTP."""
    return cast(bool, request.app.state.sign_in_allow_http)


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
        work(with_reason(caller_of(request), reason))
    except NotAllowedError:
        return not_allowed_page()
    except NoSuchConnectionError:
        raise HTTPException(404) from None
    except ChangedSinceReadError as refused:
        return _connection_page(request, target.connection, views.Asked(), as_sentence(refused), 409)
    except ConnectionRefusedError as refused:
        return _connection_page(request, target.connection, reopened, as_sentence(refused), 400)
    changed = address(views.connection_path(target.connection), ((views.CHANGED_FIELD, target.name),))
    return RedirectResponse(changed, status_code=303)


def _secret_change(request: Request, target: Target, change: str, value: str, reason: str) -> Response:
    """Sets the secret to `value`, or clears it when `change` says so, as `_change` runs a change."""
    if change == views.CLEAR_CHANGE:
        return _change(
            request,
            target,
            reason,
            views.Asked(),
            lambda caller: changing.clear_secret(store_of(request), caller, target),
        )
    return _change(
        request,
        target,
        reason,
        views.Asked(secret=target.name, version=target.seen_version, addresses=target.seen_addresses),
        lambda caller: changing.set_secret(store_of(request), caller, target, value, key=_encryption_key(request)),
    )


async def _typed_fields(request: Request) -> dict[str, str]:
    """Every field of a posted form by its name, for one whose fields its package names; 400 for a file or a NUL, which no field sends."""
    form = await request.form()
    fields = {name: value for name, value in form.items() if isinstance(value, str) and "\0" not in value}
    if len(fields) != len(form):
        raise HTTPException(400)
    return fields


def _side_choice(name: str, side: str, form: Mapping[str, str]) -> SideChoice:
    """The choice a side's form posts: its kind, that kind's fields alone, and the versions read; 400 for a version that is no number."""
    option = form.get(side_views.KIND_FIELD, "")
    values = {each.removeprefix(f"{option}."): value for each, value in form.items() if each.startswith(f"{option}.")}
    read = {
        each.removeprefix(side_views.VERSION_PREFIX): value
        for each, value in form.items()
        if each.startswith(side_views.VERSION_PREFIX)
    }
    if not all(value.isascii() and value.isdigit() and len(value) < 10 for value in read.values()):
        raise HTTPException(400)
    versions = {each: int(value) for each, value in read.items()}
    return SideChoice(name, side, option, form.get(side_views.ADDRESS_FIELD, "").strip(), values, versions)


def _refused_choice(
    request: Request, chosen: SideChoice, form: Mapping[str, str], refused: ConnectionRefusedError
) -> Response:
    """The page with the side's form open again on what was typed, the refusal in it: 409 when it was changed since read, else 400."""
    is_changed = isinstance(refused, ChangedSinceReadError)
    alert = f"{as_sentence(refused)} Nothing was saved."
    asked = side_views.SideAsked(
        side=chosen.side,
        typed=side_views.Typed(chosen.option, form),
        alert=side_views.changed_meanwhile(chosen.side) if is_changed else alert,
        is_changed=is_changed,
    )
    return _connection_page(request, chosen.connection, views.Asked(sign_in=asked), None, 409 if is_changed else 400)


def _choose(request: Request, chosen: SideChoice, form: Mapping[str, str]) -> Response:
    """Saves how a side signs in, as the caller with the reason typed; answers a redirect to the page, or the refusal's page."""
    caller = with_reason(caller_of(request), form.get(side_views.REASON_FIELD, ""))
    key, allow_http = _encryption_key(request), _allow_http(request)
    try:
        choose_sign_in(store_of(request), caller, chosen, key=key, allow_http=allow_http)
    except NotAllowedError:
        return not_allowed_page()
    except NoSuchConnectionError:
        raise HTTPException(404) from None
    except ConnectionRefusedError as refused:
        return _refused_choice(request, chosen, form, refused)
    saved = address(views.connection_path(chosen.connection), ((side_views.SAVED_FIELD, chosen.side),))
    return RedirectResponse(saved, status_code=303)


def _test(request: Request, name: str) -> Response:
    """Queues a test of the connection; answers a redirect to its page, or the page with the refusal."""
    try:
        test_requests.request_test(store_of(request), caller_of(request), name)
    except NotAllowedError:
        return not_allowed_page()
    except NoSuchConnectionError:
        raise HTTPException(404) from None
    except test_requests.NoLiveWorkerError as refused:
        return _connection_page(request, name, views.Asked(), as_sentence(refused), 409)
    return RedirectResponse(views.connection_path(name), status_code=303)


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
            saved=query.get(side_views.SAVED_FIELD, ""),
            sign_in=side_views.SideAsked(side=query.get(side_views.SIGN_IN_FIELD, "")),
        )
        return _connection_page(request, name, asked)

    @routes.post(CONNECTION_PATH + "/settings/{setting:path}")
    def setting_form(  # noqa: PLR0913  # the address's two names and the form's four fields
        request: Request,
        name: str,
        setting: str,
        version: Annotated[int, Form()],
        change: Annotated[str, Form()] = views.SET_CHANGE,
        value: Annotated[str, Form()] = "",
        reason: Annotated[str, Form()] = "",
    ) -> Response:
        """Sets the setting to the value typed, or clears the operator's value, at the version the page read."""
        target = Target(name, setting, version)
        if change == views.CLEAR_CHANGE:
            return _change(
                request,
                target,
                reason,
                views.Asked(),
                lambda caller: changing.clear_setting(
                    store_of(request), caller, target, allow_http=_allow_http(request)
                ),
            )
        return _change(
            request,
            target,
            reason,
            views.Asked(edit=setting, typed=value, version=version),
            lambda caller: changing.set_setting(
                store_of(request), caller, target, value, allow_http=_allow_http(request)
            ),
        )

    @routes.post(CONNECTION_PATH + "/sign-in/{side}")
    def sign_in_form(
        request: Request, name: str, side: str, form: Annotated[dict[str, str], Depends(_typed_fields)]
    ) -> Response:
        """Saves the side's kind of sign-in, its address and its values together, at the versions the page read."""
        if side not in SIDES:
            raise HTTPException(404)
        return _choose(request, _side_choice(name, side, form), form)

    @routes.post(CONNECTION_PATH + "/test")
    def test_form(request: Request, name: str) -> Response:
        """Asks a worker hosting a package that uses the connection to test it; a second press while one is open asks none."""
        return _test(request, name)

    @routes.post(CONNECTION_PATH + "/secrets/{secret:path}")
    def secret_form(  # noqa: PLR0913  # the address's two names and the form's five fields
        request: Request,
        name: str,
        secret: str,
        version: Annotated[int, Form()],
        addresses: Annotated[str, Form()] = "",
        change: Annotated[str, Form()] = views.SET_CHANGE,
        value: Annotated[str, Form()] = "",
        reason: Annotated[str, Form()] = "",
    ) -> Response:
        """Sets or replaces the secret, sealed under the server's key, or clears it, at the version the page read.

        Only the write side's client secret of a package whose write side takes the read side's
        client is cleared (`changing.clear_secret`). A sign-in secret is kept only for the `addresses`
        the form was opened with: one posted without them is refused as if they had changed (issue 159).
        """
        return _secret_change(request, Target(name, secret, version, addresses), change, value, reason)

    return routes
