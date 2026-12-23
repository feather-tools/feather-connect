"""What the Flows pages print: the flows, and a flow with its settings (packages-flows-workers-pages).

Each view function takes what `fcon_server.catalog.flows` read and gives a frozen dataclass of
texts, addresses and forms, so the templates only print. A setting's source reads `code`,
`default` or `operator: <who>, <when>`, with the value under an operator's beside it. Only the
switch, the schedule and the time zone it is read in are changed here; the others are shown.
Every form posts the version of the operator's value its page read (design decision 2). In a
protected environment a change needs a reason, so the list leads to the flow's page, whose forms
ask one.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from urllib.parse import quote

from fcon_server.catalog.flows import LastRun, ShownFlow
from fcon_server.catalog.known_settings import NONE, Kind, setting_named
from fcon_server.catalog.operator_settings import InForce, Layer
from fcon_server.run_views import (
    FLOW_FIELD,
    FLOWS_PATH,
    PACKAGES_PATH,
    RUNS_PATH,
    ActionForm,
    Fields,
    Link,
    Shell,
    Who,
    address,
    run_path,
    shell,
    when,
)
from fcon_server.users.rights import Action

EDIT_FIELD, CHANGED_FIELD = "edit", "changed"  # the setting whose form is open; what was just changed
SWITCH = "on"  # the setting a flow's switch is
EDITABLE = ("schedule", "time-zone")  # the settings changed on a flow's page
# What a form posts beside the version read and the reason: the switch's new value, and the page it was on.
TO_FIELD, SEEN_ON_FIELD = "to", "seen_on"
THE_LIST = "list"
SET_CHANGE, CLEAR_CHANGE = "set", "clear"
NEVER_RUN = "never run"
ONE_PER_ROW = "one per row of its table"


def words_of(setting: str) -> str:
    """A setting's name in words: `time-zone` as "time zone"."""
    return setting.replace("-", " ")


def flow_path(name: str) -> str:
    """A flow's page."""
    return f"{FLOWS_PATH}/{quote(name, safe='')}"


def switch_path(name: str) -> str:
    """Where a flow's Switch on and Switch off post."""
    return f"{flow_path(name)}/switch"


def setting_path(name: str, setting: str) -> str:
    """Where a setting's forms post."""
    return f"{flow_path(name)}/settings/{setting}"


@dataclass(frozen=True)
class RunShown:
    """A flow's last run: when it started, its page, and its state."""

    started_at: str
    href: str
    state: str


def _run_shown(run: LastRun | None) -> RunShown | None:
    """A flow's last run as the pages show it; None for a flow that never ran."""
    return None if run is None else RunShown(when(run.started_at), run_path(run.id), run.state)


def _package_link(flow: ShownFlow) -> Link:
    """The flow's package, with its page, or no address for one the registry does not hold."""
    package = flow.entry.package
    return Link(package, f"{PACKAGES_PATH}/{quote(package, safe='')}" if flow.has_package else "")


def _switch_form(flow: ShownFlow, *, asks_reason: bool, fields: Fields = ()) -> ActionForm:
    """Switch off for a flow that is on, Switch on for one that is off."""
    return ActionForm(
        switch_path(flow.entry.name),
        "Switch off" if flow.is_on else "Switch on",
        version=flow.setting(SWITCH).read_version,
        about=flow.entry.name,
        fields=((TO_FIELD, "off" if flow.is_on else "on"), *fields),
        asks_reason=asks_reason,
        is_quiet=flow.is_on or bool(fields),
        reason_id="switch-reason",
    )


def switched_text(flow: ShownFlow) -> str:
    """The line after a flow's switch was pressed: how it stands now."""
    return f"{flow.entry.name} is switched {'on' if flow.is_on else 'off'}."


# -- the flows ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class FlowLine:
    """A flow as the list shows it; `switch` is its button, or in a protected environment `ask` the link to its page."""

    name: str
    href: str
    package: Link
    version: str
    is_on: bool
    schedule: str
    time_zone: str | None
    source: str
    last_run: RunShown | None
    switch: ActionForm | None
    ask: Link | None


