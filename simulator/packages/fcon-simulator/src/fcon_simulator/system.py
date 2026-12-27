"""A simulated system, as its module declares it (design decision 2).

Its name, its kinds of entry, its starting set, its own routes, its own failure scenarios, and the
description of its API (an OpenAPI document) the control page shows and serves.

`SimulatedSystem.app()` builds the system alone as an ASGI app, its routes behind the call desk,
with no control page: the simulator app mounts it under `/systems/<name>`, and a connector's own
tests can mount the same code in process.
"""

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from importlib.resources.abc import Traversable

from fastapi import APIRouter, FastAPI, Request
from fastapi.responses import JSONResponse

from fcon_simulator.calls import CallDesk
from fcon_simulator.entries import EntryKind, Refusal
from fcon_simulator.scenarios import Answer, Scenario
from fcon_simulator.state import SystemState

NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")  # a system's name is a segment of its address
# The control page's own tabs beside one per kind of entry (tabs.py): no kind may take their names.
PAGE_TABS = ("received", "sent", "flaky", "api")


@dataclass(frozen=True)
class SimulatedSystem:
    """One simulated system: what it holds, how a program reaches it, how it misbehaves.

    - `name`: its address segment (`/systems/<name>/`); `title`: what the control page shows.
    - `serves`: the kinds of entry it holds and serves; `receives`: the kinds a program sends it.
    - `routes(state)`: its own API, the calls a connector makes, written against its state.
    - `starting_set`: a JSON file, `{kind: [entry, ...]}`, that a reset brings back.
    - `scenarios`: failure scenarios of its own, beside the common ones.
    - `answers`: its own answer to a common scenario, by the scenario's name (its error format).
    - `call_headers`: request headers whose values its call log keeps and shows (`X-Fcon-Source`).
    - `sends_events`: whether it pushes events (`state.log_event`), so the page shows "Events sent";
      `hub_address`: where it pushes them, shown beside them (None: nowhere set).
    - `api_description`: its hand-written OpenAPI 3.1 document, a JSON file in its module, listing
      every call it answers: shown on the page and served at `/api/systems/<name>/openapi.json`.
    - `serves_deletions`: whether its reads of changes report deletions (`state.deletions`). Off,
      its state keeps no deleted entry; on, the newest MAX_ENTRIES of each kind (simulator-fixes,
      design decision 1).
    """

    name: str
    title: str
    serves: tuple[EntryKind, ...]
    routes: Callable[[SystemState], APIRouter]
    receives: tuple[EntryKind, ...] = ()
    starting_set: Traversable | None = None
    scenarios: tuple[Scenario, ...] = ()
    answers: Mapping[str, Answer] = field(default_factory=dict[str, Answer])
    call_headers: tuple[str, ...] = ()
    sends_events: bool = False
    hub_address: str | None = None
    api_description: Traversable | None = None
    serves_deletions: bool = False

    def __post_init__(self) -> None:
        """Refuse a name that cannot be an address segment, or kinds the page cannot tell apart: a mistake in its module.

        Each kind of entry is a tab of the page named by the kind, so no two kinds (served or
        received) share a name, and none takes the name of one of the page's own tabs.
        """
        if not NAME.fullmatch(self.name):
            raise ValueError(f"A simulated system's name is lower-case letters, digits and dashes, not {self.name!r}.")
        names = [kind.name for kind in (*self.serves, *self.receives)]
        clashing = sorted({name for name in names if names.count(name) > 1 or name in PAGE_TABS})
        if clashing:
            raise ValueError(
                f"{self.title}'s kinds of entry need names of their own, apart from {', '.join(PAGE_TABS)}: "
                f"{', '.join(clashing)} clashes."
            )

    def app(self, state: SystemState | None = None) -> FastAPI:
        """The system alone, as an ASGI app: its routes behind the call desk, on `state` or a new one."""
        state = SystemState(self) if state is None else state
        app = FastAPI(title=self.title, docs_url=None, redoc_url=None, openapi_url=None)
        app.include_router(self.routes(state))
        answer_refusals(app)
        app.add_middleware(CallDesk, state=state)
        return app


def answer_refusals(app: FastAPI) -> None:
    """Have `app` answer a Refusal with its status, and what is wrong as JSON `{"detail": ...}`."""

    @app.exception_handler(Refusal)
    async def refused(request: Request, refusal: Refusal) -> JSONResponse:
        """The refusal's answer."""
        return JSONResponse({"detail": str(refusal)}, status_code=refusal.status)
