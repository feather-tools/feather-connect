"""What a durability run found: what was lost, doubled, unapproved, backwards or stuck, and how long recovery took.

`scripts/durability_run.py` runs the load and the failures and hands its record here: each change the shop
made, each change that took effect at the warehouse, each decision and each failure, with its time. Plain values
in, counts and text out; nothing here reaches Docker, a database or the clock. What each count means and what
to do when one is not 0 is in docs/runbook.md, How durable is it.
"""

import json
import statistics
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from outside_systems import Effect, backwards, doubled

EXAMPLES = 5  # how many of what is wrong the report names
LEFT_OUT = (
    "a worker killed while its package's process lives on, and a worker frozen and woken (an old value can land late, #255)",
    "a connection to the database that goes silent without closing (a worker keeps its task too long, #256)",
    "a server frozen while it schedules (no other server takes over until its process ends, #257)",
    "a record that kills its worker every time (its delivery is left as being sent, #202; its event is tried for ever, #258)",
    "a destination that shows a posting late, and can only be searched (posted twice, #220)",
)


@dataclass(frozen=True)
class Change:
    """One change the shop made: in which of its systems, of which order, its number there, when, and the price it gave."""

    shop: str
    key: str
    version: int
    at: float
    price: int = 0


@dataclass(frozen=True)
class Decision:
    """One decision on what waited: the orders it covered, when it was sent to the hub, and whether it approved them."""

    keys: frozenset[str]
    at: float
    is_approved: bool


@dataclass(frozen=True)
class Failure:
    """One thing that went wrong on purpose: what, when, and when it was over."""

    what: str
    at: float
    over_at: float


@dataclass(frozen=True)
class Shop:
    """One of the shop's systems at the end: what changed in it, what took effect of it, and what it and the warehouse hold."""

    changes: Sequence[Change]
    effects: Sequence[Effect]
    has: Mapping[str, Mapping[str, Any]]
    arrived: Mapping[str, Mapping[str, Any]]
    sent: Sequence[tuple[float, int]]  # each request to the warehouse: when it came, and how many changes it had

    def since(self, at: float) -> Shop:
        """The same, with only what happened from then on."""
        return replace(
            self,
            changes=[each for each in self.changes if each.at >= at],
            effects=[each for each in self.effects if each.at >= at],
            sent=[each for each in self.sent if each[0] >= at],
        )


@dataclass(frozen=True)
class Record:
    """Everything a run wrote down."""

    seed: int
    minutes: float
    shops: Mapping[str, Shop]  # "webhook", "poll" and "comparison", by how the hub finds what changed
    decisions: Sequence[Decision]
    failures: Sequence[Failure]
    work_left: Mapping[str, int]  # what is still open or failed, by what it is
    measured_from: float = (
        0.0  # when the first copy had ended: what must be 0 counts it too, the rest of the report doesn't
    )
    given_up: int = 0  # polls and comparisons that lost their worker three times: the next one did their work
    tries: Sequence[int] = field(
        default_factory=tuple[int, ...]
    )  # how many tries each piece of work took that needed more than one
    big_price: int = 200  # a price that has to be approved


@dataclass(frozen=True)
class Count:
    """One line of the report: what is counted, how many, and examples. `must_be_0` for what fails the run."""

    name: str
    count: int
    must_be_0: bool = False
    examples: tuple[str, ...] = ()


@dataclass(frozen=True)
class Report:
    """What a run found: its counts, and its times in seconds."""

    seed: int
    minutes: float
    counts: tuple[Count, ...]
    usual_s: tuple[float, ...]  # from a change by webhook to its arrival, when nothing went wrong
    recovery_s: tuple[float, ...]  # from each failure until every webhook change that waited when it struck had arrived

    @property
    def passed(self) -> bool:
        """Whether nothing that must be 0 is more."""
        return not any(each.count for each in self.counts if each.must_be_0)


def lost(shop: Shop) -> list[str]:
    """The orders whose newest state in the shop is not what the warehouse holds, a removed one still there included."""
    return sorted(key for key in {*shop.has, *shop.arrived} if shop.has.get(key) != shop.arrived.get(key))


def unapproved(shop: Shop, decisions: Iterable[Decision], big_price: int) -> list[Effect]:
    """The effects that brought a big price nobody had approved since the order's price was last a small one.

    A decision counts from the moment it was sent: its answer may be lost with the server while it holds.
    """
    prices = {each.version: each.price for each in shop.changes}
    approved: defaultdict[str, list[float]] = defaultdict(list)
    for each in decisions:
        if each.is_approved:
            for key in each.keys:
                approved[key].append(each.at)
    small_at: dict[str, float] = {}  # when the order last arrived with a small price
    big: set[str] = set()  # the orders that have a big price at the warehouse
    found: list[Effect] = []
    for each in shop.effects:
        if each.version is None:
            continue
        if prices[each.version] < big_price:
            small_at[each.key] = each.at
            big.discard(each.key)
        elif each.key not in big:
            since = small_at.get(each.key, 0.0)
            if not any(since <= at <= each.at for at in approved[each.key]):
                found.append(each)
            big.add(each.key)
    return found


def arrivals(shop: Shop) -> dict[tuple[str, int], float]:
    """When each change arrived, itself or a newer one of its order in its place; none for one that never did."""
    effects: defaultdict[str, list[Effect]] = defaultdict(list)
    for each in shop.effects:
        effects[each.key].append(each)
    found: dict[tuple[str, int], float] = {}
    for change in shop.changes:
        for effect in effects[change.key]:
            if effect.version is not None and effect.version >= change.version:
                found[change.key, change.version] = effect.at
                break
    return found


