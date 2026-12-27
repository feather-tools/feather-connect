"""A budgeted task's calls: the shared web client's block of calls, and the host asking its supervisor for more (call-budgets, design decision 6).

The web client is given a calls asker only for a task whose frame names a budget. It keeps the
calls left in its block until they end, by its own steady clock less a margin; a call costing
more than it has left asks for a block, and a wait or a never is raised in the call as an error
package code cannot catch. The asker speaks `calls` frames over the host's wire.
"""

import copy
import io
import threading
import time
from collections.abc import Iterator
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import cast

import pytest

from fcon_sdk.boundary.context import Wire, ask_calls
from fcon_sdk.boundary.frames import ProtocolError, read_frame, write_frame
from fcon_sdk.boundary.web import Ask, BudgetNeverFits, BudgetStop, BudgetWait, CallMeter, Grant, WebClient
from fcon_sdk.changes import Fail
from fcon_sdk.values import JsonValue

MIDNIGHT = datetime(2026, 12, 22, tzinfo=UTC)
ASK = Ask(50, cost=1, calls=0)


class _Ok(BaseHTTPRequestHandler):
    """Answers every call 200, but `/moved`, which redirects to `/orders`, and counts them."""

    def do_GET(self) -> None:  # noqa: V105  # http.server calls it
        cast(_Api, self.server).answered += 1
        if self.path == "/moved":
            self.send_response(302)
            self.send_header("Location", "/orders")
        else:
            self.send_response(200)
        self.end_headers()

    def log_message(self, format: str, *args: object) -> None:  # the base class's name
        """Keeps the test's output quiet."""


class _Api(ThreadingHTTPServer):
    """A web API that counts the calls it answered."""

    answered: int = 0


@pytest.fixture(scope="module")
def api_server() -> Iterator[_Api]:
    server = _Api(("127.0.0.1", 0), _Ok)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture
def api(api_server: _Api) -> _Api:
    api_server.answered = 0
    return api_server


def url(api: _Api) -> str:
    return f"http://127.0.0.1:{api.server_address[1]}/orders"


class Supervisor:
    """A calls asker that grants what it is told to, and keeps each ask."""

    def __init__(self, *answers: Grant | BudgetStop) -> None:
        self.answers = list(answers)
        self.asked: list[Ask] = []

    def __call__(self, ask: Ask) -> Grant:
        self.asked.append(ask)
        answer = self.answers.pop(0)
        if isinstance(answer, BudgetStop):
            raise answer
        return answer


class SteadyClock:
    """A steady clock the test moves by hand, in place of `time.monotonic`."""

    def __init__(self) -> None:
        self.now = 1_000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def steady(monkeypatch: pytest.MonkeyPatch) -> SteadyClock:
    clock = SteadyClock()
    monkeypatch.setattr("fcon_sdk.boundary.web.monotonic", clock)
    return clock


