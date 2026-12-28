"""What a route's What waits page prints: its mode, the boxes of what needs approval, its rules about a column, the rule maker, and its mass-delete limits, each with its source (dashboard-pages, #188; approval-ticks, #198).

`waits_view` takes the settings in force (`fcon_server.delivery.browsing`) and what they would have
held of the last 7 days (`fcon_server.delivery.trying`), and gives a frozen dataclass of texts,
addresses and forms, so the template only prints. A rule or a limit is tried before it is saved: its
field, or the rule maker, asks for the page again with the value in the address, and Save comes with
what it would have held. The boxes are `fcon_server.waits_box_views`'s; the rules table shows the
rules the boxes do not: those about a column, and those switched off whose flow's rule is about one.
No text here holds a record's key or value.
"""

from collections.abc import Mapping
from dataclasses import dataclass, replace

from fcon_sdk.core.gate import MODES, Changes, Mode, Moves, Off, OutOfBounds, RuleError, read_mode, read_rule
from fcon_sdk.core.gate_judging import HOLDS_ONLY_WHAT_IS_REQUIRED
from fcon_sdk.core.gate_policy import BY_SLICE, GROUP, LEAST, LIMITS, MODE, NUMBER, RULE, SHARE, WHEN, is_rule_name
from fcon_server.catalog.approval_settings import LooserThanRequiredError
from fcon_server.catalog.known_settings import BadValueError, Kind, SettingRefusedError, quoted, setting_named
from fcon_server.catalog.operator_settings import InForce, Layer
from fcon_server.delivery.browsing import ShownRoute
from fcon_server.delivery.trying import DAYS, LastWeek, Tried
from fcon_server.route_views import route_shell, what_waits_path
from fcon_server.rule_maker import Made, made_from
from fcon_server.rule_maker_views import RULE_FIELD, VALUE_FIELD, Maker, maker
from fcon_server.run_views import ActionForm, Choice, Fields, Link, Shell, Who, address
from fcon_server.setting_views import (
    CLEAR_CHANGE,
    EDIT_FIELD,
    SET_CHANGE,
    Asked,
    below_text,
    saved_text,
    source_text,
)
from fcon_server.waits_box_views import NeedsApproval, needs_approval
from fcon_server.waits_counts import UNSEEN, WITHHELD, changes_text, count_cell, held_text, tried_text

OFF = "off"
CHOICES_CHANGED = "needs-approval"  # what was changed, in the address, after the boxes were saved
_MODES_SAY: Mapping[Mode, str] = {
    "exceptions": "what a rule or the mass-delete limits hold",
    "every-record": "every change, each decided on its own",
    "every-delivery": "every delivery, decided as one",
    "by-group": "every change, those of a group decided together",
    "never": "nothing but what the flow requires",
    "watch": "only what the flow requires; the rest is counted, not held",
}
_NAMES = {
    MODE: "Mode",
    GROUP: "Group",
    NUMBER: "Number limit",
    SHARE: "Share limit",
    WHEN: "Limits to pass",
    LEAST: "Smallest number that counts",
}
_LIMITS_SAY = {
    NUMBER: "the most records a delivery deletes without waiting",
    SHARE: "the largest share of the slice it deletes without waiting",
    WHEN: "either: passing one of the two is enough; both: only passing both",
    LEAST: "a delivery that deletes fewer records never waits for them",
}
WAITS_WHOLE = "This route replaces whole slices, so whatever waits makes its whole delivery wait."


def is_settable(setting: str) -> bool:
    """Whether the setting is one this page changes: the mode, the group, a limit, or a rule of a name a rule can have."""
    return setting in _NAMES or (setting.startswith(RULE) and is_rule_name(setting.removeprefix(RULE)))


def is_tried(setting: str) -> bool:
    """Whether a value of the setting is tried before it is saved: a rule or a limit, which hold changes by themselves."""
    return setting in LIMITS or setting.startswith(RULE)


def called(setting: str) -> str:
    """What a sentence calls the setting, as its row does: "mode", "share limit", "rule price-moves"."""
    if setting.startswith(RULE):
        return f"rule {setting.removeprefix(RULE)}"
    return _NAMES[setting].lower()


def refused_text(refusal: SettingRefusedError) -> str:
    """Why a value was not taken, in this page's names: "the share limit cannot be 'x': it is a percentage from..."."""
    if isinstance(refusal, LooserThanRequiredError):
        return str(refusal).replace(refusal.setting, called(refusal.setting), 1)
    if not isinstance(refusal, BadValueError):
        return str(refusal)
    _, is_said, what = refusal.expected.partition(f"{refusal.setting} is ")
    why = f": it is {what}" if is_said else f". {refusal.expected}"
    return f"the {called(refusal.setting)} cannot be {quoted(refusal.value)}{why}"