def _waited_for_approval(shop: Shop, big_price: int) -> set[tuple[str, int]]:
    """The changes that waited for a person, or behind one that did: from a big price until the next small one of the order."""
    found: set[tuple[str, int]] = set()
    is_big: set[str] = set()
    for each in shop.changes:
        if each.price >= big_price:
            is_big.add(each.key)
        if each.key in is_big:
            found.add((each.key, each.version))
        if each.price < big_price:
            is_big.discard(each.key)
    return found


def times(shop: Shop, failures: Sequence[Failure], big_price: int) -> tuple[list[float], list[float]]:
    """The usual seconds from a change to its arrival, and each failure's until all that waited then had arrived.

    Changes that waited for approval are left out: they wait for a person, not for the hub.
    """
    arrived, held = arrivals(shop), _waited_for_approval(shop, big_price)
    waits = [
        (each.at, arrived[each.key, each.version])
        for each in shop.changes
        if (each.key, each.version) in arrived and (each.key, each.version) not in held
    ]
    usual = [
        end - start for start, end in waits if not any(each.at <= end and start <= each.over_at for each in failures)
    ]
    recovery: list[float] = []
    for failure in failures:
        ends = [end for start, end in waits if start <= failure.over_at and end >= failure.at]
        recovery.append(max(ends) - failure.at if ends else 0.0)
    return usual, recovery


def _named(effects: Sequence[Effect]) -> tuple[str, ...]:
    """The first of these effects as the report names them."""
    return tuple(f"{each.route} order {each.key} change {each.version}" for each in effects[:EXAMPLES])


def judged(record: Record) -> Report:
    """The report of what a run wrote down."""
    shops = record.shops
    missing = [f"{name} order {key}" for name, shop in shops.items() for key in lost(shop)]
    twice = [each for shop in shops.values() for each in doubled(shop.effects)]
    late = [each for shop in shops.values() for each in backwards(shop.effects)]
    sent_unapproved = unapproved(shops["webhook"], record.decisions, record.big_price)
    measured = {name: shop.since(record.measured_from) for name, shop in shops.items()}
    effects = sum(len(shop.effects) for shop in measured.values())
    arrived = {name: {(each.key, each.version) for each in shop.effects} for name, shop in measured.items()}
    skipped = sum(
        (each.key, each.version) not in arrived[each.shop] for shop in measured.values() for each in shop.changes
    )
    usual, recovery = times(measured["webhook"], record.failures, record.big_price)
    left = tuple(f"{count} {what}" for what, count in record.work_left.items())
    counts = (
        Count("Lost", len(missing), True, tuple(missing[:EXAMPLES])),
        Count("Doubled", len(twice), True, _named(twice)),
        Count("Sent without approval", len(sent_unapproved), True, _named(sent_unapproved)),
        Count("Backwards", len(late), True, _named(late)),
        Count("Stuck", sum(record.work_left.values()), True, left),
        Count("Changes made", sum(len(shop.changes) for shop in measured.values())),
        Count("Arrived", effects),
        Count("Skipped for a newer one", skipped),
        Count("Sent again", sum(count for shop in measured.values() for _at, count in shop.sent) - effects),
        Count("Approved or rejected", len(record.decisions)),
        Count("Failures", len(record.failures), examples=tuple(sorted({each.what for each in record.failures}))),
        Count("Retried", len(record.tries), examples=(f"{max(record.tries)} tries at most",) if record.tries else ()),
        Count("Polls and comparisons given up, done by the next", record.given_up),
    )
    return Report(record.seed, record.minutes, counts, tuple(usual), tuple(recovery))


def percentiles(seconds: Sequence[float]) -> dict[str, float] | None:
    """The median, the 95th of 100 and the longest of these times; None of none."""
    if not seconds:
        return None
    ordered = sorted(seconds)
    last = ordered[min(len(ordered) - 1, round(0.95 * (len(ordered) - 1)))]
    return {"median": round(statistics.median(ordered), 1), "p95": round(last, 1), "longest": round(ordered[-1], 1)}


def format_report(report: Report) -> str:
    """The report as text a person reads."""
    lines = [
        f"Durability run of {report.minutes:g} minutes, seed {report.seed}: " + ("PASS" if report.passed else "FAIL")
    ]
    for each in report.counts:
        verdict = "" if not each.must_be_0 else ("  ok" if each.count == 0 else "  FAIL: must be 0")
        examples = f"  ({'; '.join(each.examples)})" if each.examples else ""
        lines.append(f"  {each.name:<50}{each.count:>9}{verdict}{examples}")
    for name, seconds in (("Usual delay", report.usual_s), ("Recovery", report.recovery_s)):
        if (found := percentiles(seconds)) is not None:
            lines.append(
                f"  {name + ', in seconds':<50}median {found['median']}, 95 in 100 {found['p95']}, longest {found['longest']}"
            )
    lines += ["Left out, as the product has a known fault there:", *(f"  - {each}" for each in LEFT_OUT)]
    return "\n".join(lines)


def report_json(report: Report) -> str:
    """The same report as JSON."""
    return json.dumps(
        {
            "passed": report.passed,
            "seed": report.seed,
            "minutes": report.minutes,
            "counts": {each.name: each.count for each in report.counts},
            "examples": {each.name: list(each.examples) for each in report.counts if each.examples},
            "usual_s": percentiles(report.usual_s),
            "recovery_s": percentiles(report.recovery_s),
            "left_out": list(LEFT_OUT),
        },
        indent=2,
    )
