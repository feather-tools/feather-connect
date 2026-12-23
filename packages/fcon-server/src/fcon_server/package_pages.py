"""The dashboard's Packages pages: the packages, a package's versions, and their actions (packages-flows-workers-pages).

The routes call the registry's services, which decide who may see and act, and audit each change
and refusal, as the API's do; build the view (`fcon_server.package_views`) and render its
template. An action that works is answered with a redirect (303) to the package's page; a refused
one with a page and the refusal's text: the package as it is now when someone else changed it
since it was read (409), the confirmation with what stops the switch (409) or that a reason is
needed (400), 403 for a role that may not, 404 for a package or version not published here.

An install is answered at once: after the answer is sent, the request waits for the worker and
finishes the install, as the API's route does before its answer (design decision 4), a few at a
time; the sweeper finishes one this leaves.
"""

import logging
from collections.abc import Callable
from threading import BoundedSemaphore
from typing import Annotated

from fastapi import APIRouter, Form, Request
from fastapi.responses import RedirectResponse, Response
from starlette.background import BackgroundTask
from starlette.exceptions import HTTPException

from fcon_server import package_views as views
from fcon_server.api.environment import NeedsAReasonError, require_a_reason
from fcon_server.dashboard.paging import Key, parse_key
from fcon_server.pages import not_allowed_page, render
from fcon_server.registry.install_refusals import VersionActionRefusedError
from fcon_server.registry.installing import InstallAsked, InstallShown, install, wait_for_install
from fcon_server.registry.package_versions import package_page
from fcon_server.registry.switch_preview import preview_switch
from fcon_server.registry.switching import SwitchRead, cancel_switch, list_packages, switch
from fcon_server.run_pages import (
    CHANGED_SINCE_READ,
    as_sentence,
    caller_of,
    environment_of,
    store_of,
    who_of,
    with_reason,
)
from fcon_server.run_views import BEFORE_FIELD, PACKAGES_PATH
from fcon_server.store.errors import ChangedBySomeoneElseError, NotFoundError, StoreError
from fcon_server.store.tables import PACKAGE_STATE
from fcon_server.store.transaction import Store
from fcon_server.users.rights import Action, Caller, NotAllowedError, require

PACKAGE_PATH = PACKAGES_PATH + "/{package}"
VERSION_PATH = PACKAGE_PATH + "/versions/{version}"

type _Refused = Callable[[str, int], Response]

logger = logging.getLogger("fcon.registry")

# How many installs asked for here are waited for at once, each on a thread of the server's: more
# are left to the sweeper, so that no number of presses takes the threads the pages are served on.
MOST_WAITED_FOR = 4
_waiting = BoundedSemaphore(MOST_WAITED_FOR)


def _finish_install(store: Store, caller: Caller, shown: InstallShown) -> None:
    """Waits for the worker and finishes the install, once its answer is sent; the sweeper finishes one this leaves."""
    if not _waiting.acquire(blocking=False):
        return
    try:
        wait_for_install(store, caller, shown)
    except StoreError:
        logger.warning(
            "tenant %s: the install of %s %s was not waited for: the database could not be read",
            caller.context.tenant_id,
            shown.package,
            shown.version,
            exc_info=True,
        )
    finally:
        _waiting.release()


def _packages_page(request: Request) -> Response:
    """The packages, as `fcon packages` lists them; for an operator or above (design decision 1)."""
    store, caller = store_of(request), caller_of(request)
    require(store, caller, Action.SEE_PACKAGE_VERSIONS)
    return render("packages.html", views.packages_view(who_of(request), list_packages(store, caller)), request=request)


def _package_page(request: Request, package: str, alert: str | None = None, status_code: int = 200) -> Response:
    """A package's page, at the page of versions the address asks, with a refusal's text if any."""
    before = parse_key(request.query_params.get(BEFORE_FIELD))
    page = package_page(store_of(request), caller_of(request), package, before)
    view = views.package_view(who_of(request), page, "" if before is None else before.text(), alert)
    return render("package.html", view, status_code, request=request)


def _switch_page(
    request: Request, package: str, version: str, alert: str | None = None, status_code: int = 200
) -> Response:
    """The confirmation of a switch, with a refusal's text if any."""
    preview = preview_switch(store_of(request), caller_of(request), package, version)
    # What stops the switch is listed on the page itself, so the refusal naming it is not said twice.
    view = views.switch_view(who_of(request), preview, None if preview.problems else alert)
    return render("package_switch.html", view, status_code, request=request)


