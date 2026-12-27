"""`scripts/restore_report.py`: the restore drill's checks and its report, from plain values (R15.5, #128)."""

import json
from datetime import UTC, datetime, timedelta

import pytest
import restore_report
from restore_report import Check, Report, Step, Users

POINT = datetime(2026, 12, 27, 10, 0, 1, 250000, tzinfo=UTC)
USERS = Users(
    before_backup=("admin@example.com", "a@example.com"),
    after_backup=("b@example.com",),
    deleted=("a@example.com", "b@example.com"),
    after_mistake=("c@example.com",),
)


def _report(*, passed: bool = True) -> Report:
    return Report(
        steps=(Step("start a Postgres", 3.25, is_restore=False), Step("restore", 4.5, is_restore=True)),
        last_change_at=POINT - timedelta(seconds=0.75),
        restore_point=POINT,
        checks=(Check("users are back", passed=passed, detail="2 of 2 there"),),
        archive_timeout_s=10,
    )


# Checks


def test_every_data_check_passes_when_the_restore_is_right():
    found = frozenset({"admin@example.com", "a@example.com", "b@example.com"})

    assert [check.passed for check in restore_report.data_checks(USERS, found)] == [True, True, True, True]


def test_a_user_missing_from_before_the_backup_fails_its_check():
    checks = restore_report.data_checks(USERS, frozenset({"a@example.com", "b@example.com"}))

    assert checks[0] == Check(
        "users added before the base backup are there", passed=False, detail="missing: admin@example.com"
    )


def test_a_user_replayed_from_the_archive_is_counted():
    checks = restore_report.data_checks(USERS, frozenset({"admin@example.com", "a@example.com", "b@example.com"}))

    assert checks[1].detail == "1 of 1 there"


def test_a_user_deleted_by_the_mistake_and_not_back_fails_its_check():
    checks = restore_report.data_checks(USERS, frozenset({"admin@example.com", "b@example.com"}))

    assert not checks[2].passed


def test_a_user_added_after_the_point_fails_its_check():
    found = frozenset({"admin@example.com", "a@example.com", "b@example.com", "c@example.com"})

    assert restore_report.data_checks(USERS, found)[3] == Check(
        "users added after the restore point are absent", passed=False, detail="there: c@example.com"
    )


def test_a_database_with_no_upgrade_waiting_passes():
    check = restore_report.status_check("applied  0001_start.sql  2026-12-27T10:00:00.000Z\n1 applied, 0 waiting.\n")

    assert check == Check("fcon db status: no upgrade waiting", passed=True, detail="1 applied, 0 waiting.")


def test_a_database_with_an_upgrade_waiting_fails():
    assert not restore_report.status_check("3 applied, 1 waiting.\n").passed


def test_a_status_with_nothing_applied_fails():
    assert not restore_report.status_check("").passed


def test_a_ready_answer_passes():
    check = restore_report.readiness_check({"status": "ready", "checks": {"database": "ok"}})

    assert check == Check("/readyz says ready", passed=True, detail='{"status": "ready", "checks": {"database": "ok"}}')


def test_any_other_answer_fails():
    assert not restore_report.readiness_check({"status": "not ready"}).passed


# The report


def test_the_data_loss_window_runs_from_the_last_change_to_the_point():
    assert _report().loss_window_s == pytest.approx(0.75)


def test_the_restore_time_counts_the_restore_steps_only():
    assert _report().restore_seconds == pytest.approx(4.5)


def test_a_report_with_a_failed_check_has_not_passed():
    assert not _report(passed=False).passed


def test_a_report_with_no_checks_has_not_passed():
    assert not Report(steps=(), last_change_at=POINT, restore_point=POINT, checks=(), archive_timeout_s=10).passed


def test_the_text_report_gives_each_step_with_its_seconds():
    text = restore_report.format_report(_report())

    assert "  start a Postgres" in text
    assert "    3.2" in text


def test_the_text_report_gives_the_restore_time_against_its_target():
    text = restore_report.format_report(_report())

    assert "Restore time: 4.5 s, from starting the restore to the server ready (Q-05: at most 3600 s)" in text


def test_the_text_report_gives_the_data_loss_window():
    text = restore_report.format_report(_report())

    assert "Data-loss window: 0.750 s" in text
    assert "at most archive_timeout, 10 s here; production keeps it at most 300 s (Q-05's 5 minutes)" in text


def test_the_text_report_bounds_the_loss_only_while_archiving_keeps_up():
    text = restore_report.format_report(_report())

    assert "while archiving keeps up: pg_stat_archiver shows whether it does" in text


def test_the_text_report_says_each_checks_outcome():
    assert "  FAIL  users are back: 2 of 2 there" in restore_report.format_report(_report(passed=False))


def test_the_text_report_says_lost_versions_wait_for_issue_222():
    assert restore_report.LOST_VERSIONS in restore_report.format_report(_report())


def test_the_json_report_holds_the_same_facts():
    facts = json.loads(restore_report.report_json(_report()))

    assert facts == {
        "steps": [
            {"name": "start a Postgres", "seconds": 3.25, "is_restore": False},
            {"name": "restore", "seconds": 4.5, "is_restore": True},
        ],
        "restore_seconds": 4.5,
        "restore_target_s": 3600,
        "last_change_at": "2026-12-27T10:00:00.500000+00:00",
        "restore_point": "2026-12-27T10:00:01.250000+00:00",
        "loss_window_s": 0.75,
        "archive_timeout_s": 10,
        "production_archive_timeout_s": 300,
        "checks": [{"name": "users are back", "passed": True, "detail": "2 of 2 there"}],
        "lost_versions": restore_report.LOST_VERSIONS,
        "passed": True,
    }
