"""The simulator app (design decision 1): every running simulated system in one process.

Each system answers under `/systems/<name>/`, the control page is `/` and its API `/api/`. Every
answer carries the content policy; a request to another host name, and a change from another
site, are refused (guards.py). The
automatic timers stop with the app.
"""

from collections.abc import AsyncGenerator, Collection, Sequence
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from fcon_simulator import api, pages
from fcon_simulator.control import Control
from fcon_simulator.guards import BodyLimit, KnownHostsOnly, SafetyHeaders, SameSiteOnly
from fcon_simulator.state import DEFAULT_SEED, Clock, SystemState, utc_now
from fcon_simulator.store import Store
from fcon_simulator.system import SimulatedSystem, answer_refusals

TITLE = "Feather Connect simulator"
STATIC = Path(__file__).parent / "static"


def build_app(
    systems: Sequence[SimulatedSystem],
    *,
    seed: int = DEFAULT_SEED,
    clock: Clock = utc_now,
    hosts: Collection[str] = (),
    store: Store | None = None,
) -> FastAPI:
    """The app running `systems`, each from `seed`, with the control page and API.

    It answers at this machine's names (127.0.0.1, localhost, [::1]) and at `hosts`. With a
    `store`, each system's state is kept in it and taken up from it (design decision 3); the
    caller closes it.
    """
    states = {system.name: SystemState(system, seed=seed, clock=clock, store=store) for system in systems}
    control = Control(states)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
        """Start the timers of the systems the state file left in automatic mode; at the end, stop them all."""
        for state in control.systems():
            if state.mode == "automatic":
                control.timers.start(state)
        yield
        await control.timers.stop_all()

    app = FastAPI(title=TITLE, docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.state.control = control
    answer_refusals(app)

    @app.get("/readyz")
    async def readyz() -> dict[str, str]:
        """Ready: every system is in place once the app answers."""
        return {"status": "ready"}

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        """Running."""
        return {"status": "running"}

    app.include_router(api.routes(control))
    app.include_router(pages.routes(control))
    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    for state in control.systems():
        app.mount(f"/systems/{state.system.name}", state.system.app(state))
    app.add_middleware(SameSiteOnly)
    app.add_middleware(KnownHostsOnly, hosts=hosts)
    app.add_middleware(BodyLimit)
    app.add_middleware(SafetyHeaders)
    return app
