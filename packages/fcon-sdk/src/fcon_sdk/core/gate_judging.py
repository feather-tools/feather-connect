"""What waits of a delivery under its route's policy (approval-gate, design decisions 2 and 4; `fcon_core`).

A sender asks in this order. `judges_pieces` and `needs_whole` say whether the delivery has to be
judged at all, and whether as a whole before its first write: a mass delete, a rule holding a group
or the delivery, and a route that replaces slices can't be told from one block. For that a `Tally`
is given each piece, then what the destination has (`Holdings`), and gives the `Verdict`. `judge`
then says of each piece whether it waits, and why. The rules of one change are `core.gate`'s, the
policy is `core.gate_policy`'s. Shared by the server's senders and the in-memory engine. `Apart` counts,
for a rule an operator tries, what each rule would hold of a delivery were it the only one. Pure:
never reads a database, never asks a destination, and never logs, since a reason holds record values.
"""

import hashlib
from collections import Counter
from collections.abc import Container, Iterator, Mapping
from dataclasses import dataclass, field, replace
from typing import cast

from fcon_sdk.core.fingerprints import canonical_json
from fcon_sdk.core.gate import (
    AnyOf,
    Changes,
    FlowCode,
    MassDelete,
    Moves,
    NoRecord,
    OutOfBounds,
    Piece,
    Rule,
    Scope,
    why_held,
    why_mass_delete,
)
from fcon_sdk.core.gate_policy import BY_SLICE, MOST_RECORDS, NamedRule, Policy

MASS_DELETE = "mass delete"  # named as a rule is; its space keeps it apart from every rule a person names
NOT_KNOWN_HOW_MANY = "how many records it would delete is not known"
EVERY_DELIVERY = "every delivery needs approval"

HOLDS_ONLY_WHAT_IS_REQUIRED = frozenset({"never", "watch"})  # the modes in which only what is required holds
_HOLDS_EACH = frozenset({"every-record", "by-group"})  # the modes in which each change waits, whole deliveries aside


def _rules_in_force(policy: Policy) -> Iterator[tuple[str, NamedRule]]:
    """The rules asked of each piece, by name: all of them, but with no approval only those required."""
    for name, named in policy.rules.items():
        if policy.mode != "never" or named.is_required:
            yield name, named


def _holds(policy: Policy, *, is_required: bool) -> bool:
    """Whether a rule, or the limits, hold what they match; in the mode `watch` one not required only counts it."""
    return is_required or policy.mode not in HOLDS_ONLY_WHAT_IS_REQUIRED


def _scope(group: str, rule: Rule) -> Scope:
    """How much the rule holds on a route of this group; a delivery is of one slice, so the slice's group is all of it."""
    return "delivery" if rule.scope == "group" and group == BY_SLICE else rule.scope


def _holds_every_delivery(policy: Policy) -> bool:
    """Whether every delivery waits whole, whatever is in it."""
    return policy.mode == "every-delivery" or (policy.mode == "by-group" and policy.group == BY_SLICE)


def _groups_by_field(policy: Policy) -> bool:
    """Whether a change may wait because of its group, a field's value."""
    if policy.group == BY_SLICE:
        return False
    return policy.mode == "by-group" or any(each.rule.scope == "group" for _, each in _rules_in_force(policy))


def asks(policy: Policy) -> frozenset[str]:
    """The names of the flow's own preconditions to ask of each piece: those in force, never one switched off."""
    return frozenset(name for name, each in _rules_in_force(policy) if isinstance(each.rule, FlowCode))


def needs_current(policy: Policy) -> bool:
    """Whether what the destination has must be known before a piece is judged: a rule compares with it.

    A group told by a field needs it too, since a delete may carry no record.
    """
    return any(_compares(each.rule) for _, each in _rules_in_force(policy)) or _groups_by_field(policy)


def whole_needs_current(policy: Policy, *, replaces_slices: bool) -> bool:
    """Whether judging the whole delivery must know what the destination has, not each block alone.

    Only where a rule that compares holds its group or the delivery, a group is told by a field, or the
    route replaces slices, where any match holds the whole: a comparing rule that holds only its change
    is judged block by block anyway, so the whole pass reads nothing for it (owner, 24-Dec-2026; a call
    budget sees no progress in that pass).
    """
    if replaces_slices or _groups_by_field(policy):
        return needs_current(policy)
    return any(
        _compares(each.rule) and _scope(policy.group, each.rule) != "change" for _, each in _rules_in_force(policy)
    )


