"""Readiness's rules, as plain functions of values (events-and-readiness, design decisions 5 to 7).

What a period is in its time zone; whether a dataset a flow waits for is read through a period
for one split value (by change stamp, whole, or fed by events; delivered through a route when it
names one); what a period waits for and the state that gives; the readiness interval; and what
late data does. `fcon_server.events.readiness` reads the facts from the database and writes the
outcome; nothing here reads the clock or the database.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from typing import Literal
from zoneinfo import ZoneInfo

from fcon_sdk.change_detection import length_setting

type PeriodLength = Literal["hour", "day"]
type ChangeKind = Literal["cursor", "full", "events"]
type Assessed = Literal["waiting", "ready"]

SWITCHED_OFF = "flow switched off"  # what a period of a switched-off flow waits for (round 3)
INTERVAL = "the readiness interval"  # what a ready period held back by it waits for (R3.19)
# What a late dataset's `late-data` does, strongest first: run again beats warn beats ignore.
_LATE_CHOICES = ("run-again", "warn", "ignore")
_LATE_STATES = {"warn": "warned", "ignore": "ignored"}
LAST_FIRING = 2  # late data runs a flow once more, never a third time (point 11)


@dataclass(frozen=True)
class Period:
    """One period of a flow that waits: from `starts_at` up to `ends_at`, both in UTC."""

    starts_at: datetime
    ends_at: datetime

    def overlaps(self, starts_at: datetime | None, ends_at: datetime | None) -> bool:
        """Whether a span overlaps the period; a span with no bounds (a slice not cut by time) overlaps every one."""
        if starts_at is None or ends_at is None:
            return True
        return starts_at < self.ends_at and self.starts_at < ends_at


def period_of(at: datetime, length: PeriodLength, time_zone: str) -> Period:
    """The hour or day, in `time_zone`, holding the instant `at`."""
    zone = ZoneInfo(time_zone)
    local = at.astimezone(zone)
    if length == "day":
        starts = datetime.combine(local.date(), time(), zone)
        ends = datetime.combine(local.date() + timedelta(days=1), time(), zone)
        return Period(starts.astimezone(UTC), ends.astimezone(UTC))
    # A local hour is an hour of UTC too: computed there, so a clock change never shifts it.
    starts_utc = local.replace(minute=0, second=0, microsecond=0).astimezone(UTC)
    return Period(starts_utc, starts_utc + timedelta(hours=1))


def periods_over(starts_at: datetime, ends_at: datetime, length: PeriodLength, time_zone: str) -> list[Period]:
    """Every period overlapping the span from `starts_at` up to `ends_at`, oldest first."""
    found: list[Period] = []
    period = period_of(starts_at, length, time_zone)
    while period.starts_at < ends_at:
        found.append(period)
        period = period_of(period.ends_at, length, time_zone)
    return found


@dataclass(frozen=True)
class Waited:
    """A dataset a flow waits for, as the rules need it: its full name, how it is read, and its settings in force.

    `route` is the full name of the route it must be delivered through, or None when read through
    is enough. `look_back` is its `look-back`, `interval` its `readiness-interval`, `late_data` its
    `late-data`. `read_per_slice` says it is read from a table of slices, each row by a read of its
    own (#94), so a row is read through by its own slice's read, not the dataset's last one.
    """

    name: str
    change: ChangeKind
    route: str | None = None
    look_back: timedelta = timedelta(0)
    interval: timedelta = timedelta(0)
    late_data: str = "warn"
    read_per_slice: bool = False


@dataclass(frozen=True)
class SliceSeen:
    """A slice of a waited dataset as the hub recorded it: its split value, its time bounds, its last read's start."""

    split_value: str
    starts_at: datetime | None
    ends_at: datetime | None
    last_read_at: datetime | None


@dataclass(frozen=True)
class EventsSeen:
    """A pushed dataset's events of one period and split value.

    `count` events fell in it (by their own time, else when stored), `open` of them still wait or
    were set aside; `last_stored_at` is when the dataset's latest event of any period was stored;
    `last_sealed_read_at` the start of the latest seal of one of the period's events.
    """

    count: int = 0
    open: int = 0
    last_stored_at: datetime | None = None
    last_sealed_read_at: datetime | None = None


@dataclass(frozen=True)
class Seen:
    """What the hub recorded of one waited dataset for one period and split value.

    `slices` are its slices of that value overlapping the period; `dataset_last_read_at` the start
    of its last sealed read; `deliveries_open` whether a delivery of those slices to its route is
    waiting, applying, failed or held, or its route is not in the catalog or carries another dataset; `last_version_read_at` the start of the latest read that
    sealed a version of a slice cut by time overlapping the period; `closed_through` the time its
    source said it closed through, once a read saying so sealed (webhooks decision 7), or None.
    """

    slices: tuple[SliceSeen, ...] = ()
    dataset_last_read_at: datetime | None = None
    events: EventsSeen = EventsSeen()
    deliveries_open: bool = False
    last_version_read_at: datetime | None = None
    closed_through: datetime | None = None


def _read_after(read_at: datetime | None, after: datetime) -> bool:
    """Whether a read started at or after `after`; one never read did not."""
    return read_at is not None and read_at >= after


def _every_slice_read_after(seen: Seen, after: datetime) -> bool:
    """Whether there is a slice of the value, and every one was read starting at or after `after`."""
    return bool(seen.slices) and all(_read_after(each.last_read_at, after) for each in seen.slices)


def _pushed_through(seen: Seen, period: Period, now: datetime, quiet: timedelta) -> bool:
    """Whether pushed data is in: the period ended, holds an event, none open, and none came for `quiet`."""
    events = seen.events
    return (
        now >= period.ends_at
        and events.count > 0
        and events.open == 0
        and events.last_stored_at is not None
        and now - events.last_stored_at >= quiet
    )


def _closed_through(seen: Seen, period: Period) -> bool:
    """Whether the dataset's source said it closed through the period's end, or later."""
    return seen.closed_through is not None and period.ends_at <= seen.closed_through


def is_read_through(waited: Waited, seen: Seen, period: Period, now: datetime, quiet: timedelta = timedelta(0)) -> bool:
    """Whether `waited` is read through `period` for one split value (decision 6), and delivered through its route.

    By change stamp: the dataset's last read started at or after the period's end plus its look
    back, and it has a slice of the value; read from a table of slices, every slice of the value
    was (#37 review C10). Whole: every slice of the value overlapping the period was read starting
    at or after its end, and there is one. Fed by events: see `_pushed_through`. A dataset whose
    source closed through the period's end or later is read through it; one fed by events still
    waits while an event of the period is waiting, being fetched or set aside.
    """
    closed = _closed_through(seen, period)
    match waited.change:
        case "events" if closed:  # the source's word waives the wait and the quiet time, not the events kept
            through = seen.events.open == 0
        case _ if closed:
            through = True
        case "cursor" if waited.read_per_slice:
            through = _every_slice_read_after(seen, period.ends_at + waited.look_back)
        case "cursor":
            through = bool(seen.slices) and _read_after(seen.dataset_last_read_at, period.ends_at + waited.look_back)
        case "full":
            through = _every_slice_read_after(seen, period.ends_at)
        case _:  # fed by events
            through = _pushed_through(seen, period, now, quiet)
    return through and not (waited.route is not None and seen.deliveries_open)


def waiting_text(waited: Waited) -> str:
    """How a period names a dataset it waits for: its full name, and the route it must reach when it names one."""
    return waited.name if waited.route is None else f"{waited.name} to reach {waited.route}"


def assessed(
    waiting_for: Sequence[str], *, is_closed: bool, is_on: bool, blocking: Sequence[str] = ()
) -> tuple[Assessed, list[str]]:
    """A period not yet fired: ready when nothing is waited for or it is closed, and its flow is on; else waiting.

    Gives the state and what it waits for: the datasets not yet through (none once closed), what
    closing does not waive (`blocking`), and "flow switched off" when it is off (round 3: its
    periods stay waiting, saying why).
    """
    texts = [*(() if is_closed else waiting_for), *blocking]
    if not is_on:
        return "waiting", [*texts, SWITCHED_OFF]
    return ("waiting", texts) if texts else ("ready", [])


def held_by_interval(last_fired_at: datetime | None, intervals: Sequence[timedelta], now: datetime) -> bool:
    """Whether the flow fired less than the longest of `intervals` before `now` (R3.19's "not more often than")."""
    return last_fired_at is not None and now - last_fired_at < max(intervals, default=timedelta(0))


def interval_text(intervals: Sequence[timedelta]) -> str:
    """What a ready period held back by the interval waits for: "the readiness interval of 1h"."""
    return f"{INTERVAL} of {length_setting(max(intervals, default=timedelta(0)))}"


def is_late(seen: Seen, *, fired_at: datetime) -> bool:
    """Whether data of the period was sealed by a read that started after the firing (point 11, round 2)."""
    read_starts = (seen.last_version_read_at, seen.events.last_sealed_read_at)
    return any(read_at is not None and read_at > fired_at for read_at in read_starts)


def late_move(choices: Sequence[str], firing: int) -> tuple[str, int]:
    """A fired period's state and firing once late data came, as the strongest of the late datasets' `choices` says.

    Run again moves it to late at firing 2, to fire once more; at firing 2 it stays fired (never a
    third time). Warn moves it to warned, ignore to ignored.
    """
    strongest = next(choice for choice in _LATE_CHOICES if choice in choices)
    if strongest == "run-again":
        return ("late", LAST_FIRING) if firing < LAST_FIRING else ("fired", firing)
    return _LATE_STATES[strongest], firing


@dataclass(frozen=True)
class Standing:
    """A period as its row stands; `state` None for a period with no row yet.

    `run_ended_badly` says its last firing's run failed or was cancelled; `run_going` that it is
    still queued or running.
    """

    state: str | None = None
    is_closed: bool = False
    waiting_for: tuple[str, ...] = ()
    firing: int = 1
    tries: int = 0
    run_ended_badly: bool = False
    run_going: bool = False


@dataclass(frozen=True)
class Check:
    """What a check found for a period: the datasets not through (`waiting`), whether its flow is on.

    `late_choices` are the `late-data` of the datasets with data sealed after its firing; `held`
    the interval's text when the flow fired too recently to fire again, else None. `blocking` is
    what closing the period does not waive: its split value not a row of the flow's table of
    slices, so its run could only fail (#37 adversarial A16).
    """

    waiting: tuple[str, ...]
    is_on: bool
    late_choices: tuple[str, ...] = ()
    held: str | None = None
    blocking: tuple[str, ...] = ()


@dataclass(frozen=True)
class Outcome:
    """A period's next state, what it waits for, its firing and tries; `fires` when it starts its flow now."""

    state: str
    waiting_for: tuple[str, ...]
    firing: int = 1
    tries: int = 0
    fires: bool = False


def decide(standing: Standing, check: Check) -> Outcome:
    """The period's next state (design decisions 6 and 7; round 3's table of states).

    Not yet fired: waiting for what is not through, or ready, firing unless held by the interval.
    Fired: back to ready with one more try when its run failed or was cancelled; moved as late data
    says when some came, once its run is no longer going (it may still fail, and fire again). Late:
    fires once more, once what it waits for is through again, as a period not yet fired does
    (#37 adversarial A5). Warned and ignored stay as they are.
    """
    match standing.state:
        case "fired":
            return _after_firing(standing, check)
        case "warned" | "ignored":
            return _now(standing, standing.state, standing.waiting_for)
        case _:
            # A late period stays late, waiting or held, until it fires once more.
            waiting, ready = ("late", "late") if standing.state == "late" else ("waiting", "ready")
            state, texts = assessed(
                check.waiting, is_closed=standing.is_closed, is_on=check.is_on, blocking=check.blocking
            )
            if state == "waiting":
                return _now(standing, waiting, tuple(texts))
            return _fire_unless_held(standing, check, ready)


def _now(standing: Standing, state: str, waiting_for: tuple[str, ...]) -> Outcome:
    """The period in `state`, waiting for `waiting_for`, at its firing and tries."""
    return Outcome(state, waiting_for, standing.firing, standing.tries)


def _after_firing(standing: Standing, check: Check) -> Outcome:
    """A fired period: ready again after a bad run, moved by late data once its run ended, else as it is."""
    if standing.run_ended_badly:
        return Outcome("ready", (), standing.firing, standing.tries + 1)
    if not check.late_choices or standing.run_going:
        return _now(standing, "fired", standing.waiting_for)
    state, firing = late_move(check.late_choices, standing.firing)
    return Outcome(state, (), firing, standing.tries)


def _fire_unless_held(standing: Standing, check: Check, state: str) -> Outcome:
    """The period fired now, or left in `state` naming the interval when it holds the flow back."""
    if check.held is not None:
        return _now(standing, state, (check.held,))
    return Outcome("fired", (), standing.firing, standing.tries, fires=True)
