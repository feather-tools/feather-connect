"""A budgeted read or delivery through a package host, from the supervisor's side (call-budgets, design decisions 6 and 7).

The task's frames name its budget, which the supervisor reads from the catalog; the host's
`calls` asks are answered as its lookups are; a host told to wait ends `waiting`, with the wait the
supervisor answered; every ending saying how gives back what the block did not spend, and one that
went without saying gives nothing back. The host is a scripted stand-in and the budget service too
(`server_kit.BudgetService`), so no database is needed: a read that writes no block touches none.
"""

from dataclasses import replace
from datetime import UTC, datetime
from typing import cast
from uuid import uuid4

from server_kit import BudgetService, ScriptedHost

from fcon_sdk.boundary.delivering import encode_outcomes
from fcon_sdk.boundary.judging import encode_current
from fcon_sdk.changes import Change, ChangeBlock, Outcome
from fcon_sdk.values import Partition
from fcon_server.budgets import Block, Granted, MustWait, NeverFits
from fcon_server.data.reading import Read
from fcon_server.data.versions import Dataset
from fcon_server.engine.claims import ClaimedTask
from fcon_server.engine.settings import default_settings
from fcon_server.hosting.calls import Calls, cursor_key
from fcon_server.hosting.judging import CurrentValues, run_current, run_shape
from fcon_server.hosting.session import (
    DatasetChecks,
    DeliverEnding,
    DeliverRequest,
    ReadEnding,
    ReadRequest,
    run_deliver,
    run_read,
)

MIDNIGHT = datetime(2026, 12, 22, tzinfo=UTC)
LATER = datetime(2026, 12, 23, tzinfo=UTC)
TODAY = datetime(2026, 12, 21, tzinfo=UTC)
BLOCK = Block("shop-api", 10, (("day", TODAY),), MIDNIGHT, 9.5)
WAIT = MustWait("shop-api", MIDNIGHT)
CLAIMED = ClaimedTask(
    tenant_id="default",
    id=uuid4(),
    kind="read",
    run_id=uuid4(),
    flow_id=uuid4(),
    package_version="1.0.0",
    partition_id=uuid4(),
    delivery_id=None,
    interval_at=None,
    claim_token=uuid4(),
    claim_count=1,
    tries_spent=0,
    lease_ends_at=MIDNIGHT,
    claimed_at=TODAY,
)
REQUEST = ReadRequest("shop-flows", 1, ("shop_flows",), "orders")
DELIVER = DeliverRequest("shop-flows", 1, ("shop_flows",), "stock")
CHANGES = ChangeBlock(
    "d-1", 0, Partition({}), "changes", "d-1:0", (Change("1#0", "upsert", "1", {"sku": 1}, "d-1:0:1"),)
)


class _NoBlocks:
    """A read the host writes no block into: only its dataset is asked for."""

    dataset = Dataset(id=uuid4(), key_field="order_id")


class _NoLookups:
    """Lookups never asked for."""

    def records(self, dataset: str, keys: object) -> dict[str, dict[str, object]]:
        raise AssertionError("no lookup is asked for")


def ask(calls: int = 0, cost: int = 1) -> tuple[dict[str, object], bytes]:
    return {"type": "calls", "want": 50, "cost": cost, "calls": calls}, b""


def end(outcome: str, calls: int = 0, **fields: object) -> tuple[dict[str, object], bytes]:
    return {"type": "end", "outcome": outcome, "calls": calls, **fields}, b""


def read(host: ScriptedHost, calls: Calls | None) -> ReadEnding:
    read_ = cast(Read, _NoBlocks())
    return run_read(host, CLAIMED, default_settings(), read_, REQUEST, DatasetChecks(), _NoLookups(), calls=calls)


