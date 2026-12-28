"""What the restore drill found: its checks, and its report as text or JSON (R15.5, #128).

`scripts/restore_drill.py` runs the drill and hands its findings here: the users it added and
deleted, what `fcon db status` and /readyz answered, and each step's seconds. Plain values in,
checks and text out; nothing here reaches Docker, a database or the clock. The targets are
docs/requirements.md Q-05's.
"""

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

PRODUCTION_ARCHIVE_TIMEOUT_S = 300  # docs/requirements.md Q-05: at most 5 minutes of data lost
RESTORE_TARGET_S = 3600  # Q-05: at most 1 hour to restore
LOST_VERSIONS = "Lost versions (R6.9) are not checked yet: they join the drill once #222 gives them a command."


@dataclass(frozen=True)
class Users:
    """The users the drill adds at each stage, and those its mistake deletes."""

    before_backup: tuple[str, ...]
    after_backup: tuple[str, ...]
    deleted: tuple[str, ...]
    after_mistake: tuple[str, ...]


@dataclass(frozen=True)
class Check:
    """One check on the restored server, whether it passed, and what was found."""

    name: str
    passed: bool
    detail: str


@dataclass(frozen=True)
class Step:
    """One step of the drill, how long it took, and whether it counts toward the restore time."""

    name: str
    seconds: float
    is_restore: bool


@dataclass(frozen=True)
class Report:
    """What the drill found: its steps' times, the restore point and the checks."""

    steps: tuple[Step, ...]
    last_change_at: datetime
    restore_point: datetime
    checks: tuple[Check, ...]
    archive_timeout_s: int

    @property
    def restore_seconds(self) -> float:
        """The time from starting the restore to the server ready: the restore steps' seconds."""
        return sum(step.seconds for step in self.steps if step.is_restore)

    @property
    def loss_window_s(self) -> float:
        """The seconds between the last change committed before the mistake and the restore point."""
        return (self.restore_point - self.last_change_at).total_seconds()

    @property
    def passed(self) -> bool:
        """Whether there were checks and every one passed."""
        return bool(self.checks) and all(check.passed for check in self.checks)


def _all_there(name: str, expected: Sequence[str], found: frozenset[str]) -> Check:
    """A check that passes when every user in `expected` is in `found`."""
    missing = [user for user in expected if user not in found]
    detail = f"missing: {', '.join(missing)}" if missing else f"{len(expected)} of {len(expected)} there"
    return Check(name, passed=not missing, detail=detail)


def data_checks(users: Users, found: frozenset[str]) -> list[Check]:
    """The checks on the restored users: before the point there, the mistake undone, after the point absent."""
    after = [user for user in users.after_mistake if user in found]
    return [
        _all_there("users added before the base backup are there", users.before_backup, found),
        _all_there(
            "users added after the base backup, replayed from the archive, are there", users.after_backup, found
        ),
        _all_there("the mistake is undone: the users it deleted are back", users.deleted, found),
        Check(
            "users added after the restore point are absent",
            passed=not after,
            detail=f"there: {', '.join(after)}" if after else f"{len(users.after_mistake)} absent",
        ),
    ]


def status_check(output: str) -> Check:
    """The check on `fcon db status`'s output: upgrades applied and none waiting."""
    last = output.strip().splitlines()[-1] if output.strip() else ""
    applied, _, waiting = last.removesuffix(" waiting.").partition(" applied, ")
    passed = waiting == "0" and applied.isdigit() and int(applied) > 0
    return Check("fcon db status: no upgrade waiting", passed=passed, detail=last or "no output")


def readiness_check(answer: Mapping[str, Any]) -> Check:
    """The check on what /readyz answered: ready."""
    return Check("/readyz says ready", passed=answer.get("status") == "ready", detail=json.dumps(answer))


def format_report(report: Report) -> str:
    """The report as text: each step's seconds, the restore time, the data-loss window, each check, the result."""
    width = max((len(step.name) for step in report.steps), default=0)
    lines = ["Restore drill (docs/runbook.md, Backups and a restore to a point in time)", "", "Steps (seconds):"]
    lines += [
        f"  {step.name:<{width}}  {step.seconds:6.1f}{'  (restore)' if step.is_restore else ''}"
        for step in report.steps
    ]
    lines += [
        "",
        (
            f"Restore time: {report.restore_seconds:.1f} s, from starting the restore to the server ready"
            f" (Q-05: at most {RESTORE_TARGET_S} s)"
        ),
        (
            f"Data-loss window: {report.loss_window_s:.3f} s, from the last change committed before the mistake"
            f" ({report.last_change_at.isoformat()}) to the restore point ({report.restore_point.isoformat()})."
        ),
        (
            f"  A server lost outright also loses the WAL not yet archived: at most archive_timeout,"
            f" {report.archive_timeout_s:g} s here; production keeps it at most {PRODUCTION_ARCHIVE_TIMEOUT_S} s"
            " (Q-05's 5 minutes), while archiving keeps up: pg_stat_archiver shows whether it does."
        ),
        "",
        "Checks:",
        *(f"  {'pass' if check.passed else 'FAIL'}  {check.name}: {check.detail}" for check in report.checks),
        f"  {LOST_VERSIONS}",
        "",
        f"Result: {'passed' if report.passed else 'FAILED'}",
    ]
    return "\n".join(lines)


def report_json(report: Report) -> str:
    """The report as JSON, with the same facts as the text."""
    facts = {
        "steps": [{"name": s.name, "seconds": s.seconds, "is_restore": s.is_restore} for s in report.steps],
        "restore_seconds": report.restore_seconds,
        "restore_target_s": RESTORE_TARGET_S,
        "last_change_at": report.last_change_at.isoformat(),
        "restore_point": report.restore_point.isoformat(),
        "loss_window_s": report.loss_window_s,
        "archive_timeout_s": report.archive_timeout_s,
        "production_archive_timeout_s": PRODUCTION_ARCHIVE_TIMEOUT_S,
        "checks": [{"name": c.name, "passed": c.passed, "detail": c.detail} for c in report.checks],
        "lost_versions": LOST_VERSIONS,
        "passed": report.passed,
    }
    return json.dumps(facts, indent=2)
