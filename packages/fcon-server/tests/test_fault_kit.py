"""The fault tests' harness itself (`fault_kit`): it holds and lets go, kills, skews clocks and stops endless work as it says.

These pass today and stay passing whatever the product does, so a fault test that fails is
failing on the product, not on its harness.
"""

from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

import fault_kit
import pytest
from fault_kit import Background, BackwardsClock, Hub, SkewedClock, open_hub, order, seeds, wait_for

from fcon_server.engine.runs import NewRun, add_run
from fcon_server.engine.tasks import NewTask, add_task
from fcon_server.store.context import Context
from fcon_server.store.ids import new_id
from fcon_server.store.transaction import ConnectionSource, Store

ORDER = 1001


@pytest.fixture
def hub(
    store: Store, store_source: ConnectionSource, tenant: Context, database_url: str, tmp_path: Path
) -> Iterator[Hub]:
    with open_hub(store, store_source, tenant, database_url, tmp_path) as opened:
        yield opened


def held_event_seal(hub: Hub, *, read_when_let_go: bool = False) -> Background:
    """Order 1001's event seal, its fetch asked and held back."""
    hub.shop.has({str(ORDER): order(ORDER, "asked")})
    hub.shop.hold("fetch", read_when_let_go=read_when_let_go)
    hub.push(ORDER)
    sealing = hub.background(lambda: hub.run_next(hub.worker(), "event-seal"))
    hub.shop.wait_asked("fetch")
    return sealing


@pytest.mark.database
@pytest.mark.usefixtures("empty_queue")
class TestTheShop:
    def test_a_held_question_answers_once_let_go_what_the_shop_had_when_asked(self, hub: Hub):
        sealing = held_event_seal(hub)
        hub.shop.has({str(ORDER): order(ORDER, "later")})

        hub.shop.let_go("fetch")
        sealing.join()

        assert (hub.kept(ORDER) or {}).get("status") == "asked"

    def test_a_question_held_to_read_when_let_go_answers_what_the_shop_has_then(self, hub: Hub):
        sealing = held_event_seal(hub, read_when_let_go=True)
        hub.shop.has({str(ORDER): order(ORDER, "later")})

        hub.shop.let_go("fetch")
        sealing.join()

        assert (hub.kept(ORDER) or {}).get("status") == "later"

    def test_each_question_is_noted_with_its_keys(self, hub: Hub):
        hub.seal_order(ORDER, "new")

        assert hub.shop.asked("fetch") == [[str(ORDER)]]

    def test_a_held_question_left_held_is_let_go_when_the_hub_closes(
        self, store: Store, store_source: ConnectionSource, tenant: Context, database_url: str, tmp_path: Path
    ):
        with open_hub(store, store_source, tenant, database_url, tmp_path) as opened:
            sealing = held_event_seal(opened)

        assert not sealing.is_running()

    def test_another_version_reads_the_same_shop(self, hub: Hub):
        hub.record("2.0", fault_kit.CODE)
        hub.shop.has({str(ORDER): order(ORDER, "new")})
        hub.push(ORDER)

        hub.run_until_quiet(hub.worker())

        assert hub.history(ORDER) == [order(ORDER, "new")]


