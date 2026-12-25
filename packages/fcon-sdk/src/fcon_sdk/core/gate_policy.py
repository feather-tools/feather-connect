"""A route's approval policy: what its flow and its operator say, as one (approval-gate, design decision 5).

The flow and the operator both say it as settings, each one line of text: the mode, the group, the
mass-delete limits, and a rule per name, `approval-rule.<name>`. `policy_in_force` puts the
operator's over the flow's, and applies the stricter of the two where the flow requires its own.
The worker and the in-memory engine judge a delivery by the policy, with `fcon_sdk.core.gate`'s
rules; its `fingerprint` tells whether a delivery was judged under the same one. Every line given
here was checked when it was set or recorded. Pure: never reads a database.
"""

import hashlib
import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal, cast

from fcon_sdk.core.gate import (
    FlowCode,
    MassDelete,
    Mode,
    Off,
    Rule,
    read_mode,
    read_rule,
    stricter_limits,
    stricter_rule,
)

MODE = "approval"
GROUP = "approval-group"
NUMBER = "mass-delete-number"
SHARE = "mass-delete-share"
WHEN = "mass-delete-when"
LEAST = "mass-delete-least"
LIMITS = (NUMBER, SHARE, WHEN, LEAST)
RULE = "approval-rule."  # then the rule's name

BY_SLICE = "slice"  # the group that is a slice; any other names a field
LONGEST_GROUP = 100  # characters
WHAT_A_GROUP_IS = f"slice, or the name of a field of at most {LONGEST_GROUP} characters, such as department"
NOT_SET = "none"  # a limit that is not set
MOST_RECORDS = 999_999_999  # the largest number of records a limit takes, as every count setting

_RULE_NAME = re.compile(r"[a-z][a-z0-9-]{0,63}")
WHAT_A_RULE_NAME_IS = "a letter, then up to 63 of a-z, 0-9 and -, such as price-moves"

_SHARE = re.compile(r"(\d{1,3}(?:\.\d{1,10})?) *%", re.ASCII)
WHAT_A_SHARE_IS = "a percentage from 0% to 100%, such as 10%"


def is_rule_name(name: str) -> bool:
    """Whether a rule can have this name, the end of its setting's."""
    return _RULE_NAME.fullmatch(name) is not None


def is_group(text: str) -> bool:
    """Whether a text can say what waits together: `slice`, or what could be a field's name, one line and not too long."""
    return bool(text.strip()) and text.isprintable() and len(text) <= LONGEST_GROUP


def read_share(text: str) -> Decimal | None:
    """The percentage a text such as `10%` spells; None when it is not one from 0% to 100%."""
    found = _SHARE.fullmatch(text.strip())
    share = None if found is None else Decimal(found[1])
    return share if share is not None and share <= 100 else None


def share_text(share: Decimal) -> str:
    """A percentage without zeros that say nothing: `10%`, `12.5%`."""
    return f"{share.normalize():f}%"


def limit_lines(limits: MassDelete) -> dict[str, str]:
    """The mass-delete limits as their settings' values."""
    return {
        NUMBER: NOT_SET if limits.number is None else str(limits.number),
        SHARE: NOT_SET if limits.percent is None else share_text(limits.percent),
        WHEN: limits.when,
        LEAST: str(limits.least),
    }


def read_limits(lines: Mapping[str, str]) -> MassDelete:
    """The mass-delete limits their settings' values spell."""
    number, share = lines[NUMBER], lines[SHARE]
    return MassDelete(
        number=None if number == NOT_SET else int(number),
        percent=None if share == NOT_SET else read_share(share),
        when=cast(Literal["either", "both"], lines[WHEN]),
        least=int(lines[LEAST]),
    )


DEFAULTS: Mapping[str, str] = {MODE: "exceptions", GROUP: BY_SLICE, **limit_lines(MassDelete())}
"""What applies where neither the flow nor the operator says anything: only a mass delete waits."""


@dataclass(frozen=True)
class Required:
    """What the flow's designer marked required, which an operator may only make stricter: rules by name, and the limits."""

    rules: frozenset[str] = frozenset()
    mass_delete: bool = False

    def as_json(self) -> dict[str, object]:
        """As a route's definition in the catalog keeps it."""
        return {"rules": sorted(self.rules), "mass_delete": self.mass_delete}

    @classmethod
    def from_json(cls, written: Mapping[str, object] | None) -> Required:
        """What a definition says is required; nothing, when it says nothing."""
        if written is None:
            return cls()
        return cls(frozenset(cast(Iterable[str], written["rules"])), bool(written["mass_delete"]))


@dataclass(frozen=True)
class NamedRule:
    """A rule of a policy, and whether it is required, so holds in every mode."""

    rule: Rule
    is_required: bool


@dataclass(frozen=True)
class Policy:
    """What waits on a route, as it applies now: its mode, its group (`slice`, or a field), its limits and its rules.

    The rules are by name, in the order of their names; one switched off is not among them. In the
    modes `never` and `watch` only what is required holds: a rule's `is_required`, `limits_required`.
    """

    mode: Mode
    group: str
    limits: MassDelete
    limits_required: bool
    rules: Mapping[str, NamedRule]

    @property
    def fingerprint(self) -> str:
        """A hash of all the policy says, the same for the same policy however it came about."""
        said = {
            "mode": self.mode,
            "group": self.group,
            "limits": limit_lines(self.limits),
            "limits_required": self.limits_required,
            "rules": {name: [str(each.rule), each.is_required] for name, each in self.rules.items()},
        }
        return hashlib.sha256(json.dumps(said, sort_keys=True).encode()).hexdigest()


def has_lapsed(setting: str, line: str, flow: Mapping[str, str]) -> bool:
    """Whether an operator's `line` changes a precondition the flow has no more, so says nothing now (owner, 23-Dec-2026)."""
    return (
        setting.startswith(RULE)
        and isinstance(read_rule(line), FlowCode)
        and not isinstance(read_rule(flow.get(setting, "off")), FlowCode)
    )


def policy_in_force(flow: Mapping[str, str], operator: Mapping[str, str], required: Required) -> Policy:
    """The policy the flow's settings and the operator's over them make, the stricter where the flow requires its own.

    Settings about anything else may be among them. So a new version of the flow that asks for
    more is never undercut by what an operator set before it. What an operator set of a precondition
    the flow no longer has is left out (`has_lapsed`).
    """
    operator = {setting: line for setting, line in operator.items() if not has_lapsed(setting, line, flow)}
    chosen = {**DEFAULTS, **flow, **operator}
    limits = read_limits(chosen)
    if required.mass_delete:
        limits = stricter_limits(read_limits({**DEFAULTS, **flow}), limits)
    named = {
        name: NamedRule(
            _rule_in_force(RULE + name, flow, operator, is_required=name in required.rules), name in required.rules
        )
        for name in sorted(setting.removeprefix(RULE) for setting in chosen if setting.startswith(RULE))
    }
    return Policy(
        mode=read_mode(chosen[MODE]),
        group=chosen[GROUP],
        limits=limits,
        limits_required=required.mass_delete,
        rules={name: each for name, each in named.items() if not isinstance(each.rule, Off)},
    )


def _rule_in_force(setting: str, flow: Mapping[str, str], operator: Mapping[str, str], *, is_required: bool) -> Rule:
    """The rule of one setting: the operator's, else the flow's; the stricter of the two when it is required."""
    if setting not in operator:
        return read_rule(flow[setting])
    if is_required:
        return stricter_rule(read_rule(flow[setting]), read_rule(operator[setting]))
    return read_rule(operator[setting])
