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

A package file is published by a form with the file in it (publish-page-and-roles). The right is
checked before any of the file is read; the file is received by `fcon_server.uploads`, two at a
time, and published as `fcon publish` publishes one. A refused one is answered with the Packages
page, its form open; an install refused after the publish with the package's page.
"""

import logging
from collections.abc import Callable
from threading import BoundedSemaphore, Lock
from typing import Annotated, BinaryIO, cast

from fastapi import APIRouter, Form, Request
from fastapi.responses import RedirectResponse, Response
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException
from starlette.requests import ClientDisconnect

from fcon_server import package_views as views
from fcon_server.administration_forms import YES, asked_text, asks_to_add
from fcon_server.api.environment import NeedsAReasonError, require_a_reason
from fcon_server.api.errors import publish_status
from fcon_server.dashboard.paging import Key, parse_key
from fcon_server.pages import not_allowed_page, render
from fcon_server.registry.indexes import Fetching
from fcon_server.registry.install_refusals import VersionActionRefusedError
from fcon_server.registry.installing import InstallAsked, InstallShown, install, wait_for_install
from fcon_server.registry.limits import Limits, read_limits
from fcon_server.registry.package_versions import package_page
from fcon_server.registry.publishing import Published, Registry
from fcon_server.registry.publishing_files import publish_file, refuse_oversized
from fcon_server.registry.refusals import PublishRefusedError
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
from fcon_server.store.errors import AlreadyExistsError, ChangedBySomeoneElseError, NotFoundError, StoreError
from fcon_server.store.tables import PACKAGE_STATE
from fcon_server.store.transaction import Store
from fcon_server.uploads import UploadForm, UploadRefusedError, UploadTooLargeError
from fcon_server.users.rights import Action, Caller, NotAllowedError, require

PACKAGE_PATH = PACKAGES_PATH + "/{package}"
VERSION_PATH = PACKAGE_PATH + "/versions/{version}"

type _Refused = Callable[[str, int], Response]

logger = logging.getLogger("fcon.registry")

# How many installs asked for here are waited for at once, each on a thread of the server's: more
# are left to the sweeper, so that no number of presses takes the threads the pages are served on.
MOST_WAITED_FOR = 4
_waiting = BoundedSemaphore(MOST_WAITED_FOR)

# How many package files are received and published here at once, each up to the registry's cap on
# disk (publish-page-and-roles, design decision 3); one more is refused.
MOST_UPLOADS = 2
_uploading = BoundedSemaphore(MOST_UPLOADS)
# The files received are published one at a time, so a second press finds the first one's version
# published, not half written. A publish waits this long for the one before it.
_publishing = Lock()
PUBLISH_WITHIN_S = 900.0
INSTALL_FIELD = "install"
_OTHERS_UPLOADING = "Other files are being uploaded: try again in a few minutes."
_PUBLISHED_ELSEWHERE = "Another publish of this version was running at the same time: publish the file again."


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


def _ask_install(request: Request, package: str, version: str) -> BackgroundTask:
    """Asks for the version's install; gives its finish, to run once the answer is sent."""
    store, caller = store_of(request), caller_of(request)
    shown = install(store, caller, InstallAsked(package, version))
    return BackgroundTask(_finish_install, store, caller, shown)


def _packages_page(
    request: Request, publishing: views.PublishForm | None = None, alert: str | None = None, status_code: int = 200
) -> Response:
    """The packages, as `fcon packages` lists them; for an operator or above (design decision 1)."""
    store, caller = store_of(request), caller_of(request)
    require(store, caller, Action.SEE_PACKAGE_VERSIONS)
    view = views.packages_view(who_of(request), list_packages(store, caller), publishing, alert)
    return render("packages.html", view, status_code, request=request)


def _package_page(request: Request, package: str, alert: str | None = None, status_code: int = 200) -> Response:
    """A package's page, at the page of versions the address asks, with a refusal's text if any."""
    before = parse_key(request.query_params.get(BEFORE_FIELD))
    page = package_page(store_of(request), caller_of(request), package, before)
    asked = views.PackageAsked(
        "" if before is None else before.text(),
        alert,
        asked_text(request, views.PUBLISHED_FIELD),
        asked_text(request, views.ALREADY_FIELD),
    )
    view = views.package_view(who_of(request), page, asked)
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


# -- publishing a file -------------------------------------------------------------------------


def _limits(request: Request) -> Limits:
    """The registry's limits, a file's most bytes among them."""
    with store_of(request).transaction(caller_of(request).context) as tx:
        return read_limits(tx)


def _published_page(request: Request, published: Published, *, installs: bool) -> Response:
    """A redirect to the package's page, the install asked for first when `installs`; its refusal undoes nothing."""
    package, version = published.package, published.version
    answer = RedirectResponse(views.published_path(package, version, already=published.already), status_code=303)
    if installs:
        try:
            answer.background = _ask_install(request, package, version)
        except VersionActionRefusedError as refusal:
            why = f"{package} {version} is published, but not installed: {refusal.problem}. {refusal.fix}"
            return _package_page(request, package, why, 409)
    return answer