@pytest.mark.database
@pytest.mark.usefixtures("empty_queue")
class TestTheHub:
    def test_work_that_never_ends_fails_the_test(self, hub: Hub, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setattr(fault_kit, "STEPS", 0)
        hub.push(ORDER)

        with pytest.raises(AssertionError, match="it never ends"):
            hub.run_until_quiet(hub.worker())

    def test_another_tenants_task_left_behind_is_cancelled_not_claimed(
        self, hub: Hub, new_tenant: Callable[[], Context], new_flow: Callable[[Context], UUID]
    ):
        other = new_tenant()
        flow_id = new_flow(other)
        with hub.store.transaction(other) as tx:
            run_id = add_run(tx, NewRun(flow_id, "backfill"))
            add_task(tx, NewTask("plan", flow_id, "1.0", run_id=run_id))

        assert hub.claimed(["plan"]) is None

    def test_a_question_the_hub_stores_itself_is_counted_apart_from_pushed_events(self, hub: Hub):
        hub.seal_order(ORDER, "new")
        hub.push(ORDER)

        assert hub.questions(ORDER) == 0

    def test_what_a_task_ended_with_is_read_back(self, hub: Hub):
        hub.shop.has({str(ORDER): "refused"})
        hub.push(ORDER)

        hub.run_until_quiet(hub.worker())

        assert (hub.set_aside(ORDER), hub.errors("plan")) == (
            ["the record could not be fetched, it failed for good: the shop refuses to say"],
            [],
        )

    def test_a_waiting_events_wait_is_read_back(self, hub: Hub):
        hub.shop.has({str(ORDER): "busy"})
        hub.push(ORDER)

        hub.run_next(hub.worker(), "event-seal")

        assert hub.event_wait_s(ORDER) > 0

    def test_the_budget_lets_the_next_window_pay(self, hub: Hub):
        hub.limit(calls_a_day=2)
        hub.shop.has({str(ORDER): order(ORDER, "new")})
        hub.push(ORDER, dataset="stock")
        hub.run_until_quiet(hub.worker())

        hub.next_window()

        assert (hub.held([ORDER], "stock"), hub.deleted_by_version("stock")) == (1, [])

    def test_the_stock_is_read_signed_in_at_the_shops_token_address(self, hub: Hub):
        hub.shop.has({str(ORDER): order(ORDER, "new")})
        hub.push(ORDER, dataset="stock")

        hub.run_until_quiet(hub.worker())

        assert (hub.held([ORDER], "stock"), hub.tokens_issued()) == (1, 1)

    def test_an_expired_token_is_turned_down_by_the_shops_api(self, hub: Hub):
        hub.shop.has({str(ORDER): order(ORDER, "new")})
        hub.push(ORDER, dataset="stock")
        hub.run_until_quiet(hub.worker())

        hub.expire_token()

        assert hub.shop_api_answers(hub.token(1)) == 401

    def test_an_expired_token_is_replaced_at_the_next_sign_in(self, hub: Hub):
        hub.shop.has({str(ORDER): order(ORDER, "new")})
        hub.push(ORDER, dataset="stock")
        hub.run_until_quiet(hub.worker())
        hub.expire_token()

        hub.push(ORDER, dataset="stock")
        hub.run_until_quiet(hub.worker())

        assert (hub.tokens_issued(), hub.errors("seal")) == (2, [])

    def test_a_poll_runs_through_its_plan(self, hub: Hub):
        hub.shop.has({str(ORDER): order(ORDER, "new")})
        hub.start_poll()

        hub.run_until_quiet(hub.worker())

        assert (hub.run_states("pages-copy"), hub.open_versions("pages"), hub.partition("pages") is not None) == (
            ["succeeded"],
            0,
            True,
        )


@pytest.mark.database
@pytest.mark.usefixtures("empty_queue")
class TestAWorker:
    def test_killed_it_writes_nothing_more_and_another_takes_its_task_over(self, hub: Hub):
        hub.shop.has({str(ORDER): order(ORDER, "new")})
        hub.push(ORDER)
        killed = hub.worker()
        killed.kill_after(1)

        hub.run_next(killed, "event-seal")
        assert (killed.killed, killed.transactions, hub.kept(ORDER)) == (True, 1, None)
        hub.take_over()
        hub.run_until_quiet(hub.worker())

        assert hub.kept(ORDER) == order(ORDER, "new")

    def test_giving_up_on_a_store_error_it_leaves_the_task_claimed(self, hub: Hub, force_task: Callable[..., None]):
        hub.shop.has({str(ORDER): order(ORDER, "new")})
        hub.start_comparison()
        hub.run_next(hub.worker(), "plan")
        hub.run_next(hub.worker(), "read")
        claimed = hub.claimed(["seal"])
        assert claimed is not None
        force_task(hub.tenant, claimed.id, claim_token=new_id())  # another worker claimed it since: its seal raises

        hub.worker().run(claimed)

        assert hub.task_states("seal") == ["claimed"]

    def test_work_left_claimed_by_no_worker_fails_a_run_until_quiet(self, hub: Hub, force_task: Callable[..., None]):
        hub.shop.has({str(ORDER): order(ORDER, "new")})
        hub.start_comparison()
        hub.run_next(hub.worker(), "plan")
        hub.run_next(hub.worker(), "read")
        claimed = hub.claimed(["seal"])
        assert claimed is not None
        force_task(hub.tenant, claimed.id, claim_token=new_id())
        hub.worker().run(claimed)  # given up on its store error: claimed still, and run by no one

        with pytest.raises(AssertionError, match="left claimed by no worker"):
            hub.run_until_quiet(hub.worker())

    def test_a_task_claimed_again_since_a_kill_and_left_claimed_fails_a_run_until_quiet(
        self, hub: Hub, force_task: Callable[..., None]
    ):
        """Review 2, test 1: the killed worker held the task's old claim, not the new one given up."""
        hub.shop.has({str(ORDER): order(ORDER, "new")})
        hub.start_comparison()
        hub.run_next(hub.worker(), "plan")
        hub.run_next(hub.worker(), "read")
        claimed = hub.claimed(["seal"])
        assert claimed is not None
        dying = hub.worker()
        dying.kill_after(0)
        dying.run(claimed)  # killed holding the claim
        force_task(hub.tenant, claimed.id, claim_token=new_id())  # claimed again since, and given up

        with pytest.raises(AssertionError, match="left claimed by no worker"):
            hub.run_until_quiet(hub.worker())


class TestTheClocks:
    def test_a_skewed_clock_is_the_real_time_moved(self):
        assert SkewedClock(timedelta(hours=1)).now() - datetime.now(UTC) > timedelta(minutes=59)

    def test_a_backwards_clock_goes_back_a_second_at_each_look(self):
        clock = BackwardsClock()

        assert clock.now() - clock.now() == timedelta(seconds=1)


class TestTheSteps:
    def test_a_step_that_raised_raises_when_joined(self):
        def fails() -> None:
            raise ValueError("broken")

        step = Background(fails)

        with pytest.raises(ValueError, match="broken"):
            step.join()

    def test_waiting_for_what_never_comes_fails_saying_what(self):
        with pytest.raises(AssertionError, match="waited 0 s for the moon"):
            wait_for(lambda: False, "the moon", timeout_s=0.01)

    @pytest.mark.parametrize(
        ("one", "many", "expected"), [("7", None, [7]), (None, "2", [0, 1]), (None, None, [0, 1, 2])]
    )
    def test_the_seeds_come_from_the_environment(
        self, monkeypatch: pytest.MonkeyPatch, one: str | None, many: str | None, expected: list[int]
    ):
        for name, value in (("FCON_FAULT_SEED", one), ("FCON_FAULT_SEEDS", many)):
            if value is None:
                monkeypatch.delenv(name, raising=False)
            else:
                monkeypatch.setenv(name, value)

        assert seeds() == expected
