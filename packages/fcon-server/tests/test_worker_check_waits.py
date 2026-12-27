"""How a complete read's checks count a budget wait without progress (newest-version-wins, decision 7; convention 19).

The checks end at what would be the task's third wait without progress in a row, by the budget
service's own rule: a wait until the same end as its last is that wait, woken early, not another.
"""

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import cast

from server_kit import BudgetService as Service

from fcon_server.budgets import MustWait
from fcon_server.data.missing import Answers
from fcon_server.data.reading import Read
from fcon_server.hosting.calls import Calls
from fcon_server.hosting.session import ReadEnding
from fcon_server.worker.checks import Checks, _Checking  # pyright: ignore[reportPrivateUsage]
from fcon_server.worker.dataset_settings import FetchSettings

MIDNIGHT = datetime(2026, 12, 22, tzinfo=UTC)


def checking_that_waited(calls: Calls, until: datetime) -> _Checking:
    """An attempt's checks with no answer stored, whose last request ended waiting for the budget until `until`."""
    checking = _Checking(
        cast(Checks, SimpleNamespace(calls=calls)), cast(Read, None), cast(FetchSettings, None), Answers(), 0
    )
    checking.waited = ReadEnding("waiting", waited=MustWait("shop-api", until))
    return checking


def test_a_third_wait_without_progress_ends_the_checks() -> None:
    calls = Calls(Service([]), waits_without_progress=2, waited_until=datetime(2026, 12, 21, tzinfo=UTC))

    assert checking_that_waited(calls, MIDNIGHT)._waiting() is None  # pyright: ignore[reportPrivateUsage]


def test_an_early_wake_waiting_again_for_the_same_end_is_that_same_wait() -> None:
    """Review 2, level 2.2: calls given back woke the task, another worker took them; it waits on, not a third time."""
    calls = Calls(Service([]), waits_without_progress=2, waited_until=MIDNIGHT)

    assert checking_that_waited(calls, MIDNIGHT)._waiting() is not None  # pyright: ignore[reportPrivateUsage]
