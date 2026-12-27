"""What the section "Needs approval" of a route's What waits page prints: a box per common choice, and one Save (approval-ticks, decision 2).

`needs_approval` takes the route's settings in force (`fcon_server.waits_choices` reads the boxes
from them) and what each box would have held of the last 7 days, ticked or not, and gives a frozen
dataclass the template only prints. A box the flow requires is ticked and locked; in the mode "never"
every other box is unticked and locked, as only what the flow requires waits then.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from fcon_sdk.core.gate import AnyOf, Mode
from fcon_server.catalog.operator_settings import InForce, Layer
from fcon_server.delivery.trying import LastWeek, WouldHold
from fcon_server.rule_maker import SCOPES
from fcon_server.run_views import Choice, Fields
from fcon_server.setting_views import source_text
from fcon_server.waits_choices import CODE_KEY, Box, boxes
from fcon_server.waits_counts import count_cell

TICK_PREFIX, SCOPE_PREFIX, VERSION_PREFIX = "tick.", "scope.", "version."  # begin the form's fields' names
NO_APPROVAL = "never"
NO_APPROVAL_NOTICE = (
    'In "No approval" only what the flow requires waits. To tick the others, change the mode to "Exceptions only".'
)


@dataclass(frozen=True)
class BoxLine:
    """A box's row: its key and label, whether it is ticked, how much waits, its source and count, and whether it is locked."""

    key: str
    label: str
    detail: str | None
    ticked: bool
    scopes: tuple[Choice, ...]
    source: str
    would_hold: str
    is_required: bool
    is_locked: bool


@dataclass(frozen=True)
class NeedsApproval:
    """The section: its form's address, its rows, the versions of every setting a Save may change, and the mode's notice."""

    action: str
    lines: tuple[BoxLine, ...]
    versions: Fields
    notice: str | None
    asks_reason: bool
    can_save: bool


def _would_hold(box: Box, week: LastWeek) -> WouldHold | None:
    """What the box's line would have held: its first rule's count when ticked, else what it would hold alone."""
    if box.key.startswith(CODE_KEY):
        return week.flow_code.get(box.label)
    if box.ticked:
        return week.rules.get(box.holding[0].setting)
    return week.any_of.get(box.kind.what) if isinstance(box.kind, AnyOf) else None


def _source(box: Box) -> str:
    """Where what the box shows comes from: its first rule, else the flow's rule switched off, else the default."""
    found = (*box.holding, *box.switched_off)
    return source_text(found[0]) if found else Layer.DEFAULT.value


def _line(box: Box, week: LastWeek, *, no_approval: bool) -> BoxLine:
    """The box's row."""
    locked_off = no_approval and not box.is_required
    ticked = box.ticked and not locked_off
    scope = box.scope if ticked else "change"
    return BoxLine(
        key=box.key,
        label=box.label,
        detail="the flow's own code" if box.key.startswith(CODE_KEY) else None,
        ticked=ticked,
        scopes=tuple(Choice(key, text, key == scope) for key, text in SCOPES),
        source=_source(box),
        would_hold=count_cell(_would_hold(box, week)),
        is_required=box.is_required,
        is_locked=box.is_required or locked_off,
    )


def _versions(shown: Sequence[Box], settings: Mapping[str, InForce]) -> Fields:
    """The version read of each setting a Save of the boxes may change, so a page read before another's change is refused."""
    involved = sorted(
        {each.setting for box in shown for each in (*box.holding, *box.switched_off)} | {box.setting for box in shown}
    )
    return tuple(
        (VERSION_PREFIX + setting, str(settings[setting].read_version if setting in settings else 0))
        for setting in involved
    )


def needs_approval(
    path: str, settings: Sequence[InForce], week: LastWeek, mode: Mode, *, protected: bool
) -> NeedsApproval:
    """The section of the route whose settings in force are `settings`, its page at `path`."""
    by_name = {each.setting: each for each in settings}
    shown = boxes(settings)
    no_approval = mode == NO_APPROVAL
    lines = tuple(_line(box, week, no_approval=no_approval) for box in shown)
    return NeedsApproval(
        action=path,
        lines=lines,
        versions=_versions(shown, by_name),
        notice=NO_APPROVAL_NOTICE if no_approval else None,
        asks_reason=protected,
        can_save=not all(line.is_locked for line in lines),
    )