class TestTheBlockOfCalls:
    def test_the_first_call_asks_for_a_block_and_the_calls_left_in_it_ask_nothing(
        self, api: _Api, steady: SteadyClock
    ) -> None:
        supervisor = Supervisor(Grant(50, 10.0), Grant(50, 10.0))
        meter = CallMeter()
        client = WebClient(asker=supervisor, meter=meter)

        for _ in range(51):
            client.request("GET", url(api))

        assert supervisor.asked == [Ask(50, cost=1, calls=0), Ask(50, cost=1, calls=50)]
        assert (meter.take(), api.answered) == (1, 51)

    def test_a_call_costing_more_than_a_block_asks_for_its_cost(self, api: _Api, steady: SteadyClock) -> None:
        supervisor = Supervisor(Grant(80, 10.0))

        WebClient(asker=supervisor).request("GET", url(api), cost=80)

        assert supervisor.asked == [Ask(80, cost=80, calls=0)]

    def test_a_call_costing_more_than_what_is_left_asks_again_and_drops_what_was_left(
        self, api: _Api, steady: SteadyClock
    ) -> None:
        supervisor = Supervisor(Grant(4, 10.0), Grant(3, 10.0), BudgetWait("shop-api", MIDNIGHT))
        client = WebClient(asker=supervisor)
        client.request("GET", url(api), cost=2)

        client.request("GET", url(api), cost=3)

        assert supervisor.asked == [Ask(50, cost=2, calls=0), Ask(50, cost=3, calls=2)]
        with pytest.raises(BudgetWait):  # the 2 left of the first block were dropped with it
            client.request("GET", url(api))

    def test_an_ask_reports_the_calls_spent_since_the_last_report_so_the_block_it_replaces_is_settled_exactly(
        self, api: _Api, steady: SteadyClock
    ) -> None:
        supervisor = Supervisor(Grant(5, 10.0), Grant(5, 10.0))
        meter = CallMeter()
        client = WebClient(asker=supervisor, meter=meter)
        client.request("GET", url(api))
        client.request("GET", url(api))
        assert meter.take() == 2  # reported with a block, say
        client.request("GET", url(api), cost=2)

        client.request("GET", url(api), cost=3)

        assert supervisor.asked[-1] == Ask(50, cost=3, calls=2)
        assert meter.take() == 3

    def test_the_calls_left_end_half_a_second_before_the_supervisor_said(self, api: _Api, steady: SteadyClock) -> None:
        supervisor = Supervisor(Grant(50, 10.0), Grant(50, 10.0))
        client = WebClient(asker=supervisor)
        client.request("GET", url(api))
        steady.now += 9.4
        client.request("GET", url(api))

        steady.now += 0.1
        client.request("GET", url(api))

        assert [ask.want for ask in supervisor.asked] == [50, 50]

    def test_a_grant_ending_before_it_can_be_used_is_waited_out_and_asked_again_before_the_call(
        self, api: _Api, steady: SteadyClock, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Codex round 1, level 2: else the call is paid from a window that has ended and lands in the next one."""
        slept: list[float] = []

        def sleep(seconds: float) -> None:
            slept.append(seconds)
            steady.now += seconds

        monkeypatch.setattr("fcon_sdk.boundary.web.sleep", sleep)
        supervisor = Supervisor(Grant(50, 0.3), Grant(50, 10.0))

        WebClient(asker=supervisor).request("GET", url(api))

        assert supervisor.asked == [Ask(50, cost=1, calls=0), Ask(50, cost=1, calls=0)]
        assert slept == [pytest.approx(0.3)]
        assert api.answered == 1

    def test_grants_that_keep_ending_before_they_can_be_used_fail_the_call_saying_why(
        self, api: _Api, steady: SteadyClock, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Convention 19: a worker too slow to reach its supervisor never waits out grants for ever."""

        def sleep(seconds: float) -> None:
            steady.now += seconds

        monkeypatch.setattr("fcon_sdk.boundary.web.sleep", sleep)
        supervisor = Supervisor(*[Grant(50, 0.3)] * 4)

        with pytest.raises(BudgetNeverFits, match="ended before a call could use them"):
            WebClient(asker=supervisor).request("GET", url(api))

        assert (len(supervisor.asked), api.answered) == (4, 0)

    def test_a_refused_replacement_block_leaves_nothing_of_the_old_one_to_spend(
        self, api: _Api, steady: SteadyClock
    ) -> None:
        """Adversarial round 1, L1-2: the supervisor gave the old block's calls back when it was asked again."""
        supervisor = Supervisor(Grant(2, 10.0), BudgetWait("shop-api", MIDNIGHT), Grant(50, 10.0))
        client = WebClient(asker=supervisor)
        client.request("GET", url(api))  # one of two spent
        with pytest.raises(BudgetWait):
            client.request("GET", url(api), cost=2)  # asks again: the one left is given back, and the ask refused

        client.request("GET", url(api))

        assert len(supervisor.asked) == 3

    def test_the_package_has_no_public_way_to_reset_the_calls_counted(self) -> None:
        """Adversarial round 2, L1-1: a connector calling it would report nothing spent, and get its calls back."""
        assert not hasattr(WebClient(), "take_calls")

    def test_a_redirect_followed_is_paid_for_and_counted_as_another_call(self, api: _Api, steady: SteadyClock) -> None:
        """Adversarial round 3, L1-6: else one call paid for reaches the system twice, past the limit."""
        supervisor = Supervisor(Grant(1, 10.0), Grant(1, 10.0))
        meter = CallMeter()

        WebClient(asker=supervisor, meter=meter).request("GET", url(api).replace("/orders", "/moved"))

        assert (supervisor.asked[1].calls, meter.take(), api.answered) == (1, 1, 2)  # the first reported with the ask

    def test_a_client_whose_task_ended_makes_no_more_calls(self, api: _Api, steady: SteadyClock) -> None:
        """Adversarial round 3, L1-2: a connector keeping it would spend calls the supervisor gave back."""
        client = WebClient(asker=Supervisor(Grant(10, 10.0)))
        client.request("GET", url(api))
        client.close()

        with pytest.raises(Fail, match="this web client's task has ended"):
            client.request("GET", url(api))
        assert api.answered == 1

    def test_a_client_cannot_be_copied_so_its_grant_is_never_spent_twice(self) -> None:
        """Adversarial round 5, L3-2: a copy would carry its own count of the calls left."""
        with pytest.raises(TypeError, match="a task's web client is not copied"):
            copy.copy(WebClient())
        with pytest.raises(TypeError, match="a task's web client is not copied"):
            copy.deepcopy(WebClient())

    def test_a_call_that_costs_nothing_never_asks(self, api: _Api, steady: SteadyClock) -> None:
        supervisor = Supervisor()

        WebClient(asker=supervisor).request("GET", url(api), cost=0)

        assert supervisor.asked == []

    def test_a_grant_short_of_the_calls_cost_breaks_the_protocol(self, api: _Api, steady: SteadyClock) -> None:
        with pytest.raises(ProtocolError, match="granted 2 calls to a call costing 3"):
            WebClient(asker=Supervisor(Grant(2, 10.0))).request("GET", url(api), cost=3)

    def test_a_wait_is_raised_in_the_call_which_is_neither_made_nor_counted(
        self, api: _Api, steady: SteadyClock
    ) -> None:
        meter = CallMeter()
        client = WebClient(asker=Supervisor(BudgetWait("shop-api", MIDNIGHT)), meter=meter)

        with pytest.raises(BudgetWait) as waited:
            client.request("GET", url(api))

        assert (waited.value.budget, waited.value.until) == ("shop-api", MIDNIGHT)
        assert (meter.take(), api.answered) == (0, 0)

    def test_a_never_is_raised_in_the_call_with_its_reason(self, api: _Api, steady: SteadyClock) -> None:
        refused = BudgetNeverFits("one call of 20 is over shop-api's 10 a second")

        with pytest.raises(BudgetNeverFits, match="over shop-api's 10 a second"):
            WebClient(asker=Supervisor(refused)).request("GET", url(api), cost=20)

    def test_package_code_catching_every_error_cannot_swallow_a_wait(self, api: _Api, steady: SteadyClock) -> None:
        client = WebClient(asker=Supervisor(BudgetWait("shop-api", MIDNIGHT)))

        def careless_read() -> str:
            try:
                client.request("GET", url(api))
            except Exception:  # noqa: BLE001  # the package's own careless code, which a wait must pass through
                return "swallowed"
            return "called"

        with pytest.raises(BudgetWait):
            careless_read()

    def test_without_an_asker_a_call_asks_nothing_and_is_counted_as_ever(self, api: _Api) -> None:
        meter = CallMeter()
        client = WebClient(meter=meter)

        client.request("GET", url(api), cost=500)

        assert meter.take() == 500


class _SlowSupervisor:
    """A calls asker that takes a while to answer, granting one call each time, and notes how many asks overlapped."""

    def __init__(self) -> None:
        self.asking = 0
        self.most_at_once = 0
        self.asked: list[Ask] = []
        self.lock = threading.Lock()

    def __call__(self, ask: Ask) -> Grant:
        with self.lock:
            self.asking += 1
            self.most_at_once = max(self.most_at_once, self.asking)
        time.sleep(0.02)
        with self.lock:
            self.asking -= 1
            self.asked.append(ask)
        return Grant(1, 60.0)


class TestCallsFromManyThreads:
    def test_they_ask_one_at_a_time_and_each_call_is_paid_for(self, api: _Api) -> None:
        supervisor = _SlowSupervisor()
        meter = CallMeter()
        client = WebClient(asker=supervisor, meter=meter)

        def five_calls() -> None:
            for _ in range(5):
                client.request("GET", url(api))

        threads = [threading.Thread(target=five_calls) for _ in range(3)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        reported = sum(ask.calls for ask in supervisor.asked) + meter.take()
        assert (supervisor.most_at_once, len(supervisor.asked), reported) == (1, 15, 15)


def wire_answering(*answers: dict[str, object]) -> tuple[Wire, io.BytesIO]:
    incoming, outgoing = io.BytesIO(), io.BytesIO()
    for answer in answers:
        write_frame(incoming, answer)
    incoming.seek(0)
    return Wire(incoming, outgoing), outgoing


def sent(outgoing: io.BytesIO) -> list[dict[str, JsonValue]]:
    outgoing.seek(0)
    return [frame.header for frame in iter(lambda: read_frame(outgoing), None)]


class TestAskingTheSupervisor:
    def test_an_ask_sends_the_calls_wanted_and_gives_the_grant(self) -> None:
        wire, outgoing = wire_answering({"type": "calls", "granted": 50, "for_s": 9.5})

        grant = ask_calls(wire, Ask(50, cost=20, calls=7))

        assert grant == Grant(50, 9.5)
        assert sent(outgoing) == [{"type": "calls", "want": 50, "cost": 20, "calls": 7}]

    def test_a_wait_is_raised_with_the_budget_and_its_time(self) -> None:
        wire, _ = wire_answering({"type": "calls", "wait": "shop-api", "until": "2026-12-22T00:00:00+00:00"})

        with pytest.raises(BudgetWait) as waited:
            ask_calls(wire, ASK)

        assert (waited.value.budget, waited.value.until) == ("shop-api", MIDNIGHT)

    def test_a_never_is_raised_with_its_reason(self) -> None:
        wire, _ = wire_answering({"type": "calls", "never": "one call counts as 20 and shop-api allows 10 a second"})

        with pytest.raises(BudgetNeverFits, match="allows 10 a second") as refused:
            ask_calls(wire, ASK)

        assert refused.value.reason == "one call counts as 20 and shop-api allows 10 a second"

    def test_a_frame_other_than_a_calls_answer_breaks_the_protocol(self) -> None:
        wire, _ = wire_answering({"type": "ack"})

        with pytest.raises(ProtocolError, match="calls were answered with ack"):
            ask_calls(wire, ASK)

    @pytest.mark.parametrize(
        "answer",
        [
            {"granted": -1, "for_s": 1},
            {"granted": True, "for_s": 1},
            {"granted": 5, "for_s": -1},
            {"granted": 5, "for_s": "soon"},
            {"granted": 5},
            {"wait": "shop-api", "until": "midnight"},
            {"wait": "shop-api", "until": "2026-12-22T00:00:00"},
            {"wait": 7, "until": "2026-12-22T00:00:00+00:00"},
            {"never": None},
            {},
        ],
    )
    def test_an_answer_spelled_wrong_breaks_the_protocol(self, answer: dict[str, object]) -> None:
        wire, _ = wire_answering({"type": "calls", **answer})

        with pytest.raises(ProtocolError, match="a calls answer"):
            ask_calls(wire, ASK)
