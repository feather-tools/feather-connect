"""Keeping a task's package log lines (basic-dashboard, design decision 1).

`PackageLog` hands a keeper the lines it logs, masked, in batches of 100 and when flushed; past
the cap it keeps one line saying the rest are dropped; a keeper that fails is logged once and
the task goes on.
"""

import logging
from collections.abc import Sequence
from datetime import UTC, datetime
from uuid import uuid4

import pytest

from fcon_sdk.boundary.frames import Frame
from fcon_sdk.boundary.secrets import Redactor
from fcon_server.engine.claims import ClaimedTask
from fcon_server.hosting import session
from fcon_server.hosting.session import KEPT_PER_BATCH, LogLine, PackageLog

NOON = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)


def claimed() -> ClaimedTask:
    return ClaimedTask(
        tenant_id="default",
        id=uuid4(),
        kind="read",
        run_id=uuid4(),
        flow_id=uuid4(),
        package_version="1.0",
        partition_id=None,
        delivery_id=None,
        interval_at=None,
        claim_token=uuid4(),
        claim_count=1,
        tries_spent=0,
        lease_ends_at=NOON,
        claimed_at=NOON,
    )


def frame(message: str, level: str = "INFO", logger: str = "shop.orders") -> Frame:
    return Frame({"type": "log", "level": level, "logger": logger, "message": message}, b"")


class Keeper:
    def __init__(self, *, fails: bool = False) -> None:
        self.batches: list[list[LogLine]] = []
        self.fails = fails

    def now(self) -> datetime:
        return NOON

    def keep(self, lines: Sequence[LogLine]) -> None:
        if self.fails:
            raise RuntimeError("the database is down")
        self.batches.append(list(lines))


def test_a_line_is_kept_masked_with_its_level_logger_and_time() -> None:
    keeper = Keeper()
    log = PackageLog(claimed(), Redactor(["k3y-0f-the-erp"]), keeper)
    log.log(frame("calling with k3y-0f-the-erp", "WARNING"))
    log.flush()
    [[line]] = keeper.batches
    assert line.logged_at == NOON
    assert line.level == "WARNING"
    assert line.logger == "shop.orders"
    assert "k3y-0f-the-erp" not in line.message


def test_an_unknown_level_is_kept_as_a_warning() -> None:
    keeper = Keeper()
    log = PackageLog(claimed(), Redactor([]), keeper)
    log.log(frame("odd", "NOTSET"))
    log.log(frame("odder", "LOUD"))
    log.flush()
    assert [line.level for line in keeper.batches[0]] == ["WARNING", "WARNING"]


def test_lines_are_handed_over_a_batch_at_a_time() -> None:
    keeper = Keeper()
    log = PackageLog(claimed(), Redactor([]), keeper)
    for number in range(KEPT_PER_BATCH + 1):
        log.log(frame(f"line {number}"))
    assert [len(batch) for batch in keeper.batches] == [KEPT_PER_BATCH]
    log.flush()
    log.flush()  # nothing left: no empty batch
    assert [len(batch) for batch in keeper.batches] == [KEPT_PER_BATCH, 1]


def test_without_a_keeper_lines_are_only_logged() -> None:
    log = PackageLog(claimed(), Redactor([]))
    log.log(frame("only logged"))
    log.flush()
    assert log.batch == []


def test_past_the_cap_one_line_says_the_rest_are_dropped(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(session, "LOGGED_LINES", 2)
    monkeypatch.setattr(session, "KEPT_PER_BATCH", 10)
    keeper = Keeper()
    log = PackageLog(claimed(), Redactor([]), keeper)
    for number in range(5):
        log.log(frame(f"line {number}"))
    log.flush()
    messages = [line.message for line in keeper.batches[0]]
    assert messages == ["line 0", "line 1", "more than 2 lines logged; the rest are dropped"]


def test_a_keeper_that_fails_is_logged_once_and_the_task_goes_on(caplog: pytest.LogCaptureFixture) -> None:
    keeper = Keeper(fails=True)
    task = claimed()
    log = PackageLog(task, Redactor([]), keeper)
    with caplog.at_level(logging.WARNING, logger="fcon.hosting"):
        for _ in range(2):
            log.log(frame("line"))
            log.flush()
    said = [record.getMessage() for record in caplog.records if "could not be kept" in record.getMessage()]
    assert said == [f"task {task.id}: its log lines could not be kept (RuntimeError)"]
    assert log.batch == []
