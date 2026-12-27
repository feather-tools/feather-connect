"""How a page shows an entry's settings, and the form that changes one: shared by the flow, route and dataset pages.

A setting's source reads `code`, `default` or `operator: <who>, <when>`, with the value under an
operator's beside it. A form posts the version of the operator's value its page read
(packages-flows-workers-pages, design decision 2), and a reason in a protected environment.
"""

from collections.abc import Callable
from dataclasses import dataclass

from fcon_server.catalog.operator_settings import InForce, Layer
from fcon_server.run_views import ActionForm, address, when

EDIT_FIELD, CHANGED_FIELD = "edit", "changed"  # the setting whose form is open; what was just changed
SET_CHANGE, CLEAR_CHANGE = "set", "clear"


def words_of(setting: str) -> str:
    """A setting's name in words: `time-zone` as "time zone"."""
    return setting.replace("-", " ")


def saved_text(what: str) -> str:
    """The line after a change of a setting."""
    return f"Saved the change to {what}."


@dataclass(frozen=True)
class Asked:
    """What an entry's page was asked for: the setting whose form is open, and what was just changed.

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
    """A setting as its entry's page shows it: the value in force, what an operator's stands over, its source, and its forms."""

    setting: str
    value: str
    below: str | None
    source: str
    edit_href: str | None = None
    editing: EditForm | None = None
    clear: ActionForm | None = None


@dataclass(frozen=True)
class SettingsPage:
    """The page settings are changed on: its address, where each one's forms post, and what each one's value is."""

    path: str
    posts_to: Callable[[str], str]
    hint: Callable[[str], str]
    asks_reason: bool


def source_text(value: InForce) -> str:
    """Where a value in force comes from: `code`, `default` or `operator: <who>, <when>`."""
    if value.layer is Layer.OPERATOR and value.changed_at is not None:
        return f"operator: {value.changed_by}, {when(value.changed_at)}"
    return value.layer.value


def below_text(value: InForce) -> str | None:
    """The value an operator's stands over: the code's own, or the default; None when no operator's is in force."""
    if value.below is None:
        return None
    whose = "The code's own" if value.below.layer is Layer.CODE else "The default"
    return f"{whose}: {value.below.value}"


def shown_line(value: InForce) -> SettingLine:
    """A setting that is only shown."""
    return SettingLine(value.setting, value.value, below_text(value), source_text(value))


def editable_line(page: SettingsPage, value: InForce, asked: Asked) -> SettingLine:
    """A setting changed on the page: its Edit form when asked for, and the button that clears an operator's value."""
    setting, action = value.setting, page.posts_to(value.setting)
    editing = clear = None
    if asked.edit == setting:
        version = value.read_version if asked.version is None else asked.version
        typed = value.value if asked.typed is None else asked.typed
        label = words_of(setting).capitalize()
        editing = EditForm(action, version, label, typed, page.hint(setting), page.path)
    if value.below is not None:
        clear = ActionForm(
            action,
            "Use the code's value" if value.below.layer is Layer.CODE else "Use the default",
            version=value.read_version,
            about=f"for {setting}",
            fields=(("change", CLEAR_CHANGE),),
            asks_reason=page.asks_reason,
            is_quiet=True,
            reason_id=f"clear-reason-{setting}",
        )
    edit_href = address(page.path, ((EDIT_FIELD, setting),))
    return SettingLine(setting, value.value, below_text(value), source_text(value), edit_href, editing, clear)
