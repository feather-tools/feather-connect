"""The boxes of a route's What waits page: every delete, every new record, every update, and each flow's own check (approval-ticks, decision 2).

A box is a view over the route's rules, not a setting of its own: it is ticked when a rule of its kind
holds now, whatever the rule's name. `boxes` reads them from the settings in force, and `changes_of`
gives the fewest setting changes that make the boxes as an operator ticked them: ticking turns back on
the flow's rule of that kind that the operator switched off, or else sets the rule named after the box
(`approval-rule.any-delete`, or `-2` and up while that name holds another rule), never replacing a rule
of another kind; a new scope is set on every rule of the kind; unticking clears an operator's value where the flow's own holds nothing
of the kind, and switches off the flow's own. Pure: the settings service makes each change.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace

from fcon_sdk.core.gate import AnyOf, FlowCode, Off, Rule, Scope, Sent, read_rule
from fcon_sdk.core.gate_policy import RULE
from fcon_server.catalog.operator_settings import InForce, Layer

type Change = tuple[str, str | None]
"""A setting and its new value; None clears the operator's."""

_ANY: tuple[tuple[Sent, str], ...] = (
    ("delete", "Every delete"),
    ("new", "Every new record"),
    ("update", "Every update"),
)
CODE_KEY = "code."  # begins the key of a flow's own check's box, before its rule's name


@dataclass(frozen=True)
class Box:
    """A box: its key in the form, its label, the rule ticking sets, the kind of rule it stands for, and its rules.

    `holding` are the rules of its kind in force now, by name; `switched_off` the flow's rules of its kind
    the operator set `off`. `setting` is the free one ticking sets when there is none to switch back on.
    """

    key: str
    label: str
    setting: str
    kind: Rule
    holding: tuple[InForce, ...]
    switched_off: tuple[InForce, ...]

    @property
    def ticked(self) -> bool:
        """Whether a rule of its kind holds now."""
        return bool(self.holding)

    @property
    def scope(self) -> Scope:
        """How much waits: as the first rule holding says, the change alone when none does."""
        return read_rule(self.holding[0].value).scope if self.holding else "change"

    @property
    def is_required(self) -> bool:
        """Whether the flow requires a rule of it, so it stays ticked."""
        return any(each.is_required for each in self.holding)

    def is_of(self, line: str | None) -> bool:
        """Whether the line is a rule of the box's kind, whatever it holds around it."""
        return _rule_or_none(line) == self.kind


def _flows(value: InForce) -> str | None:
    """The flow's own line of the rule; None when the flow has no such rule."""
    return value.value if value.layer is Layer.CODE else value.code


def boxes(settings: Sequence[InForce]) -> tuple[Box, ...]:
    """The route's boxes, from its settings in force: the three of every delete, new record and update, then each flow's own check."""
    rules = [each for each in settings if each.setting.startswith(RULE)]
    shown = [_box(rules, f"any-{what}", label, _free(rules, f"any-{what}"), AnyOf(what)) for what, label in _ANY]
    for each in rules:
        if _rule_or_none(_flows(each)) == FlowCode():
            name = each.setting.removeprefix(RULE)
            shown.append(_box([each], CODE_KEY + name, name, each.setting, FlowCode()))
    return tuple(shown)


def _free(rules: Sequence[InForce], name: str) -> str:
    """The setting of the rule `name`, or `name-2` and up while that one holds a rule: one there is not, or off of the operator's alone."""
    taken = {each.setting for each in rules if not (isinstance(read_rule(each.value), Off) and _flows(each) is None)}
    names = (RULE + (name if number == 1 else f"{name}-{number}") for number in range(1, len(taken) + 2))
    return next(setting for setting in names if setting not in taken)  # one of len(taken) + 1 is free


def _rule_or_none(line: str | None) -> Rule | None:
    """The rule a line spells, with no scope; None for no line."""
    return None if line is None else replace(read_rule(line), scope="change")


def _box(rules: Sequence[InForce], key: str, label: str, setting: str, kind: Rule) -> Box:
    """The box of `kind` among the rules."""
    holding = tuple(each for each in rules if _rule_or_none(each.value) == kind)
    switched_off = tuple(
        each for each in rules if isinstance(read_rule(each.value), Off) and _rule_or_none(_flows(each)) == kind
    )
    return Box(key, label, setting, kind, holding, switched_off)


def changes_of(shown: Sequence[Box], ticked: Mapping[str, Scope], *, only_required: bool) -> list[Change]:
    """The fewest setting changes that leave ticked the boxes whose keys are in `ticked`, holding the scope given.

    A required box stays ticked, whatever was sent. With `only_required`, in the mode "No approval",
    no other box can be changed either.
    """
    if only_required:
        return []
    found: list[Change] = []
    for box in shown:
        if not box.is_required:
            found += _changes(box, ticked.get(box.key))
    return found


def _changes(box: Box, scope: Scope | None) -> list[Change]:
    """What makes the box ticked with that scope, or unticked for None."""
    if scope is not None and not box.ticked:
        return [_ticked(box, scope)]
    if scope is None:
        return [_unticked(box, each) for each in box.holding]
    return [_scoped(each, scope) for each in box.holding if read_rule(each.value).scope != scope]


def _ticked(box: Box, scope: Scope) -> Change:
    """Ticks the box: the flow's rule switched off back on, else the box's own rule set."""
    if not box.switched_off:
        return box.setting, str(replace(box.kind, scope=scope))
    off = box.switched_off[0]
    flows = read_rule(_flows(off) or "off")  # a rule switched off always has the flow's line
    return off.setting, None if flows.scope == scope else str(replace(flows, scope=scope))


def _unticked(box: Box, value: InForce) -> Change:
    """Unticks one of the box's rules: back to the flow's own where it holds nothing of the kind, else switched off."""
    if value.layer is Layer.OPERATOR and not box.is_of(_flows(value)):
        return value.setting, None
    return value.setting, "off"


def _scoped(value: InForce, scope: Scope) -> Change:
    """The rule holding the scope: the operator's value cleared when the flow's own holds just that."""
    line = str(replace(read_rule(value.value), scope=scope))
    return value.setting, None if line == _flows(value) and value.layer is Layer.OPERATOR else line
