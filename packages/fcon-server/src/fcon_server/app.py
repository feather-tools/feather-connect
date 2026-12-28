"""The server's web app: what a browser, a monitor, the host or a server command is answered."""

from collections.abc import AsyncGenerator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from starlette.types import ASGIApp

from fcon_server import (
    audit_pages,
    connection_pages,
    connector_pages,
    data_pages,
    delivery_pages,
    flow_pages,
    health,
    hold_pages,
    hooks,
    overview_pages,
    package_pages,
    pages,
    registry_pages,
    route_pages,
    run_pages,
    sync_pages,
    token_pages,
    user_pages,
    waits_pages,
    worker_pages,
)
from fcon_server.api import routes as api
from fcon_server.api.environment import Environment
from fcon_server.connections.sealing import EncryptionKey
from fcon_server.engine.leader import SCHEDULER, Leadership, server_name
from fcon_server.engine.scheduler_loop import SchedulerLoop
from fcon_server.gate import Gate
from fcon_server.middleware import HeadAsGet, SafetyHeaders
from fcon_server.proxies import RealAddress, TrustedProxies
from fcon_server.registry.indexes import Fetching, index_opener
from fcon_server.run_views import PACKAGES_PATH
from fcon_server.signing import SecretKeys
from fcon_server.store.clock import Clock, SystemClock
from fcon_server.store.context import Context
from fcon_server.store.ids import new_id
from fcon_server.store.pool import DEFAULT_SIZE, Pool, make_pool
from fcon_server.store.transaction import Store
from fcon_server.users.tenant import request_tenant

DEFAULT_ENVIRONMENT = "development"
_SYSTEM_CLOCK = SystemClock()


def create_app(  # noqa: PLR0913  # keyword-only settings with defaults: each caller names only the few that differ
    database_url: str,
    *,
    keys: SecretKeys,
    environment: str = DEFAULT_ENVIRONMENT,
    protected: bool = False,
    secure_cookies: bool = True,
    pool_size: int = DEFAULT_SIZE,
    prepare: bool = True,
    clock: Clock = _SYSTEM_CLOCK,
    trusted_proxies: TrustedProxies | None = None,
    on_untrusted_forwarding: Callable[[], None] = lambda: None,
    scheduler: bool = False,
    encryption_key: EncryptionKey | None = None,
    sign_in_allow_http: bool = False,
) -> ASGIApp:
    """The server's whole app, talking to the database at `database_url` (a libpq address).

    `secure_cookies` is False only for a server on its own machine alone, over
    plain http (design point 8). In a `protected` environment every change made
    through the API needs a reason (FCON_PROTECTED). Forwarded headers are believed only from
    `trusted_proxies`; with none, `on_untrusted_forwarding` is called on the
    first request that carries one. With `scheduler`, the server takes its turn at scheduling
    (`fcon server`). `encryption_key` (FCON_ENCRYPTION_KEY) seals the secrets set on the pages;
    without one, setting a secret is refused. `sign_in_allow_http` (FCON_SIGN_IN_ALLOW_HTTP), for
    development, lets a side whose operator chooses its sign-in take a plain http address.
    """
    app = build_app(
        database_url,
        keys=keys,
        environment=environment,
        protected=protected,
        secure_cookies=secure_cookies,
        pool_size=pool_size,
        prepare=prepare,
        clock=clock,
        scheduler=scheduler,
        encryption_key=encryption_key,
        sign_in_allow_http=sign_in_allow_http,
    )
    gate = Gate(
        app,
        store=app.state.store,
        clock=clock,
        new_id=new_id,
        open_paths=pages.OPEN_PATHS | {health.LIVENESS_PATH, health.READINESS_PATH},
        # the API checks its own token on every route, the receiver each webhook's signature
        open_prefixes=(*pages.OPEN_PREFIXES, api.PREFIX, hooks.PREFIX),
        sign_in_path=pages.SIGN_IN_PATH,
        error_page=pages.error_page,
        form_expired_page=pages.form_expired_page,
        form_too_large_page=pages.form_too_large_page,
        choose_password_path=pages.CHOOSE_PASSWORD_PATH,
        while_choosing=pages.WHILE_CHOOSING,
        signed_prefixes=(hooks.PREFIX,),  # a webhook carries no cookie: its signature is its check
        upload_paths=frozenset({PACKAGES_PATH}),  # a package file is published there
    )
    return with_middleware(RealAddress(gate, trusted_proxies, on_untrusted_forwarding))