@dataclass(frozen=True)
class FlowsView:
    """The Flows page: one line per flow, the notice after a switch, or a refused one's text."""

    shell: Shell
    lines: tuple[FlowLine, ...]
    notice: str | None
    alert: str | None
    never_run: str = NEVER_RUN
    empty: str = "No flow yet. Flows appear here once a package that declares one is switched on."


def _schedule_text(flow: ShownFlow) -> str:
    """The flow's schedule in force, or that each row of its table has its own."""
    schedule = flow.setting("schedule").value
    return schedule if all(each.value == schedule for each in flow.entry.slices) else ONE_PER_ROW


def _flow_line(who: Who, flow: ShownFlow) -> FlowLine:
    """A flow's row for `who`."""
    name, schedule = flow.entry.name, _schedule_text(flow)
    time_zone = flow.setting("time-zone")
    form = _switch_form(flow, asks_reason=False, fields=((SEEN_ON_FIELD, THE_LIST),))
    may_switch = who.may(Action.CHANGE_SETTINGS)
    sources = (
        {flow.setting("schedule").layer} if schedule != ONE_PER_ROW else {each.layer for each in flow.entry.slices}
    )
    return FlowLine(
        name=name,
        href=flow_path(name),
        package=_package_link(flow),
        version=flow.entry.version,
        is_on=flow.is_on,
        schedule=schedule,
        time_zone=None if schedule == NONE or time_zone.layer is Layer.DEFAULT else time_zone.value,
        source=Layer.CODE if Layer.CODE in sources else next(iter(sources)),
        last_run=_run_shown(flow.last_run),
        switch=form if may_switch and not who.protected else None,
        ask=Link(form.button, flow_path(name)) if may_switch and who.protected else None,
    )


def flows_view(who: Who, flows: Sequence[ShownFlow], changed: str = "", alert: str | None = None) -> FlowsView:
    """The Flows page for `who`, saying how the flow `changed` stands if it was just switched, or a refusal's text."""
    switched = next((each for each in flows if each.entry.name == changed), None)
    return FlowsView(
        shell=shell(who, current=FLOWS_PATH, heading="Flows", path=FLOWS_PATH),
        lines=tuple(_flow_line(who, each) for each in flows),
        notice=None if switched is None else switched_text(switched),
        alert=alert,
    )


# -- a flow ------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Asked:
    """What a flow's page was asked for: the setting whose form is open, and what was just changed.

    When a refused form is opened again, `typed` is the value that was typed and `version` the
    version first read; otherwise the form takes the value and version in force.
    """

    edit: str = ""
    changed: str = ""
    typed: str | None = None
    version: int | None = None


@dataclass(frozen=True)
class EditForm:
    """A setting's open Edit: where it posts, the version it read, its field's label, value and hint, and Cancel."""

    action: str
    version: int
    label: str
    value: str
    hint: str
    cancel_href: str


@dataclass(frozen=True)
class SettingLine:
    """A setting as its flow's page shows it: the value in force, what an operator's stands over, its source, and its forms."""

    setting: str
    value: str
    below: str | None
    source: str
    edit_href: str | None = None
    editing: EditForm | None = None
    clear: ActionForm | None = None


@dataclass(frozen=True)
class FlowView:
    """A flow's page: its switch, who set it, its package, its last run, and its settings in force."""

    shell: Shell
    is_on: bool
    set_by: str
    package: Link
    version: str
    last_run: RunShown | None
    runs: Link
    switch: ActionForm | None
    settings: tuple[SettingLine, ...]
    asks_reason: bool
    notice: str | None
    alert: str | None
    never_run: str = NEVER_RUN


def source_text(value: InForce) -> str:
    """Where a value in force comes from: `code`, `default` or `operator: <who>, <when>`."""
    if value.layer is Layer.OPERATOR and value.changed_at is not None:
        return f"operator: {value.changed_by}, {when(value.changed_at)}"
    return value.layer.value


