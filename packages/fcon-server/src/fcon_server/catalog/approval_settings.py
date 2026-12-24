"""What an operator may set of a route's approval, and what of it applies (approval-gate, design decision 5).

An operator may change anything the flow's designer did not mark required, and make what is
required stricter, never looser. `refuse_what_cannot_apply` checks one value before it is set, for
`fcon_server.catalog.operator_settings`; `applied_lines` gives the values that apply to a delivery,
which are the flow's own where a new version asks for more than the operator did. The rules
themselves are the flow library's (`fcon_sdk.core.gate` and `gate_policy`). Never reads the database.
"""

from collections.abc import Mapping
from dataclasses import dataclass

from fcon_sdk.core.gate import FlowCode, MassDelete, is_as_strict, limits_are_as_strict, read_rule
from fcon_sdk.core.gate_policy import (
    DEFAULTS,
    LIMITS,
    RULE,
    Policy,
    Required,
    limit_lines,
    policy_in_force,
    read_limits,
    share_text,
)
from fcon_server.catalog.known_settings import BadValueError, SettingRefusedError


class LooserThanRequiredError(SettingRefusedError):
    """An operator's value would hold less than the flow requires; `required` says what that is."""

    def __init__(self, setting: str, value: str, required: str) -> None:
        super().__init__(f"the {setting} cannot be {value!r}: the flow requires at least {required!r}")
        self.setting = setting
        self.value = value
        self.required = required


@dataclass(frozen=True)
class RouteApproval:
    """What a route's flow and its operator say of approval, as settings, and what the flow requires."""

    flow: Mapping[str, str]
    operator: Mapping[str, str]
    required: Required

    def policy(self) -> Policy:
        """What applies of it."""
        return policy_in_force(self.flow, self.operator, self.required)

    def requires(self, setting: str) -> bool:
        """Whether the flow requires this setting's own value or a stricter one."""
        if setting in LIMITS:
            return self.required.mass_delete
        return setting.startswith(RULE) and setting.removeprefix(RULE) in self.required.rules


def refuse_what_cannot_apply(approval: RouteApproval, setting: str, value: str) -> None:
    """Refuses an operator's value that is looser than the flow requires, or names a precondition the flow has not.

    `value` is a canonical one. A limit is judged beside the other limits as they apply now, so an
    older value that a new version overruled does not stand in the way. Raises
    `LooserThanRequiredError` or `BadValueError`.
    """
    if setting.startswith(RULE):
        _refuse_rule(approval, setting, value)
    elif setting in LIMITS and approval.required.mass_delete:
        required = read_limits({**DEFAULTS, **approval.flow})
        now = limit_lines(approval.policy().limits)
        if not limits_are_as_strict(read_limits({**now, setting: value}), required):
            raise LooserThanRequiredError(setting, value, _limits_said(required))


def _refuse_rule(approval: RouteApproval, setting: str, value: str) -> None:
    """Refuses a rule that holds less than the one required, or asks a function the flow does not have."""
    name, rule = setting.removeprefix(RULE), read_rule(value)
    flows = read_rule(approval.flow.get(setting, "off"))
    if isinstance(rule, FlowCode) and not isinstance(flows, FlowCode):
        raise BadValueError(value, setting, f"The flow has no precondition {name}: give another rule, or off.")
    if approval.requires(setting) and not is_as_strict(rule, flows):
        raise LooserThanRequiredError(setting, value, str(flows))


def _limits_said(limits: MassDelete) -> str:
    """The mass-delete limits as people read them; at least one is set, or nothing would be looser."""
    number = [] if limits.number is None else [f"over {limits.number} records"]
    share = [] if limits.percent is None else [f"over {share_text(limits.percent)}"]
    joined = (" and " if limits.needs_both else " or ").join(number + share)
    return f"a mass delete {joined}, counted from {limits.least} deletes"


def applied_lines(approval: RouteApproval) -> dict[str, str]:
    """The values that apply of the settings the flow requires, the stricter of the flow's and the operator's."""
    policy = approval.policy()
    lines = {**limit_lines(policy.limits), **{RULE + name: str(each.rule) for name, each in policy.rules.items()}}
    return {setting: line for setting, line in lines.items() if approval.requires(setting)}