def _compares(rule: Rule) -> bool:
    """Whether the rule compares a change with what the destination has."""
    return isinstance(rule, Moves | Changes) or (isinstance(rule, AnyOf) and rule.what != "delete")


def judges_pieces(policy: Policy) -> bool:
    """Whether each piece has to be looked at: a rule may match it, to hold or to count, or each waits."""
    return policy.mode in _HOLDS_EACH or any(True for _ in _rules_in_force(policy))


def can_be_mass_delete(policy: Policy, at_most: int) -> bool:
    """Whether a delivery that deletes `at_most` records may be a mass delete the policy holds or counts.

    The destination has at least the records deleted there, so the largest share they can be is all.
    Where every change waits anyway, nothing more would.
    """
    if policy.mode in _HOLDS_EACH or (policy.mode == "never" and not policy.limits_required):
        return False
    return why_mass_delete(policy.limits, at_most, at_most) is not None


def needs_whole(policy: Policy, at_most: int | None, *, replaces_slices: bool) -> bool:
    """Whether the delivery must be judged whole before anything of it is sent (design decision 2).

    `at_most` is the most records it could delete; None when that is not known.
    """
    if _holds_every_delivery(policy) or can_be_mass_delete(policy, MOST_RECORDS if at_most is None else at_most):
        return True
    return any(
        _holds(policy, is_required=each.is_required)
        and (replaces_slices or _scope(policy.group, each.rule) != "change")
        for _, each in _rules_in_force(policy)
    )


def group_digest(value: object) -> str:
    """What a group is told by outside the kept changes: a hash of its value, which is record data. None for no value."""
    return hashlib.sha256(canonical_json([value]).encode()).hexdigest()


def _group_of(group: str, piece: Piece) -> str:
    """The digest of the piece's group: the field's value it sends, else the one its record has at the destination."""
    current: Mapping[str, object] = {} if isinstance(piece.current, NoRecord) else piece.current
    return group_digest({**current, **(piece.record or {})}.get(group))


def waiting_group(policy: Policy, piece: Piece, waiting: Container[str]) -> str | None:
    """The digest of the piece's group when it is one of those `waiting` already, whatever the mode is now; else None.

    The piece then waits behind it (design decision 7).
    """
    if policy.group == BY_SLICE:
        return None
    digest = _group_of(policy.group, piece)
    return digest if digest in waiting else None


@dataclass(frozen=True)
class Verdict:
    """What judging a whole delivery decided: kept with the delivery, and audited, so it never holds a record's value.

    `is_whole` says the delivery waits as one, `why` being the reason. `mass_delete` says why its
    deletes are too many; `groups` are the groups that wait, by their digest, each with the rule's name.
    """

    is_whole: bool = False
    why: str | None = None
    mass_delete: str | None = None
    groups: Mapping[str, str] = field(default_factory=dict[str, str])

    def as_json(self) -> dict[str, object]:
        """As the delivery's row keeps it."""
        return {
            "is_whole": self.is_whole,
            "why": self.why,
            "mass_delete": self.mass_delete,
            "groups": dict(self.groups),
        }

    @classmethod
    def from_json(cls, kept: Mapping[str, object]) -> Verdict:
        """The verdict a delivery's row keeps."""
        return cls(
            bool(kept["is_whole"]),
            cast(str | None, kept["why"]),
            cast(str | None, kept["mass_delete"]),
            cast(dict[str, str], kept["groups"]),
        )


@dataclass(frozen=True)
class Judged:
    """What the policy says of one piece: whether it waits, by which rule and why, and every rule it matched.

    `rule` is the rule's name and `line` its text, which holds no record's value; `why` holds the
    values that matched. None of them where the mode alone, or another change of its group, makes
    it wait, but for the rule of that group. `group` is its digest, when the piece waits as part of it.
    """

    waits: bool = False
    rule: str | None = None
    line: str | None = None
    why: str | None = None
    group: str | None = None
    matched: tuple[str, ...] = ()