def _below(value: InForce) -> str | None:
    """The value an operator's stands over: the code's own, or the default; None when no operator's is in force."""
    if value.below is None:
        return None
    whose = "The code's own" if value.below.layer is Layer.CODE else "The default"
    return f"{whose}: {value.below.value}"


def _hint(flow: ShownFlow, setting: str) -> str:
    """What the setting's value is, for its field: "Five cron fields, such as …"; and that a schedule is for every row."""
    expected = setting_named(Kind.FLOW, setting).type.expected
    every_row = " It takes the place of each row's own." if setting == "schedule" and flow.entry.slices else ""
    return f"{expected[:1].upper()}{expected[1:]}.{every_row}"


def _editable_line(who: Who, flow: ShownFlow, value: InForce, asked: Asked) -> SettingLine:
    """A setting changed on the page: its Edit form when asked for, and the button that clears an operator's value."""
    name, setting = flow.entry.name, value.setting
    action = setting_path(name, setting)
    editing = clear = None
    if asked.edit == setting:
        version = value.read_version if asked.version is None else asked.version
        typed = value.value if asked.typed is None else asked.typed
        label = words_of(setting).capitalize()
        editing = EditForm(action, version, label, typed, _hint(flow, setting), flow_path(name))
    if value.below is not None:
        clear = ActionForm(
            action,
            "Use the code's value" if value.below.layer is Layer.CODE else "Use the default",
            version=value.read_version,
            about=f"for {setting}",
            fields=(("change", CLEAR_CHANGE),),
            asks_reason=who.protected,
            is_quiet=True,
            reason_id=f"clear-reason-{setting}",
        )
    edit_href = address(flow_path(name), ((EDIT_FIELD, setting),))
    return SettingLine(setting, value.value, _below(value), source_text(value), edit_href, editing, clear)


def _setting_lines(who: Who, flow: ShownFlow, asked: Asked) -> tuple[SettingLine, ...]:
    """Every setting but the switch, in the list's order, each row's schedule after the flow's."""
    may_change = who.may(Action.CHANGE_SETTINGS)
    lines: list[SettingLine] = []
    for value in flow.entry.settings:
        if value.setting == SWITCH:
            continue
        if value.setting in EDITABLE and may_change:
            lines.append(_editable_line(who, flow, value, asked))
        else:
            lines.append(SettingLine(value.setting, value.value, _below(value), source_text(value)))
        if value.setting == "schedule":
            lines += [SettingLine(row.setting, row.value, _below(row), source_text(row)) for row in flow.entry.slices]
    return tuple(lines)


def _notice(flow: ShownFlow, changed: str) -> str | None:
    """The line after a change: how the switch stands, or the setting saved; only a setting changed here is repeated."""
    if changed == SWITCH:
        return switched_text(flow)
    return f"Saved the change to {changed}." if changed in EDITABLE else None


def flow_view(who: Who, flow: ShownFlow, asked: Asked, alert: str | None = None) -> FlowView:
    """A flow's page for `who`, its form opened as `asked`, with a refusal's text if any."""
    name = flow.entry.name
    path = flow_path(name)
    return FlowView(
        shell=shell(
            who,
            current=FLOWS_PATH,
            heading=name,
            path=path,
            crumbs=(Link("Flows", FLOWS_PATH), Link(name, path)),
        ),
        is_on=flow.is_on,
        set_by=source_text(flow.setting(SWITCH)),
        package=_package_link(flow),
        version=flow.entry.version,
        last_run=_run_shown(flow.last_run),
        runs=Link("All its runs", address(RUNS_PATH, ((FLOW_FIELD, name),))),
        switch=_switch_form(flow, asks_reason=who.protected) if who.may(Action.CHANGE_SETTINGS) else None,
        settings=_setting_lines(who, flow, asked),
        asks_reason=who.protected,
        notice=_notice(flow, asked.changed),
        alert=alert,
    )
