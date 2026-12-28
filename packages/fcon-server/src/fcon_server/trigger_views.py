"""What a dataset's Triggers table prints: how changes reach it, each schedule in force and who set it (#207, mockup B).

A polled dataset has a line for its poll, on its flow's schedule; with `pushes=` one for the
webhook, and with `compare=` one for the full comparison, on the dataset's own schedule
(`full-comparison-schedule`). A dataset of today with one trigger has the one line of its kind:
"Events" for a pushed dataset, whose flow's schedule is its full comparison, and "Full comparison"
for one read in full on its flow's schedule. A schedule set to none reads "Off". Each schedule
leads a role that may change settings to the form that changes it, on the flow's page or the
dataset's settings, while its entry is in the code.
"""

from collections.abc import Sequence
from dataclasses import dataclass

from fcon_server.catalog.known_settings import NONE
from fcon_server.catalog.operator_settings import COMPARISON_SCHEDULE, EntrySettings, InForce, Layer
from fcon_server.data.browsing import DatasetHead
from fcon_server.data_views import settings_path
from fcon_server.flow_views import flow_path, schedule_text
from fcon_server.run_views import Link, Who, address
from fcon_server.setting_views import EDIT_FIELD
from fcon_server.users.rights import Action

POLL, WEBHOOK, COMPARISON, EVENTS = "Poll", "Webhook", "Full comparison", "Events"
OFF = "Off"
WHEN_SENT = "when the source sends one"
FLOWS_CODE, DATASETS_CODE, AN_OPERATOR = "the flow's code", "the dataset's code", "an operator"
CHANGE = "Change"
_FLOWS_SCHEDULE = "schedule"


@dataclass(frozen=True)
class TriggerLine:
    """One way changes reach the dataset: its schedule, or when it comes; who set it; the link to change it, if any."""

    trigger: str
    schedule: str
    set_by: str
    change: Link | None


def _shown(schedule: str) -> str:
    """A schedule as the table shows it: "Off" for none."""
    return OFF if schedule == NONE else schedule


def _set_by(value: InForce, code: str) -> str:
    """Who set the value in force: an operator, else the entry's code (its default is the code saying nothing)."""
    return AN_OPERATOR if value.layer is Layer.OPERATOR else code


def _change(who: Who, entry: EntrySettings, page: str, setting: str) -> Link | None:
    """The link to the form of the entry's setting on its page, for a role that may change it while in the code."""
    if not (who.may(Action.CHANGE_SETTINGS) and entry.is_in_code):
        return None
    return Link(CHANGE, address(page, ((EDIT_FIELD, setting),)))


def _flow_line(who: Who, head: DatasetHead, flow: EntrySettings, *, several: bool) -> TriggerLine:
    """What the flow's schedule starts on the dataset: a poll, a pushed dataset's comparison, or a full read."""
    schedule = next(each for each in flow.settings if each.setting == _FLOWS_SCHEDULE)
    text = _shown(schedule_text(flow))
    if head.change_kind == "events":
        compared = "no full comparison" if text == OFF else f"full comparison {text}"
        trigger, text = EVENTS, f"{WHEN_SENT}; {compared}"
    else:
        trigger = COMPARISON if head.change_kind == "full" else POLL
    named = f"{trigger} by {flow.name}" if several else trigger
    change = _change(who, flow, flow_path(flow.name), _FLOWS_SCHEDULE)
    return TriggerLine(named, text, _set_by(schedule, FLOWS_CODE), change)


def _comparison_line(who: Who, dataset: EntrySettings) -> TriggerLine:
    """The dataset's own full comparison, on its schedule in force."""
    schedule = next(each for each in dataset.settings if each.setting == COMPARISON_SCHEDULE)
    change = _change(who, dataset, settings_path(dataset.name), COMPARISON_SCHEDULE)
    return TriggerLine(COMPARISON, _shown(schedule.value), _set_by(schedule, DATASETS_CODE), change)


def trigger_lines(
    who: Who, head: DatasetHead, dataset: EntrySettings, flows: Sequence[EntrySettings]
) -> tuple[TriggerLine, ...]:
    """The dataset's triggers for `who`, given its settings in force and those of each flow that reads it."""
    lines = [_flow_line(who, head, flow, several=len(flows) > 1) for flow in flows]
    if head.pushes:
        lines.append(TriggerLine(WEBHOOK, WHEN_SENT, DATASETS_CODE, None))
    if head.compares:
        lines.append(_comparison_line(who, dataset))
    return tuple(lines)
