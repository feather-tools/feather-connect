"""What a flow's designer says must wait for a person: `Approval`, `Rule`, `MassDelete` (approval-gate, design decision 5).

Given to a route as `Route(destination, approval=...)`. A precondition, a function of the flow's own
that says whether a change must wait, is attached with `@route.needs_approval`. They become the
route's settings in the catalog, one line of text each, which an operator can change; what is
marked required can only be made stricter. Checked when they are made, as every declaration is.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Literal, cast

from fcon_sdk.core import gate
from fcon_sdk.core.gate import FlowCode, Mode, ModeError, RuleError, Scope, read_mode, read_rule
from fcon_sdk.core.gate_policy import (
    GROUP,
    MODE,
    MOST_RECORDS,
    RULE,
    WHAT_A_GROUP_IS,
    WHAT_A_RULE_NAME_IS,
    WHAT_A_SHARE_IS,
    Required,
    is_group,
    is_rule_name,
    limit_lines,
    read_share,
)
from fcon_sdk.errors import FlowCodeError
from fcon_sdk.values import is_count

type Check = Callable[..., object]
"""A precondition's function: `fn(change)`, the change as the route would send it; true when a person must approve it."""

_SCOPES = ("change", "group", "delivery")


@dataclass(frozen=True)
class Rule:
    """One rule, as the line of text an operator would type: `Rule("price below 1.00", required=True)`.

    A required one holds in every mode, and an operator can make it stricter, never looser or off.
    """

    line: str
    required: bool = False


@dataclass(frozen=True)
class MassDelete:
    """What a mass delete is: over `number` records, over `share` of what the destination has in the slice, or both.

    `when` says whether passing "either" is enough or "both" are needed; a limit of None is not
    set. Fewer deletes than `least` never wait.
    """

    number: int | None = 100
    share: str | None = "10%"
    when: Literal["either", "both"] = "either"
    least: int = 10
    required: bool = False

    def __post_init__(self) -> None:
        records = f"a whole number from 0 to {MOST_RECORDS}"
        if self.number is not None and not _is_records(self.number):
            raise _bad_limit("number", self.number, f"{records}, or None")
        share = cast(object, self.share)  # the code that made it is not type-checked
        if share is not None and (not isinstance(share, str) or read_share(share) is None):
            raise _bad_limit("share", share, f"{WHAT_A_SHARE_IS}, or None")
        if self.when not in ("either", "both"):
            raise _bad_limit("when", self.when, '"either" or "both"')
        if not _is_records(self.least):
            raise _bad_limit("least", self.least, records)

    def settings(self) -> dict[str, str]:
        """The limits as the route's settings."""
        percent = None if self.share is None else read_share(self.share)
        return limit_lines(gate.MassDelete(self.number, percent, self.when, self.least))


def _is_records(value: object) -> bool:
    """Whether a limit's value is a number of records."""
    return is_count(value, least=0) and cast(int, value) <= MOST_RECORDS


def _bad_limit(name: str, value: object, expected: str) -> FlowCodeError:
    """The refusal of one mass-delete limit."""
    return FlowCodeError("bad-mass-delete", "MassDelete", f"{name} is {value!r}", f"Give {name} as {expected}.")