@dataclass(frozen=True)
class Open:
    """A setting's open form: its field, and once a value was tried, what it would have held and Save.

    A value is tried with `fields`, by asking for the page again. The mode and the group, which are
    not tried, have only `save`, whose value is typed: `options` are the modes to pick from.
    """

    path: str
    fields: Fields
    label: str
    value: str
    hint: str
    tried: str | None = None
    save: ActionForm | None = None
    options: tuple[Choice, ...] = ()


@dataclass(frozen=True)
class WaitLine:
    """A setting's row: its value, what it means or stands over, its source, what it would have held, and its forms.

    `problem` tells of an operator's value that does not apply, or no longer.
    """

    name: str
    value: str
    says: str | None
    below: str | None
    problem: str | None
    is_required: bool
    source: str
    would_hold: str
    not_compared: str | None
    edit: Link
    editing: Open | None
    off: ActionForm | None
    clear: ActionForm | None


@dataclass(frozen=True)
class WaitsView:
    """A route's What waits page."""

    shell: Shell
    notes: tuple[str, ...]
    route: tuple[WaitLine, ...]
    needs_approval: NeedsApproval
    rules: tuple[WaitLine, ...]
    maker: Maker
    limits: tuple[WaitLine, ...]
    limits_would_hold: str
    counted: str
    withheld: str | None
    notice: str | None
    alert: str | None
    no_rule: str


# -- what would have been held -----------------------------------------------------------------


def _counted(week: LastWeek, verb: str) -> str:
    """What the numbers were counted from."""
    if not week.sent:
        return f"This route sent nothing in the last {DAYS} days, so there is nothing to count from."
    which = (
        f"the {changes_text(week.sent)}"
        if week.read == week.sent
        else f"the newest {week.read:,} of the {changes_text(week.sent)}"
    )
    return (
        f"Last {DAYS} days: how many of {which} this route sent would have been {verb},"
        " each set beside the one sent before it."
        " A change held and never approved was not sent, so it is not among them."
    )


# -- a setting's row ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _Page:
    """What each row is made from: the route's name, how the page was asked for, the last days, and the environment."""

    route: str
    asked: Asked
    week: LastWeek
    protected: bool
    mode: Mode

    @property
    def holds_only_what_is_required(self) -> bool:
        """Whether the mode makes a rule or a limit the flow does not require hold nothing."""
        return self.mode in HOLDS_ONLY_WHAT_IS_REQUIRED

    def verb(self, *, is_required: bool) -> str:
        """What a rule or the limits do to the changes they match, in a sentence: held, or only matched in this mode."""
        return "matched" if self.holds_only_what_is_required and not is_required else "held"

    @property
    def path(self) -> str:
        """The page's address."""
        return what_waits_path(self.route)

    def form(self, value: InForce, button: str, fields: Fields, about: str = "") -> ActionForm:
        """A form that changes the setting at the version its page read."""
        return ActionForm(
            f"{self.path}/{value.setting}",
            button,
            version=value.read_version,
            about=about,
            fields=fields,
            asks_reason=self.protected,
            is_quiet=True,
            reason_id=f"reason-{button.split()[0].lower()}-{value.setting}",
        )


def _short(setting: str) -> str:
    """What a button's text for a screen reader calls the setting: a rule by its name."""
    return setting.removeprefix(RULE)


def _saving(page: _Page, value: InForce, tried: Tried) -> ActionForm:
    """Save of the value tried, at the version first read when its form was refused."""
    version = tried.read_version if page.asked.version is None else page.asked.version
    return ActionForm(
        f"{page.path}/{value.setting}",
        "Save",
        version=version,
        about=_short(value.setting),
        fields=(("change", SET_CHANGE), (VALUE_FIELD, tried.value)),
        asks_reason=page.protected,
        reason_id="save-reason",
    )


def _hint(setting: str) -> str:
    """What a value of the setting is, for its field."""
    expected = setting_named(Kind.ROUTE, setting).type.expected
    return f"{expected[:1].upper()}{expected[1:]}."