class _Publishing:
    """One press of Publish: the form as it arrives, and the page that answers it."""

    def __init__(self, request: Request, limits: Limits) -> None:
        self._request = request
        self._limits = limits
        self._form = UploadForm(request, limits.file_bytes)

    async def turned_away(self, answer: Callable[[], Response]) -> Response:
        """The `answer` to a file that is not taken, once what a browser still sends is thrown away; it ends the connection."""
        await self._form.throw_away()
        return _last(await run_in_threadpool(answer))

    async def run(self) -> Response:
        """Receives the file and publishes it; the file is gone when this ends, whatever happens."""
        try:
            file, size = await self._form.receive()
            return await run_in_threadpool(self._publish, file, size)
        except UploadTooLargeError as over:
            return _last(await run_in_threadpool(self._too_large, over.size))
        except UploadRefusedError as refusal:
            return _last(await run_in_threadpool(self.refused, str(refusal), refusal.status))
        except ClientDisconnect:
            logger.warning(
                "tenant %s: an upload of a package file was cut off: it can be published again",
                caller_of(self._request).context.tenant_id,
            )
            return Response(status_code=400)  # for nobody: the browser is gone
        finally:
            await self._form.close()

    def refused(self, text: str, status: int) -> Response:
        """The Packages page with its form open and why the file was refused, Install it now as it was."""
        form = views.publish_form(self._limits.file_bytes, installs=self._installs())
        return _shown(lambda: _packages_page(self._request, form, text, status))

    def _installs(self) -> bool:
        """Whether Install it now is ticked, as far as the form has arrived."""
        return self._form.field(INSTALL_FIELD) == YES

    def _registry_refused(self, refusal: PublishRefusedError) -> Response:
        """The page for a file the registry refused: the problem and the fix, with the status the API gives."""
        return self.refused(f"{as_sentence(refusal)} {refusal.fix}", publish_status(refusal))

    def _too_large(self, size: int) -> Response:
        """The page for a file of `size` bytes, over the registry's cap before it had all arrived."""
        request = self._request
        return self._registry_refused(refuse_oversized(store_of(request), caller_of(request), size, self._limits))

    def _publish(self, file: BinaryIO, size: int) -> Response:
        """Publishes the file received, once no other is being published, and answers what came of it."""
        if not _publishing.acquire(timeout=PUBLISH_WITHIN_S):
            return self.refused(_OTHERS_UPLOADING, 503)
        try:
            return self._publish_alone(file, size)
        finally:
            _publishing.release()

    def _publish_alone(self, file: BinaryIO, size: int) -> Response:
        """Publishes the file, and answers what came of it; `fcon publish` may still send the same one meanwhile."""
        request, state = self._request, self._request.app.state
        registry = Registry(
            store_of(request), environment_of(request).name, state.encryption_key, cast(Fetching, state.fetching)
        )
        try:
            published = publish_file(registry, caller_of(request), file, size)
        except PublishRefusedError as refusal:
            return self._registry_refused(refusal)
        except AlreadyExistsError, ChangedBySomeoneElseError:
            return self.refused(_PUBLISHED_ELSEWHERE, 409)
        return _published_page(request, published, installs=self._installs())


def _last(answer: Response) -> Response:
    """The answer, after which the connection is closed: part of the upload may not have been read."""
    answer.headers["connection"] = "close"
    return answer


async def _answer_upload(request: Request) -> Response:
    """Publishes the request's file, once its sender may and one of the places to upload is free."""
    publishing = _Publishing(request, await run_in_threadpool(_limits, request))
    try:
        await run_in_threadpool(require, store_of(request), caller_of(request), Action.PUBLISH)
    except NotAllowedError:
        return await publishing.turned_away(not_allowed_page)
    if not _uploading.acquire(blocking=False):
        return await publishing.turned_away(lambda: publishing.refused(_OTHERS_UPLOADING, 503))
    try:
        return await publishing.run()
    finally:
        _uploading.release()


def router() -> APIRouter:
    """The routes of the Packages pages."""
    routes = APIRouter()

    @routes.get(PACKAGES_PATH)
    def packages_page(request: Request) -> Response:
        """Every package: its switched-on version and its switch in progress or failed; and the form to publish, when asked."""

        def found() -> Response:
            """The page the address asks for."""
            is_open = asks_to_add(request)
            return _packages_page(request, views.publish_form(_limits(request).file_bytes) if is_open else None)

        return _shown(found)

    @routes.post(PACKAGES_PATH)
    async def publish_form(request: Request) -> Response:
        """Publishes the package file the form holds, and asks for its install when the form says so."""
        return await _answer_upload(request)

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
        finish: list[BackgroundTask] = []
        answer = _act(
            request,
            package,
            lambda: finish.append(_ask_install(request, package, version)),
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
