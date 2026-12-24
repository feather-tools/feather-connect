"""The Registry page: the package indexes libraries come from, and the registry's limits (dashboard-pages, issue 176).

The routes read and change through `fcon_server.registry.administration`, as `fcon registry` does,
which refuses anyone but an administrator and audits each change. A password typed is sealed and
never put back; an address that holds one is refused and not said again. Removing an index is
confirmed on a page of its own, which says when libraries then come from PyPI.
"""

from typing import Annotated, cast
from uuid import UUID

from fastapi import APIRouter, Form, Request
from fastapi.responses import Response
from starlette.exceptions import HTTPException

from fcon_server import registry_views as views
from fcon_server.administration_forms import answer_form, asks_to_add, page_of, typed_text
from fcon_server.connections.sealing import EncryptionKey
from fcon_server.pages import render
from fcon_server.registry.administration import (
    IndexAddressNotAllowedError,
    IndexListedAlreadyError,
    NewIndex,
    NoKeyForPasswordError,
    ShownIndex,
    add_index,
    remove_shown_index,
    set_limits,
    show_registry,
)
from fcon_server.run_pages import caller_of, id_in, store_of, who_of
from fcon_server.run_views import REGISTRY_PATH, address
from fcon_server.store.errors import NotFoundError

REMOVE_PATH = views.INDEXES_PATH + "/{index}/remove"


class _NumberRefusedError(Exception):
    """A limit typed is not a whole number a limit can be."""

    def __init__(self) -> None:
        super().__init__(f"Type a whole number from 1 to {views.MOST}.")


def _registry_page(request: Request, asked: views.RegistryAsked, status_code: int = 200) -> Response:
    """The registry as `asked`."""
    registry = show_registry(store_of(request), caller_of(request))
    view = views.registry_view(who_of(request), registry, asked)
    return render("registry.html", view, status_code, request=request)


def _index_of(request: Request, index: UUID) -> tuple[ShownIndex, bool]:
    """The index with the id `index`, and whether it is the only one; `NotFoundError` when it is not listed."""
    indexes = show_registry(store_of(request), caller_of(request)).indexes
    found = next((each for each in indexes if each.id == index), None)
    if found is None:
        raise NotFoundError
    return found, len(indexes) == 1


def _set_limit(request: Request, limit: views.Limit, value: str, version: int) -> None:
    """Sets the limit to the number typed, in its unit."""
    typed = value.strip()
    if not (typed.isascii() and typed.isdigit() and len(typed) <= len(str(views.MOST))):
        raise _NumberRefusedError
    number = int(typed)
    if not 1 <= number <= views.MOST:
        raise _NumberRefusedError
    set_limits(store_of(request), caller_of(request), limit.change(number), version)


def _remove(request: Request, index: UUID, version: int) -> None:
    """Takes the index off the list; one that is off already, as after a second press, stays so."""
    try:
        remove_shown_index(store_of(request), caller_of(request), index, version)
    except NotFoundError:
        return


def _changed_path(changed: str) -> str:
    """The page, saying what was just changed."""
    return address(REGISTRY_PATH, ((views.CHANGED_FIELD, changed),))


def router() -> APIRouter:
    """The routes of the Registry page."""
    routes = APIRouter()

    @routes.get(REGISTRY_PATH)
    def registry_page(request: Request) -> Response:
        """The indexes and the limits, with the form the address opens."""
        adding = views.AddIndexForm() if asks_to_add(request) else None
        query = request.query_params
        asked = views.RegistryAsked(adding, query.get(views.EDIT_FIELD, ""), changed=query.get(views.CHANGED_FIELD, ""))
        return page_of(lambda: _registry_page(request, asked))

    @routes.post(views.INDEXES_PATH)
    def add_index_form(
        request: Request,
        url: Annotated[str, Form()] = "",
        username: Annotated[str, Form()] = "",
        password: Annotated[str, Form()] = "",
    ) -> Response:
        """Adds an index after the others; a refused form comes back with the user name, never the password."""
        key = cast(EncryptionKey | None, request.app.state.encryption_key)
        new = NewIndex(url.strip(), typed_text(username).strip() or None, password or None)

        def refused(text: str, status: int) -> Response:
            """The page with the form open again; an address refused may hold a password, so it is left out."""
            kept = "" if status == 400 else new.url
            return _registry_page(
                request, views.RegistryAsked(views.AddIndexForm(kept, new.username or ""), alert=text), status
            )

        return answer_form(
            lambda: add_index(store_of(request), caller_of(request), new, key),
            "package index",
            _changed_path(views.ADDED),
            refused,
            {IndexAddressNotAllowedError: 400, IndexListedAlreadyError: 409, NoKeyForPasswordError: 409},
        )

    @routes.get(REMOVE_PATH)
    def confirm_remove_page(request: Request, index: str) -> Response:
        """What changes when the index is removed, to confirm."""

        def found() -> Response:
            """The confirmation of the index's removal."""
            shown, is_only = _index_of(request, id_in(index))
            return render("confirm.html", views.remove_view(who_of(request), shown, is_only=is_only), request=request)

        return page_of(found)

    @routes.post(REMOVE_PATH)
    def remove_form(request: Request, index: str, version: Annotated[int, Form()]) -> Response:
        """Removes the index at the version its page read."""
        return answer_form(
            lambda: _remove(request, id_in(index), version),
            "package index",
            _changed_path(views.REMOVED),
            lambda text, status: _registry_page(request, views.RegistryAsked(alert=text), status),
            {},
        )

    @routes.post(REGISTRY_PATH + "/limits/{limit}")
    def limit_form(
        request: Request, limit: str, version: Annotated[int, Form()], value: Annotated[str, Form()] = ""
    ) -> Response:
        """Sets one limit to the number typed."""
        if limit not in views.LIMITS:
            raise HTTPException(404)

        def refused(text: str, status: int) -> Response:
            """The page with the refusal's text; for a number refused, with the form open again and what was typed."""
            typed = typed_text(value)
            asked = (
                views.RegistryAsked(edit=limit, typed=typed, alert=text)
                if status == 400
                else views.RegistryAsked(alert=text)
            )
            return _registry_page(request, asked, status)

        return answer_form(
            lambda: _set_limit(request, views.LIMITS[limit], value, version),
            "registry's limits",
            _changed_path(limit),
            refused,
            {_NumberRefusedError: 400},
        )

    return routes