def _open(page: _Page, value: InForce) -> Open | None:
    """The setting's form, when the page was asked for with it open."""
    if page.asked.edit != value.setting:
        return None
    typed = value.value if page.asked.typed is None else page.asked.typed
    hint = _hint(value.setting)
    fields: Fields = ((EDIT_FIELD, value.setting),)
    label = f"New value of the {called(value.setting)}"
    if is_tried(value.setting):
        tried = page.week.tried
        text, save = (
            (None, None)
            if tried is None
            else (
                tried_text(tried, page.verb(is_required=value.is_required)),
                _saving(page, value, tried),
            )
        )
        return Open(page.path, fields, label, typed, hint, text, save)
    version = value.read_version if page.asked.version is None else page.asked.version
    save = ActionForm(
        f"{page.path}/{value.setting}",
        "Save",
        version=version,
        fields=(("change", SET_CHANGE),),
        asks_reason=page.protected,
        reason_id="save-reason",
    )
    options = tuple(Choice(each, f"{each}: {_MODES_SAY[each]}", each == typed) for each in MODES)
    return Open(page.path, fields, label, typed, hint, save=save, options=options if value.setting == MODE else ())


def _problem(value: InForce) -> str | None:
    """Why an operator's value of the setting says nothing now; None when it applies, or there is none."""
    if value.too_loose is not None:
        return f"The operator's {value.too_loose} asks for less than the flow now requires, so it does not apply."
    if value.lapsed is not None:
        return f"The operator's {value.lapsed} is about a check the flow no longer has, so it says nothing."
    return None


def _is_added(value: InForce) -> bool:
    """Whether the setting is a rule only the operator has: without one there is no rule."""
    return value.setting.startswith(RULE) and value.below is not None and value.below.layer is Layer.DEFAULT


def _clear(page: _Page, value: InForce, problem: str | None) -> ActionForm | None:
    """The form that takes the operator's value away, saying what then applies; None when there is none."""
    fields: Fields = (("change", CLEAR_CHANGE),)
    name = _short(value.setting)
    if problem is not None:
        return page.form(value, "Drop the operator's value", fields, f"for {name}")
    if value.below is None:
        return None
    if _is_added(value):
        return page.form(value, "Remove the rule", fields, name)
    whose = "the code's value" if value.below.layer is Layer.CODE else "the default"
    return page.form(value, f"Use {whose}", fields, f"for {name}")


def _says(page: _Page, value: InForce) -> str | None:
    """What the value in force means, beside it; of a rule only that nothing sends its field."""
    if value.setting == MODE:
        return _MODES_SAY[page.mode]
    if value.setting == GROUP:
        whole = value.value == BY_SLICE
        return "a delivery is of one slice" if whole else f"changes with the same {value.value} are decided together"
    held = page.week.rules.get(value.setting)
    return UNSEEN if held is not None and held.is_unseen else _LIMITS_SAY.get(value.setting)


def _line(page: _Page, value: InForce) -> WaitLine:
    """The setting's row."""
    setting, problem = value.setting, _problem(value)
    held = page.week.rules.get(setting)
    is_rule = setting.startswith(RULE)
    can_switch_off = is_rule and value.value != OFF and not value.is_required
    off: Fields = (("change", SET_CHANGE), (VALUE_FIELD, OFF))
    return WaitLine(
        name=_NAMES.get(setting, _short(setting)),
        value=value.value,
        says=_says(page, value),
        below=None if _is_added(value) else below_text(value),
        problem=problem,
        is_required=value.is_required,
        source=source_text(value),
        would_hold=count_cell(held),
        not_compared=f"{held.not_compared:,} not compared" if held is not None and held.not_compared else None,
        edit=Link("Change", address(page.path, ((RULE_FIELD, _short(setting)),)))
        if is_rule
        else Link("Edit", address(page.path, ((EDIT_FIELD, setting),))),
        editing=None if is_rule else _open(page, value),
        off=page.form(value, "Switch off", off, _short(setting)) if can_switch_off else None,
        clear=_clear(page, value, problem),
    )


@dataclass(frozen=True)
class Making:
    """The rule maker as it was asked for: its fields as chosen, the name of the rule it changes, if one, and what is wrong with the value typed."""

    made: Made | None = None
    fixed: str | None = None
    value_problem: str | None = None


_ABOUT_A_COLUMN = (Moves, OutOfBounds, Changes)


def is_in_rules_table(value: InForce) -> bool:
    """Whether the rule is one of the rules table: about a column, or switched off where the flow's is; or not applying."""
    if _problem(value) is not None:
        return True
    rule, flows = read_rule(value.value), _flows(value)
    return isinstance(rule, _ABOUT_A_COLUMN) or (
        isinstance(rule, Off) and flows is not None and isinstance(read_rule(flows), _ABOUT_A_COLUMN)
    )