class TestABudgetedRead:
    def test_its_read_frame_names_the_budget_and_its_asks_are_answered(self) -> None:
        service = BudgetService([Granted(BLOCK)])
        host = ScriptedHost(ask(cost=3), end("done", complete=True))

        read(host, Calls(service))

        frame, answer = host.told()
        assert (frame.type, frame.header["budget"]) == ("read", "shop-api")
        assert (answer.type, answer.header) == ("calls", {"type": "calls", "granted": 10, "for_s": 9.5})
        assert service.taken == [(50, 3)]

    def test_a_read_without_a_budget_names_none(self) -> None:
        host = ScriptedHost(end("done", complete=True))

        read(host, None)

        assert "budget" not in host.told()[0].header

    def test_its_end_gives_back_what_the_block_did_not_spend_and_counts_every_call_reported(self) -> None:
        service = BudgetService([Granted(BLOCK)])

        ending = read(ScriptedHost(ask(calls=0), end("done", calls=4, complete=True)), Calls(service))

        assert service.given_back == [(BLOCK, 6)]
        assert ending.calls == 4

    def test_asking_again_gives_back_the_block_it_replaces_and_its_calls_are_counted(self) -> None:
        service = BudgetService([Granted(BLOCK), Granted(BLOCK)])

        ending = read(ScriptedHost(ask(), ask(calls=7), end("done", calls=10, complete=True)), Calls(service))

        assert service.given_back == [(BLOCK, 3)]
        assert ending.calls == 17

    def test_a_host_told_to_wait_ends_waiting_for_the_wait_the_supervisor_answered(self) -> None:
        service = BudgetService([Granted(BLOCK), WAIT])
        host = ScriptedHost(ask(), ask(calls=2), end("waiting", budget="other", until=LATER.isoformat()))

        ending = read(host, Calls(service))

        assert ending.waited is not None
        assert (ending.outcome, replace(ending.waited, cursors=())) == ("waiting", WAIT)
        assert ending.waited.cursors == (cursor_key(REQUEST.position),)  # where its claim started
        assert ending.reason == "waiting for budget shop-api until 2026-12-22 00:00:00 UTC"
        assert service.given_back == [(BLOCK, 8)]
        assert host.told()[-1].header == {"type": "calls", "wait": "shop-api", "until": "2026-12-22T00:00:00+00:00"}

    def test_a_call_that_never_fits_is_answered_never(self) -> None:
        reason = "one call counts as 20 and shop-api allows 10 a second"
        host = ScriptedHost(ask(cost=20), end("lasting", reason=reason))

        ending = read(host, Calls(BudgetService([NeverFits("shop-api", reason)])))

        assert (ending.outcome, ending.reason) == ("lasting", reason)
        assert host.told()[-1].header == {"type": "calls", "never": reason}

    def test_a_host_that_crashed_gives_nothing_back(self) -> None:
        service = BudgetService([Granted(BLOCK)])

        ending = read(ScriptedHost(ask(), ({"type": "crash"}, b"")), Calls(service))

        assert (ending.outcome, service.given_back) == ("crashed", [])

    def test_an_ask_from_a_task_without_a_budget_breaks_the_protocol(self) -> None:
        host = ScriptedHost(ask())

        ending = read(host, None)

        assert (ending.outcome, host.stopped_for) == ("lasting", "protocol")
        assert ending.reason == "the package host broke the protocol: only a task with a budget asks for calls"

    def test_ending_waiting_without_a_budget_breaks_the_protocol(self) -> None:
        ending = read(ScriptedHost(end("waiting", budget="shop-api", until=MIDNIGHT.isoformat())), None)

        assert (ending.outcome, ending.reason) == (
            "lasting",
            "the package host broke the protocol: a task cannot end waiting",
        )

    def test_ending_waiting_never_told_to_wait_breaks_the_protocol(self) -> None:
        host = ScriptedHost(end("waiting", budget="shop-api", until=MIDNIGHT.isoformat()))

        ending = read(host, Calls(BudgetService()))

        assert ending.outcome == "lasting"
        assert ending.reason == (
            "the package host broke the protocol: the host ended waiting for a budget it was never told to wait for"
        )


def deliver(host: ScriptedHost, calls: Calls | None) -> DeliverEnding:
    return run_deliver(host, CLAIMED, DELIVER, CHANGES, calls=calls)


def outcomes(calls: int) -> tuple[dict[str, object], bytes]:
    body = encode_outcomes(CHANGES.changes, {"1#0": Outcome("applied", "W-1")})
    return {"type": "outcomes", "calls": calls}, body


class TestABudgetedDelivery:
    def test_its_deliver_frame_names_the_budget_and_its_outcomes_give_back_what_the_block_did_not_spend(self) -> None:
        service = BudgetService([Granted(BLOCK)])
        host = ScriptedHost(ask(), outcomes(calls=1))

        ending = deliver(host, Calls(service))

        assert ending.outcome == "done"
        assert host.told()[0].header["budget"] == "shop-api"
        assert service.given_back == [(BLOCK, 9)]

    def test_a_delivery_without_a_budget_names_none(self) -> None:
        host = ScriptedHost(outcomes(calls=1))

        deliver(host, None)

        assert "budget" not in host.told()[0].header

    def test_a_block_told_to_wait_ends_waiting_for_the_wait_the_supervisor_answered(self) -> None:
        service = BudgetService([Granted(BLOCK), WAIT])

        ending = deliver(ScriptedHost(ask(), ask(calls=10), end("waiting")), Calls(service))

        assert (ending.outcome, ending.waited) == ("waiting", WAIT)
        assert service.given_back == []

    def test_an_ask_from_a_delivery_without_a_budget_breaks_the_protocol(self) -> None:
        host = ScriptedHost(ask())

        ending = deliver(host, None)

        assert (ending.outcome, host.stopped_for) == ("lasting", "protocol")


class TestABudgetedApprovalGate:
    """What the approval gate asks a host counts against the route's budget too (approval-gate, decision 1)."""

    def test_reading_what_the_destination_has_names_the_budget_and_gives_back_what_it_did_not_spend(self) -> None:
        service = BudgetService([Granted(BLOCK)])
        host = ScriptedHost(ask(), ({"type": "current", "calls": 1}, encode_current({"1#0": None})))
        calls = Calls(service)

        now = run_current(host, CLAIMED, DELIVER, CHANGES, calls=calls)

        assert now == CurrentValues({"1#0": None})
        assert host.told()[0].header["budget"] == "shop-api"
        assert service.given_back == [(BLOCK, 9)]

    def test_reading_is_no_progress_since_a_try_after_a_wait_reads_again(self) -> None:
        calls = Calls(BudgetService([Granted(BLOCK)]))

        run_current(
            ScriptedHost(ask(), ({"type": "current", "calls": 1}, encode_current({"1#0": None}))),
            CLAIMED,
            DELIVER,
            CHANGES,
            calls=calls,
        )

        assert (calls.made_progress, calls.since_progress) == (False, 1)

    def test_shaping_told_to_wait_ends_waiting_for_the_wait_the_supervisor_answered(self) -> None:
        host = ScriptedHost(ask(), end("waiting"))

        ending = run_shape(host, CLAIMED, DELIVER, CHANGES, preconditions=(), calls=Calls(BudgetService([WAIT])))

        assert isinstance(ending, DeliverEnding)
        assert (ending.outcome, ending.waited) == ("waiting", WAIT)
