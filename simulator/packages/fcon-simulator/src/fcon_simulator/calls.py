"""The call desk: what stands between a program and a simulated system's own routes (design decision 5).

ASGI middleware around one system's API. Before the system's route runs it applies the call faults
that are on (a slow call waits, a dropped call is cut off partway, a refused, failed or limited
call gets its scenario's answer instead); after, it keeps the call in the system's call log, with
the values of the request headers the system names in `call_headers`, and writes one line to the
`fcon_simulator.calls` logger, a call whose route failed as a 500. Calls to the control page and
API never pass through it.
"""

import asyncio
import logging
import time
from http import HTTPStatus

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from fcon_simulator.scenarios import DROPPED_CALL, SLOW_CALL
from fcon_simulator.state import MAX_HEADER_TEXT, Call, SystemState

logger = logging.getLogger("fcon_simulator.calls")

DROPPED_AFTER = b'{"items": ['  # what a dropped call sends before the connection is closed
DROPPED_LENGTH = b"1000"  # the length it promises, more than it sends


def answer_text(status: int) -> str:
    """How the call log names an answer by its status alone: "OK" for 2xx, else the status's phrase."""
    if 200 <= status < 300:
        return "OK"
    return HTTPStatus(status).phrase


def named_headers(scope: Scope, names: tuple[str, ...]) -> dict[str, str]:
    """The value of each request header `names` names, by that name: cut to MAX_HEADER_TEXT, "" when not sent."""
    sent = {name.decode("latin-1").lower(): value.decode("latin-1") for name, value in scope["headers"]}
    return {name: sent.get(name.lower(), "")[:MAX_HEADER_TEXT] for name in names}


class CallDesk:
    """Applies a system's call faults to each call to its own API, and logs the call."""

    def __init__(self, app: ASGIApp, state: SystemState) -> None:
        self.app = app
        self.state = state

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Answer one call (or pass a lifespan message on), then log it, even when the system's route fails."""
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        started = time.perf_counter()
        try:
            status, answer = await self._answer(scope, receive, send)
        except Exception:  # a plug-in's route failed: logged as the server error the app answers, then passed on
            failed = HTTPStatus.INTERNAL_SERVER_ERROR.value
            self._log(scope, started, failed, answer_text(failed))
            raise
        self._log(scope, started, status, answer)

    def _log(self, scope: Scope, started: float, status: int, answer: str) -> None:
        """Keep the call in the system's call log and write its one line to the calls logger."""
        milliseconds = round((time.perf_counter() - started) * 1000)
        headers = named_headers(scope, self.state.system.call_headers)
        call = Call(self.state.clock(), scope["method"], scope["path"], status, answer, milliseconds, headers)
        self.state.log_call(call)
        logger.info("simulator %s %s %s %d %dms", self.state.system.name, call.method, call.path, status, milliseconds)

    async def _answer(self, scope: Scope, receive: Receive, send: Send) -> tuple[int, str]:
        """Answer the call with the first call fault that hits it, or with the system's own route.

        Returns the status sent and the answer's text for the call log.
        """
        state = self.state
        slow = state.hits(SLOW_CALL)
        if slow:
            await asyncio.sleep(state.slow_seconds)
        if state.hits(DROPPED_CALL):
            await _drop(send)
            return 200, state.scenario(DROPPED_CALL).label
        for scenario in state.scenarios:
            answer = state.answer_for(scenario)
            if answer is not None and state.hits(scenario.name):
                response = answer()
                await response(scope, receive, send)
                return response.status_code, scenario.label
        status = await self._pass_on(scope, receive, send)
        return status, state.scenario(SLOW_CALL).label if slow else answer_text(status)

    async def _pass_on(self, scope: Scope, receive: Receive, send: Send) -> int:
        """Let the system's own route answer the call; returns the status it sent."""
        status = HTTPStatus.INTERNAL_SERVER_ERROR.value

        async def send_noting_status(message: Message) -> None:
            """Send the message, noting the status when it starts the answer."""
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)

        await self.app(scope, receive, send_noting_status)
        return status


async def _drop(send: Send) -> None:
    """Start an answer, send part of it, and stop: the server then closes the connection."""
    headers = [(b"content-type", b"application/json"), (b"content-length", DROPPED_LENGTH)]
    await send({"type": "http.response.start", "status": 200, "headers": headers})
    await send({"type": "http.response.body", "body": DROPPED_AFTER, "more_body": True})