def _flows(value: InForce) -> str | None:
    """The flow's own line of a rule; None when the flow has no such rule."""
    return value.value if value.layer is Layer.CODE else value.code


def _made_of(line: str | None) -> Made | None:
    """The maker's fields that make the line; None for no line, or one the maker does not make."""
    try:
        return None if line is None else made_from(read_rule(line))
    except RuleError:  # a value sent back to the page that is no rule: the maker starts empty
        return None


def _made(page: _Page, settings: Mapping[str, InForce], making: Making) -> Made | None:
    """The maker's fields: as chosen, else as the rule tried spells it, else as the rule changed is, or the flow's is."""
    if making.made is not None:
        return making.made
    lines = [page.asked.typed] if page.asked.edit.startswith(RULE) else []
    value = None if making.fixed is None else settings.get(RULE + making.fixed)
    if value is not None:
        lines += [value.value, _flows(value)]
    return next((made for made in map(_made_of, lines) if made is not None), None)


def _maker(page: _Page, settings: Mapping[str, InForce], making: Making) -> Maker:
    """The rule maker, its fields as asked for, with what the rule tried would have held and its Save."""
    made, fixed = _made(page, settings, making), making.fixed
    tried = page.week.tried if page.asked.edit.startswith(RULE) else None
    if tried is None:
        return replace(maker(page.path, page.week.fields, made, fixed, None, None), value_problem=making.value_problem)
    value = settings.get(tried.setting) or InForce(tried.setting, OFF, Layer.DEFAULT)
    text = tried_text(tried, page.verb(is_required=value.is_required))
    return maker(page.path, page.week.fields, made, fixed, text, _saving(page, value, tried))


def waits_view(  # noqa: PLR0913  # who asks, the route, its last days, and how the page was asked for
    who: Who, route: ShownRoute, week: LastWeek, asked: Asked, alert: str | None, making: Making
) -> WaitsView:
    """The route's What waits page for `who`, the form open as `asked`, the rule maker as `making`, with a refusal's text if any."""
    name = route.entry.name
    settings = {each.setting: each for each in route.entry.settings}
    mode = read_mode(settings[MODE].value)
    page = _Page(name, asked, week, who.protected, mode)
    lines = {each.setting: _line(page, each) for each in route.entry.settings if is_settable(each.setting)}
    shown_rules = {
        setting for setting, value in settings.items() if setting.startswith(RULE) and is_in_rules_table(value)
    }
    return WaitsView(
        shell=route_shell(who, name, page.path, "What waits"),
        notes=_notes(page, waits_whole=route.entry.waits_whole),
        route=(lines[MODE], lines[GROUP]),
        needs_approval=needs_approval(page.path, route.entry.settings, week, mode, protected=who.protected),
        rules=tuple(line for setting, line in lines.items() if setting in shown_rules),
        maker=_maker(page, settings, making),
        limits=tuple(lines[setting] for setting in LIMITS),
        limits_would_hold=held_text("These limits", page.verb(is_required=lines[NUMBER].is_required), week.limits),
        counted=_counted(week, page.verb(is_required=False)),
        withheld=WITHHELD.format(f"a rule with a limit would have {page.verb(is_required=False)}")
        if any(each.is_withheld for each in week.rules.values())
        else None,
        notice=_notice(asked.changed),
        alert=alert,
        no_rule=_no_rule(page),
    )


def _notice(changed: str) -> str | None:
    """The line after a change: of the boxes, or of one setting."""
    if changed == CHOICES_CHANGED:
        return saved_text("what needs approval")
    return saved_text(f"the {called(changed)}") if is_settable(changed) else None


def _notes(page: _Page, *, waits_whole: bool) -> tuple[str, ...]:
    """What the whole page should be read with: a delivery that waits whole, and a mode in which little waits."""
    notes = [WAITS_WHOLE] if waits_whole else []
    if page.holds_only_what_is_required:
        notes.append(
            f"In the mode {page.mode} only a rule or a limit the flow requires makes anything wait:"
            " the counts of the others are what they would match."
        )
    return tuple(notes)


def _no_rule(page: _Page) -> str:
    """What a route without a rule says of adding one."""
    if page.holds_only_what_is_required:
        return f"No rule yet. One added below holds nothing in the mode {page.mode}."
    return "No rule yet. Add one below: it holds the changes it matches until a person approves them."