def _with_absent_cleared(rule: Rule, piece: Piece) -> Piece:
    """The piece with the rule's field sent empty when it is not sent: where a slice is replaced, it is cleared (decision 6)."""
    if (
        piece.op == "delete"
        or not isinstance(rule, Moves | Changes | OutOfBounds)
        or rule.field in (piece.record or {})
    ):
        return piece
    return replace(piece, record={**(piece.record or {}), rule.field: None})


@dataclass(frozen=True)
class _Match:
    """A rule that matched a piece, why, and how much it holds; None when it only counts."""

    name: str
    rule: Rule
    why: str
    holds: Scope | None


def _matches(policy: Policy, piece: Piece, *, clears_absent: bool) -> list[_Match]:
    """The rules in force that match the piece, in the order of their names."""
    found: list[_Match] = []
    for name, each in _rules_in_force(policy):
        why = why_held(name, each.rule, _with_absent_cleared(each.rule, piece) if clears_absent else piece)
        if why is not None:
            holds = _scope(policy.group, each.rule) if _holds(policy, is_required=each.is_required) else None
            found.append(_Match(name, each.rule, why, holds))
    return found


def judge(policy: Policy, verdict: Verdict, piece: Piece, *, clears_absent: bool = False) -> Judged:
    """What the policy says of one piece, once the delivery's own `verdict` is known, where it needed one.

    A delete of a mass delete says so before any rule that holds it too. `clears_absent` is true on a
    route that replaces slices, where a field the piece doesn't send is cleared.
    """
    matches = _matches(policy, piece, clears_absent=clears_absent)
    matched = tuple(each.name for each in matches)
    is_mass_deleted = verdict.mass_delete is not None and piece.op == "delete"
    if is_mass_deleted:
        matched = (MASS_DELETE, *matched)
    group = _group_of(policy.group, piece) if _groups_by_field(policy) else None
    if policy.mode != "by-group" and group not in verdict.groups:
        group = None
    if is_mass_deleted and _holds(policy, is_required=policy.limits_required):
        return Judged(True, MASS_DELETE, verdict.mass_delete, verdict.mass_delete, group, matched)
    holding = next((each for each in matches if each.holds is not None), None)
    if holding is not None:
        return Judged(True, holding.name, str(holding.rule), holding.why, group, matched)
    if group is not None and group in verdict.groups:
        name = verdict.groups[group]
        return Judged(True, name, str(policy.rules[name].rule), None, group, matched)
    if verdict.is_whole or policy.mode in _HOLDS_EACH:
        return Judged(True, group=group, matched=matched)
    return Judged(matched=matched)


# A record a slice's replacement leaves out: a delete of what is there, its content not read.
_LEFT_OUT = Piece("delete", None, NoRecord.NOT_KNOWN)


@dataclass(frozen=True)
class Holdings:
    """What the destination has of the delivery's slice, as far as the route sent it: how many source records.

    On a route that replaces slices, `keys` are their source keys. `count` is None when it is no
    longer known what was sent.
    """

    count: int | None
    keys: frozenset[str] = frozenset()


