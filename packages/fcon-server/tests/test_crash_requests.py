"""A server killed around the write of a person's or a sender's request, which is then made again (fault-tests, T1).

A webhook's sender that got no answer sends its event again under the same id; a person whose page never
answered presses again. Whatever the moment, the request takes effect once.
"""

import itertools
from collections.abc import Callable, Mapping
from contextlib import suppress
from uuid import uuid4

import pytest
from crash_kit import CrashHub, Kill, Opens, WorkerKilled, operator

from fcon_server.delivery.deciding import HoldDecidedError, decide
from fcon_server.delivery.parts import NothingOfItWaitsError, Part
from fcon_server.store.clock import SystemClock
from fcon_server.store.ids import new_id
from fcon_server.store.transaction import Store
from fcon_server.syncing import SyncAsked, sync_records

pytestmark = [pytest.mark.database, pytest.mark.usefixtures("empty_queue")]


def made_twice(hub: CrashHub, ask: Callable[[Store], object], kill: Kill) -> bool:
    """Makes the request in a server killed at `kill`, then again in another; whether the first was killed."""
    dying = hub.killable(kill)
    with suppress(WorkerKilled):
        ask(Store(dying, SystemClock(), new_id))
    ask(hub.store)
    return dying.is_dead


def every_kill(hub: CrashHub, begin: Callable[[], Callable[[Store], object]], check: Callable[[], None]) -> int:
    """Begins a request anew for each kill, before its first write and after each, makes it twice, and checks; gives how many killed it."""
    killed = 0
    while made_twice(hub, begin(), Kill(killed, is_before_next=killed == 0)):
        check()
        killed += 1
    check()  # the last came after its last write, so nothing killed it
    return killed


def test_an_event_sent_again_after_no_answer_is_taken_once(opens: Opens):
    with opens("orders-copy") as hub:
        sent: list[str] = []

        def begin() -> Callable[[Store], object]:
            hub.outside.change({"id": 1})
            event_id = f"evt-{uuid4().hex}"
            sent.append(event_id)
            return lambda store: hub.push(1, event_id=event_id, store=store)

        def check() -> None:
            hub.run_until_quiet(hub.worker())
            hub.settled("warehouse")
            assert len(hub.states("event")) == len(sent)  # one kept for each id

        assert every_kill(hub, begin, check) == 2  # before its one write, and after it


def test_a_sync_asked_for_again_is_the_same_sync(opens: Opens):
    with opens("orders-copy") as hub:
        asked: list[SyncAsked] = []

        def begin() -> Callable[[Store], object]:
            hub.outside.change({"id": 1})
            asked.append(SyncAsked(f"{hub.package}.orders", ["1"], request_id=uuid4()))
            return lambda store: sync_records(store, operator(hub), asked[-1])

        def check() -> None:
            hub.run_until_quiet(hub.worker())
            hub.settled("warehouse")
            assert len(hub.states("event")) == len(asked)

        assert every_kill(hub, begin, check) == 2


@pytest.mark.parametrize("approve", [True, False], ids=["approved", "rejected"])
@pytest.mark.parametrize("part", [Part(), Part(keys=frozenset({"1"}))], ids=["whole", "in part"])
def test_a_decision_made_again_is_made_once(opens: Opens, approve: bool, part: Part):
    with opens("orders-judged") as hub:
        prices = (10**each for each in itertools.count(1))  # each ten times the last: far past the rule's half
        before: list[Mapping[str, object]] = []

        def arrive() -> None:
            price = next(prices)
            hub.outside.change({"id": 1, "price": price}, {"id": 2, "price": price})
            hub.push(1, 2)
            hub.run_until_quiet(hub.worker())

        def decided(store: Store) -> None:
            for hold in hub.holds_waiting():
                with suppress(HoldDecidedError, NothingOfItWaitsError):  # the first time was enough
                    decide(store, operator(hub), hold, part, approve=approve, reason="the crash test")

        def begin() -> Callable[[Store], object]:
            before.append(hub.outside.records("judged"))
            arrive()
            assert hub.holds_waiting()
            return decided

        def check() -> None:
            hub.run_until_quiet(hub.worker())
            sent = {key: each for key, each in hub.outside.orders().items() if approve and key in (part.keys or "12")}
            hub.settled("judged", orders={**before[-1], **sent})
            for hold in hub.holds_waiting():  # what a decision in part left
                decide(hub.store, operator(hub), hold, approve=True, reason="the crash test")
            hub.run_until_quiet(hub.worker())

        arrive()  # the first of each order, which nothing holds
        assert every_kill(hub, begin, check) >= 2