def _shown(work: Callable[[], Response]) -> Response:
    """The page `work` gives; 403 for a role that may not see it, 404 for a package or version not published here."""
    try:
        return work()
    except NotAllowedError:
        return not_allowed_page()
    except NotFoundError:
        raise HTTPException(404) from None


def _act(
    request: Request, package: str, work: Callable[[], object], refused: _Refused, before: Key | None = None
) -> Response:
    """Runs one action on the package; answers a redirect to its page, at the versions older than `before`, or `refused(text, status)`."""

    def acted() -> Response:
        """The answer to the action, whatever came of it."""
        try:
            work()
        except ChangedBySomeoneElseError:
            return _package_page(request, package, CHANGED_SINCE_READ.format("package"), 409)
        except NeedsAReasonError as refusal:
            return refused(as_sentence(refusal), 400)
        except VersionActionRefusedError as refusal:
            if refusal.reason == "not-found":
                raise NotFoundError from None
            return refused(as_sentence(refusal), 409)
        return RedirectResponse(views.package_path(package, "" if before is None else before.text()), status_code=303)

    return _shown(acted)


def _switching(request: Request, package: str, reason: str) -> Caller:
    """The caller with the reason typed, once it may switch the package here; raises the refusal otherwise."""
    store, caller = store_of(request), with_reason(caller_of(request), reason)
    require(store, caller, Action.SWITCH_VERSIONS)
    require_a_reason(store, caller, environment_of(request), (PACKAGE_STATE, package))
    return caller


def router() -> APIRouter:
    """The routes of the Packages pages."""
    routes = APIRouter()

    @routes.get(PACKAGES_PATH)
    def packages_page(request: Request) -> Response:
        """Every package: its switched-on version and its switch in progress or failed."""
        return _shown(lambda: _packages_page(request))

    @routes.get(PACKAGE_PATH)
    def one_package_page(request: Request, package: str) -> Response:
        """A package: what is switched on, its switch, and its versions, newest first, paged as the address asks."""
        return _shown(lambda: _package_page(request, package))

    @routes.get(VERSION_PATH + "/switch")
    def confirm_page(request: Request, package: str, version: str) -> Response:
        """What switching to the version would change, to confirm; or what stops it."""
        return _shown(lambda: _switch_page(request, package, version))

    @routes.post(VERSION_PATH + "/install")
    def install_form(request: Request, package: str, version: str, before: Annotated[str, Form()] = "") -> Response:
        """Asks a worker to install the version; a second press while it is being installed asks nothing more."""
        store, caller = store_of(request), caller_of(request)

        def work() -> None:
            """Asks for the install, and leaves its finish to run once the answer is sent."""
            shown = install(store, caller, InstallAsked(package, version))
            finish.append(BackgroundTask(_finish_install, store, caller, shown))

        finish: list[BackgroundTask] = []
        answer = _act(
            request,
            package,
            work,
            lambda text, status: _package_page(request, package, text, status),
            parse_key(before),
        )
        answer.background = finish[0] if finish else None
        return answer

    @routes.post(VERSION_PATH + "/switch")
    def switch_form(
        request: Request,
        package: str,
        version: str,
        read_version: Annotated[int, Form(alias="version")],
        reason: Annotated[str, Form()] = "",
    ) -> Response:
        """Switches the package to the version, at the state its page read: a confirmed switch, or a failed one tried again."""
        return _act(
            request,
            package,
            lambda: switch(
                store_of(request), _switching(request, package, reason), package, version, read_version=read_version
            ),
            lambda text, status: _switch_page(request, package, version, text, status),
        )

    @routes.post(PACKAGE_PATH + "/cancel-switch")
    def cancel_form(
        request: Request,
        package: str,
        version: Annotated[int, Form()],
        target: Annotated[str, Form()],
        reason: Annotated[str, Form()] = "",
    ) -> Response:
        """Cancels the package's switch in progress or failed, at the state its page read."""
        return _act(
            request,
            package,
            lambda: cancel_switch(
                store_of(request), _switching(request, package, reason), package, read=SwitchRead(version, target)
            ),
            lambda text, status: _package_page(request, package, text, status),
        )

    return routes