class Tally:
    """What judging a whole delivery has seen so far: each piece is added, then `verdict` decides."""

    def __init__(self, policy: Policy, *, replaces_slices: bool) -> None:
        self._policy = policy
        self._replaces_slices = replaces_slices
        self._deleted: set[str] = set()
        self._sent: set[str] = set()
        self._groups: dict[str, str] = {}
        self._whole_by: str | None = None

    def add(self, key: str, piece: Piece) -> None:
        """Counts one piece of the source record `key`; records are counted, not the pieces they are split into."""
        (self._deleted if piece.op == "delete" else self._sent).add(key)
        self._add_matches(piece)

    def _add_matches(self, piece: Piece) -> None:
        """Notes what the rules matching `piece` hold: the whole delivery, or the piece's group."""
        for match in _matches(self._policy, piece, clears_absent=self._replaces_slices):
            if match.holds == "delivery" or (match.holds is not None and self._replaces_slices):
                self._whole_by = self._whole_by or match.name
            elif match.holds == "group":
                self._groups.setdefault(_group_of(self._policy.group, piece), match.name)

    def removed(self, holdings: Holdings) -> frozenset[str]:
        """The source keys a slice's replacement leaves out, which the destination then no longer has.

        One the replacement deletes outright is its delete, not also left out (adversarial review, round 4).
        """
        return holdings.keys - self._sent - self._deleted if self._replaces_slices else frozenset()

    def why_mass_delete(self, limits: MassDelete, holdings: Holdings) -> str | None:
        """Why the deletes added, those of records left out among them, are a mass delete by these limits; None when they aren't.

        None too when it is no longer known how many records the destination has.
        """
        gone = self.removed(holdings) | (self._deleted & holdings.keys) if self._replaces_slices else self._deleted
        return None if holdings.count is None else why_mass_delete(limits, len(gone), holdings.count)

    def verdict(self, holdings: Holdings) -> Verdict:
        """What waits, once every piece was added."""
        policy = self._policy
        limits_hold = _holds(policy, is_required=policy.limits_required)
        limits_say = policy.mode != "never" or policy.limits_required
        mass_delete = self.why_mass_delete(policy.limits, holdings) if limits_say else None
        if holdings.count is None and limits_hold and policy.limits.ways():
            # Said whatever else holds it, so an approver must give a reason (Codex review, round 1).
            mass_delete = NOT_KNOWN_HOW_MANY
        if self.removed(holdings):
            # A record left out is deleted, so a rule about deletes judges it too (Codex review, round 2).
            self._add_matches(_LEFT_OUT)
        why = self._why_whole(mass_delete if limits_hold else None)
        return Verdict(why is not None, why, mass_delete, self._groups)

    def _why_whole(self, mass_delete: str | None) -> str | None:
        """Why the delivery waits as one, in words that hold no record's value; None when it does not."""
        waits_anyway = _holds_every_delivery(self._policy)
        if mass_delete is not None and (self._replaces_slices or waits_anyway):
            return mass_delete
        if self._whole_by is not None:
            return f"a change matches the rule {self._whole_by}"
        return EVERY_DELIVERY if waits_anyway else None


@dataclass(frozen=True)
class HeldAlone:
    """How many changes a rule would hold by itself; `not_compared` counts those it can't be told of.

    What the destination had of them is not known, so a rule that compares would hold them for that alone.
    """

    changes: int
    not_compared: int


class Apart:
    """What each rule would hold of a delivery were it the only one: each piece is added once, then `held` counts.

    As a policy of only that rule would, in a mode in which what a rule matches waits. For rules of what is
    sent and what is there: the flow's own code can't be asked again.
    """

    def __init__(self, rules: Mapping[str, Rule], group: str, *, replaces_slices: bool) -> None:
        self._rules = rules
        self._group = group
        self._scopes = {name: "delivery" if replaces_slices else _scope(group, rule) for name, rule in rules.items()}
        self._by_group = "group" in self._scopes.values()
        self._replaces_slices = replaces_slices
        self._keys: set[str] = set()
        self._pieces: Counter[str | None] = Counter()
        self._matched: dict[str, Counter[str | None]] = {name: Counter() for name in rules}
        self._untold: dict[str, Counter[str | None]] = {name: Counter() for name in rules}

    def add(self, key: str, piece: Piece) -> None:
        """Judges one piece of the source record `key` by every rule."""
        group = _group_of(self._group, piece) if self._by_group else None
        self._keys.add(key)
        self._pieces[group] += 1
        for name, rule in self._rules.items():
            if why_held(name, rule, _with_absent_cleared(rule, piece) if self._replaces_slices else piece) is not None:
                is_untold = piece.current is NoRecord.NOT_KNOWN and isinstance(rule, Moves | Changes)
                (self._untold if is_untold else self._matched)[name][group] += 1

    def held(self, holdings: Holdings) -> dict[str, HeldAlone]:
        """What each rule would hold, by its name; a record the slice's replacement leaves out is a delete too."""
        left_out = len(holdings.keys - self._keys) if self._replaces_slices else 0
        return {
            name: HeldAlone(self._held(name, rule, left_out), self._untold[name].total())
            for name, rule in self._rules.items()
        }

    def _held(self, name: str, rule: Rule, left_out: int) -> int:
        """How many changes the rule holds, with all that waits because of them."""
        matched, untold, scope = self._matched[name], self._untold[name], self._scopes[name]
        if not matched and not (left_out and why_held(name, rule, _LEFT_OUT) is not None):
            return 0
        if scope == "delivery":
            return self._pieces.total() - untold.total() + left_out
        if scope == "group":
            return sum(self._pieces[group] - untold[group] for group in matched)
        return matched.total()
