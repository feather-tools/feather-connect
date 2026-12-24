"""What a route's What waits page prints: its mode, its rules and its mass-delete limits, each with its source (dashboard-pages, #188).

`waits_view` takes the settings in force (`fcon_server.delivery.browsing`) and what they would have
held of the last 7 days (`fcon_server.delivery.trying`), and gives a frozen dataclass of texts,
addresses and forms, so the template only prints. A rule or a limit is tried before it is saved: its
field asks for the page again with the value in the address, and Save comes with what it would have
held. No text here holds a record's key or value.
"""

from collections.abc import Mapping
from dataclasses import dataclass

from fcon_sdk.core.gate import MODES, Mode, read_mode
from fcon_sdk.core.gate_judging import HOLDS_ONLY_WHAT_IS_REQUIRED
from fcon_sdk.core.gate_policy import BY_SLICE, GROUP, LEAST, LIMITS, MODE, NUMBER, RULE, SHARE, WHEN, is_rule_name
from fcon_server.catalog.approval_settings import LooserThanRequiredError
from fcon_server.catalog.known_settings import BadValueError, Kind, SettingRefusedError, quoted, setting_named
from fcon_server.catalog.operator_settings import InForce, Layer
from fcon_server.delivery.browsing import ShownRoute
from fcon_server.delivery.trying import DAYS, LastWeek, Tried, WouldHold
from fcon_server.route_views import route_shell, what_waits_path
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

RULE_FIELD, VALUE_FIELD = "rule", "value"  # a new rule's name, and the value typed, in the address
OFF = "off"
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
    rules: tuple[WaitLine, ...]
    limits: tuple[WaitLine, ...]
    limits_would_hold: str
    counted: str
    withheld: str | None
    adding: Open
    new_name: str
    asks_reason: bool
    notice: str | None
    alert: str | None
    no_rule: str


# -- what would have been held -----------------------------------------------------------------


def _changes(count: int) -> str:
    """So many changes, in words."""
    return f"{count:,} change{'' if count == 1 else 's'}"


_WITHHELD = (
    "How many changes {} is not shown: the dataset has personal fields, which you may not see, and one limit"
    " after another would tell their values."
)


def _held_text(subject: str, verb: str, held: WouldHold) -> str:
    """How many of the last days' changes the subject would have held, or `matched`, and what could not be told."""
    if held.is_withheld:
        return _WITHHELD.format(f"it would have {verb}")
    if held.changes is None:
        return (
            f"How many changes the flow's own check would have {verb} is not known: only the flow's code can tell,"
            f" and it was not asked in the last {DAYS} days."
        )
    count = _changes(held.changes) if held.changes else "none of the changes"
    text = f"{subject} would have {verb} {count} of the last {DAYS} days."
    if held.not_compared:
        text += f" {_changes(held.not_compared)} could not be compared: what was there before is no longer known."
    return text


def _tried_text(tried: Tried, verb: str) -> str:
    """What the value typed would have held, or `matched`, and that no change sends its field when none does."""
    subject = f"'{tried.value}'" if tried.setting.startswith(RULE) else f"With {tried.value}, these limits"
    unseen = f" {_UNSEEN}: check its name." if tried.would_hold.is_unseen else ""
    return f"{_held_text(subject, verb, tried.would_hold)}{unseen} Nothing is saved yet."


_UNSEEN = "No change read sends its field"


def _counted(week: LastWeek, verb: str) -> str:
    """What the numbers were counted from."""
    if not week.sent:
        return f"This route sent nothing in the last {DAYS} days, so there is nothing to count from."
    which = (
        f"the {_changes(week.sent)}"
        if week.read == week.sent
        else f"the newest {week.read:,} of the {_changes(week.sent)}"
    )
    return (
        f"The last {DAYS} days are how many changes would have been {verb}, counted from {which} this route sent,"
        " each beside the one sent before it."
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
                _tried_text(tried, page.verb(is_required=value.is_required)),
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
    return _UNSEEN if held is not None and held.is_unseen else _LIMITS_SAY.get(value.setting)


def _cell(held: WouldHold | None) -> str:
    """A rule's count of the last days, or that it isn't known or shown; empty for one that is off."""
    if held is None:
        return ""
    if held.changes is None:
        return "not shown" if held.is_withheld else "not known"
    return f"{held.changes:,}"


def _line(page: _Page, value: InForce) -> WaitLine:
    """The setting's row."""
    setting, problem = value.setting, _problem(value)
    held = page.week.rules.get(setting)
    can_switch_off = setting.startswith(RULE) and value.value != OFF and not value.is_required
    off: Fields = (("change", SET_CHANGE), (VALUE_FIELD, OFF))
    return WaitLine(
        name=_NAMES.get(setting, _short(setting)),
        value=value.value,
        says=_says(page, value),
        below=None if _is_added(value) else below_text(value),
        problem=problem,
        is_required=value.is_required,
        source=source_text(value),
        would_hold=_cell(held),
        not_compared=f"{held.not_compared:,} not compared" if held is not None and held.not_compared else None,
        edit=Link("Edit", address(page.path, ((EDIT_FIELD, setting),))),
        editing=_open(page, value),
        off=page.form(value, "Switch off", off, _short(setting)) if can_switch_off else None,
        clear=_clear(page, value, problem),
    )


def _adding(page: _Page, new: str) -> Open:
    """The form that adds a rule, with the one named `new` when it was tried, or refused."""
    tried = page.week.tried if new else None
    not_there = InForce(RULE + new, OFF, Layer.DEFAULT)
    return Open(
        page.path,
        (),
        "Rule",
        (page.asked.typed or "") if new else "",
        _hint(not_there.setting if new else RULE + "new"),
        None if tried is None else _tried_text(tried, page.verb(is_required=False)),
        None if tried is None else _saving(page, not_there, tried),
    )


def waits_view(who: Who, route: ShownRoute, week: LastWeek, asked: Asked, alert: str | None) -> WaitsView:
    """The route's What waits page for `who`, the form open as `asked`, with a refusal's text if any."""
    name = route.entry.name
    mode = read_mode(next(each.value for each in route.entry.settings if each.setting == MODE))
    page = _Page(name, asked, week, who.protected, mode)
    lines = {each.setting: _line(page, each) for each in route.entry.settings if is_settable(each.setting)}
    new = asked.edit.removeprefix(RULE) if asked.edit.startswith(RULE) and asked.edit not in lines else ""
    return WaitsView(
        shell=route_shell(who, name, page.path, "What waits"),
        notes=_notes(page, waits_whole=route.entry.waits_whole),
        route=(lines[MODE], lines[GROUP]),
        rules=tuple(line for setting, line in lines.items() if setting.startswith(RULE)),
        limits=tuple(lines[setting] for setting in LIMITS),
        limits_would_hold=_held_text("These limits", page.verb(is_required=lines[NUMBER].is_required), week.limits),
        counted=_counted(week, page.verb(is_required=False)),
        withheld=_WITHHELD.format(f"a rule with a limit would have {page.verb(is_required=False)}")
        if any(each.is_withheld for each in week.rules.values())
        else None,
        adding=_adding(page, new),
        new_name=new,
        asks_reason=who.protected,
        notice=saved_text(f"the {called(asked.changed)}") if is_settable(asked.changed) else None,
        alert=alert,
        no_rule=_no_rule(page),
    )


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