def _lifespan(pool: Pool, scheduler: SchedulerLoop | None) -> Callable[[FastAPI], AbstractAsyncContextManager[None]]:
    """The app's lifespan: the store's pool opens when the server starts and closes when it stops; the scheduler with it."""

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncGenerator[None]:
        """Open the pool without waiting for the database, start the scheduler, and stop both when the server stops."""
        pool.open(wait=False)  # the database may come later: readiness says so
        if scheduler is not None:
            scheduler.start()
        try:
            yield
        finally:
            if scheduler is not None:
                scheduler.stop()
            pool.close()

    return lifespan


def build_app(  # noqa: PLR0913  # keyword-only settings with defaults: each caller names only the few that differ
    database_url: str,
    *,
    keys: SecretKeys,
    environment: str = DEFAULT_ENVIRONMENT,
    protected: bool = False,
    secure_cookies: bool = True,
    pool_size: int = DEFAULT_SIZE,
    prepare: bool = True,
    clock: Clock = _SYSTEM_CLOCK,
    scheduler: bool = False,
    encryption_key: EncryptionKey | None = None,
    sign_in_allow_http: bool = False,
) -> FastAPI:
    """The routes and their error pages, without the middleware around them.

    `app.state.store` is the store, on a pool open while the server runs;
    readiness keeps a connection of its own (design decision 3). With `scheduler`,
    `app.state.scheduler` is the scheduler's loop, running while the server runs; else None,
    so the app's tests start no thread (scheduler design decision 1). `app.state.encryption_key` is
    the key for connections' and package indexes' secrets, or None; `app.state.fetching` how the
    publish route asks package indexes; `app.state.environment` the environment the pages'
    actions need a reason in.
    """
    pool = make_pool(database_url, pool_size, prepare=prepare)
    store = Store(pool, clock, new_id)
    loop = _scheduler_loop(database_url, store, clock) if scheduler else None
    # No automatic trailing-slash redirect: FastAPI builds it as a full http://
    # address from what it saw, which behind an https proxy is the insecure one.
    # No API description pages: the API is described in docs/server-commands.md (design decision 2).
    app = FastAPI(
        redirect_slashes=False, docs_url=None, redoc_url=None, openapi_url=None, lifespan=_lifespan(pool, loop)
    )
    app.state.pool = pool
    app.state.clock = clock
    app.state.store = store
    app.state.scheduler = loop
    app.state.encryption_key = encryption_key
    app.state.sign_in_allow_http = sign_in_allow_http
    app.state.fetching = Fetching(index_opener())
    app.state.environment = Environment(environment, protected)
    app.state.site = pages.Site(keys=keys, environment=environment, secure_cookies=secure_cookies)
    app.include_router(health.router(database_url))
    app.include_router(pages.router())
    app.include_router(run_pages.router())
    app.include_router(run_pages.actions_router())
    app.include_router(connection_pages.router())
    app.include_router(connector_pages.router())
    app.include_router(package_pages.router())
    app.include_router(flow_pages.router())
    app.include_router(worker_pages.router())
    app.include_router(route_pages.router())
    app.include_router(route_pages.actions_router())
    app.include_router(waits_pages.router())
    app.include_router(delivery_pages.router())
    app.include_router(data_pages.router())
    app.include_router(sync_pages.router())
    app.include_router(user_pages.router())
    app.include_router(token_pages.router())
    app.include_router(audit_pages.router())
    app.include_router(registry_pages.router())
    app.include_router(overview_pages.router())
    app.include_router(hold_pages.router())
    app.include_router(api.router(app.state.environment))
    app.include_router(hooks.router())
    app.mount(pages.STATIC_PATH, StaticFiles(directory=pages.STATIC_DIRECTORY))
    pages.install_error_pages(app)
    return app


def _scheduler_loop(database_url: str, store: Store, clock: Clock) -> SchedulerLoop:
    """This server's scheduler: its leadership on a connection of its own, its starts through the app's store."""
    context = Context(tenant_id=request_tenant(), actor=SCHEDULER, request_id=f"scheduler-{new_id()}")
    return SchedulerLoop(store, Leadership(database_url, server_name(), clock), context)


def with_middleware(app: ASGIApp) -> ASGIApp:
    """What holds for every answer, errors included: HEAD, the safety headers."""
    return SafetyHeaders(HeadAsGet(app), cacheable_paths=frozenset({pages.STYLESHEET_PATH, pages.SCRIPT_PATH}))