@dataclass(frozen=True)
class Approval:
    """What waits on a route: its mode, its group, what a mass delete is, and its rules, each by its name.

    What is left out is the product's default: in the mode "exceptions", only a mass delete and
    what a rule matches wait. `group` is "slice" or a field, and is what waits together in the mode
    "by-group" or under a rule that holds its group. A rule is its line of text, or a `Rule` to
    mark it required::

        Approval(rules={"price-moves": "price moves over 30%", "no-free-items": Rule("price below 1.00", required=True)})
    """

    mode: Mode | Literal["always", "per-record"] | None = None
    group: str | None = None
    mass_delete: MassDelete | None = None
    rules: Mapping[str, str | Rule] = field(default_factory=dict[str, str | Rule])

    def __post_init__(self) -> None:
        if self.mode is not None:
            object.__setattr__(self, "mode", _checked_mode(self.mode))
        group = cast(object, self.group)  # the code that made it is not type-checked
        if group is not None and not (isinstance(group, str) and is_group(group)):
            raise FlowCodeError("bad-approval-group", "Approval", f"the group is {group!r}", f"Give {WHAT_A_GROUP_IS}.")
        object.__setattr__(self, "rules", {name: _checked_rule(name, rule) for name, rule in self.rules.items()})

    def settings(self) -> dict[str, str]:
        """What it says, as the route's settings; nothing for what is left out."""
        said: dict[str, str] = {}
        if self.mode is not None:
            said[MODE] = self.mode
        if self.group is not None:
            said[GROUP] = self.group.strip()
        if self.mass_delete is not None:
            said |= self.mass_delete.settings()
        return said | {RULE + name: each.line for name, each in self._rules()}

    def required(self) -> Required:
        """What it marks required."""
        rules = frozenset(name for name, each in self._rules() if each.required)
        return Required(rules, self.mass_delete is not None and self.mass_delete.required)

    def _rules(self) -> list[tuple[str, Rule]]:
        """Its rules, each a `Rule` once the approval is made."""
        return list(cast(Mapping[str, Rule], self.rules).items())


def _checked_mode(mode: object) -> Mode:
    """The mode a value names, an earlier version's included; refused when it names none."""
    try:
        return read_mode(cast(str, mode))
    except ModeError:
        raise FlowCodeError(
            "bad-approval-mode",
            "Approval",
            f"{mode!r} is not an approval mode",
            f"Give one of {', '.join(gate.MODES)}, or an Approval(...).",
        ) from None


def _checked_name(name: object) -> str:
    """`name`, when a rule can have it."""
    if not isinstance(name, str) or not is_rule_name(name):
        raise FlowCodeError(
            "bad-rule-name", f"rule {name}", f"{name!r} cannot name a rule", f"A rule's name is {WHAT_A_RULE_NAME_IS}."
        )
    return name


def _checked_rule(name: object, given: str | Rule) -> Rule:
    """The rule given under a name, its line in its one spelling."""
    where = f"rule {_checked_name(name)}"
    rule = given if isinstance(given, Rule) else Rule(given)
    line = cast(object, rule.line)  # the code that made it is not type-checked
    try:
        read = read_rule(line) if isinstance(line, str) else None
    except RuleError:
        read = None
    is_long = isinstance(line, str) and len(line if read is None else str(read)) > gate.LONGEST_RULE
    if read is None or is_long:
        said = f"at most {gate.LONGEST_RULE} characters" if is_long else gate.WHAT_A_RULE_IS
        raise FlowCodeError("bad-rule", where, f"{line!r} is not a rule", f"A rule is {said}.")
    if isinstance(read, FlowCode):
        raise FlowCodeError(
            "bad-rule",
            where,
            "the rule has no function to ask",
            "Leave it out of rules, and attach the function that decides with @route.needs_approval.",
        )
    return Rule(str(read), rule.required)


@dataclass(frozen=True)
class Precondition:
    """A function of the flow's own that says whether a person must approve a change, as a rule of its route."""

    function: Check
    hold: Scope = "change"
    required: bool = False

    def __post_init__(self) -> None:
        if self.hold not in _SCOPES:
            raise FlowCodeError(
                "bad-hold",
                f"precondition {self.function.__name__}",
                f"hold is {self.hold!r}",
                f"Give one of {', '.join(_SCOPES)}.",
            )

    @property
    def name(self) -> str:
        """Its rule's name, its function's with hyphens: `clearance_items` is the rule `clearance-items`."""
        return _checked_name(self.function.__name__.replace("_", "-"))

    @property
    def line(self) -> str:
        """Its rule's line."""
        return str(FlowCode(scope=self.hold))


def approval_settings(approval: Approval | None, preconditions: Mapping[str, Precondition]) -> dict[str, str]:
    """What a route's flow says of approval, as the route's settings, its preconditions a rule each."""
    said = {} if approval is None else approval.settings()
    return said | {RULE + name: each.line for name, each in preconditions.items()}


def approval_required(approval: Approval | None, preconditions: Mapping[str, Precondition]) -> Required:
    """What a route's flow marks required, its preconditions included."""
    said = Required() if approval is None else approval.required()
    return Required(said.rules | {name for name, each in preconditions.items() if each.required}, said.mass_delete)
