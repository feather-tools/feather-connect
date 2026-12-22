"""The tables of a system's card on the control page, computed in Python so the templates only print them.

A table of one kind of entry (one row open as a form while it is edited, Edit and Delete on each
row of a kind it serves) with the add form under it, the calls it answered and the events it
sent; and what a form was refused for (`Problem`), shown beside it with what was typed. Every
link and form address keeps the page's tabs (tabs.py). views.py puts them on the card.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from urllib.parse import quote

from fcon_simulator.entries import Entry, EntryKind, Field
from fcon_simulator.state import SystemState
from fcon_simulator.tabs import Selection, page_address, query_text

CALLS_COLUMNS = 4  # When, Call, Answer and Time, before a column per header the system names


@dataclass(frozen=True)
class Editing:
    """The row open for editing: a system's entry of a kind, by key (`?edit=<system>.<kind>.<key>`)."""

    system: str
    kind: str
    key: str

    @staticmethod
    def parse(text: str | None) -> Editing | None:
        """The row `?edit=` names, or None when it names none."""
        parts = (text or "").split(".", 2)
        return Editing(*parts) if len(parts) == 3 else None

    def address(self, selected: Selection) -> str:
        """The page's address with this row open, the page's tabs `selected` kept."""
        return page_address(selected, f"{self.system}.{self.kind}.{self.key}")


@dataclass(frozen=True)
class Problem:
    """Why a form was refused: which system and form, what is wrong, and what was typed in it."""

    system: str
    form: str  # "mode", "mix", "scenarios", "flaky", "add:<kind>", "edit:<kind>:<key>", or views.SYSTEM_FORM
    message: str
    typed: Mapping[str, str] = field(default_factory=dict[str, str])
    field_name: str | None = None  # the name of the form's field it is about, when it is about one


@dataclass(frozen=True)
class Input:
    """A field of a form: its id, name, label and value; `problem_id` is the alert it was refused for.

    `inputmode` is the keypad a phone shows for it: "numeric" for a whole number, "decimal" for a
    decimal, "" for text.
    """

    id: str
    name: str
    label: str
    value: str
    problem_id: str | None = None
    inputmode: str = ""


@dataclass(frozen=True)
class Cell:
    """A cell of an entry's row: its text, or in the row being edited, the field to change."""

    text: str
    input: Input | None = None


@dataclass(frozen=True)
class SaveForm:
    """The form of the row being edited: its id (its fields point at it), where it posts, its problem.

    `cancel` is the page's address with no row open.
    """

    id: str
    action: str
    problem: str | None
    problem_id: str
    cancel: str


@dataclass(frozen=True)
class Row:
    """A row of a table of entries; `save` is set on the row being edited."""

    cells: tuple[Cell, ...]
    edit_href: str = ""
    delete_action: str = ""
    save: SaveForm | None = None
    edit_id: str = ""  # stable ids, so a refresh keeps the focus on the link or button (HTMX)
    delete_id: str = ""
    key: str = ""  # the entry's key, read out after Edit and Delete


@dataclass(frozen=True)
class Table:
    """A table of entries of one kind: its caption, column headers and rows; `actions` adds Edit and Delete.

    `id` is the id of the box it scrolls sideways in, which keeps the focus across a refresh.
    """

    caption: str
    headers: tuple[str, ...]
    rows: tuple[Row, ...]
    actions: bool
    id: str


@dataclass(frozen=True)
class AddForm:
    """The form under a table of entries that adds one."""

    legend: str
    action: str
    inputs: tuple[Input, ...]
    problem: str | None
    problem_id: str


@dataclass(frozen=True)
class CallRow:
    """A call in the calls table."""

    at_iso: str
    at_text: str
    call: str
    headers: tuple[str, ...]  # the values of the system's call_headers, in their order
    answer: str
    time: str
    tone: str  # "ok" or "bad", the colour of its answer


@dataclass(frozen=True)
class EventRow:
    """An event in the events table: when it was sent, what it was, the entry's key, the answer it got."""

    at_iso: str
    at_text: str
    event: str
    key: str
    answer: str
    tone: str  # "ok" or "bad", the colour of its answer


def time_taken(milliseconds: int) -> str:
    """The time a call took, as the calls table shows it: "<n> ms" below a second, else "<x.y> s"."""
    if milliseconds < 1000:
        return f"{milliseconds} ms"
    return f"{milliseconds / 1000:.1f} s"


def _message(problem: Problem | None, form: str) -> str | None:
    """The problem's message when it is the problem of `form`."""
    return problem.message if problem is not None and problem.form == form else None


def _typed(problem: Problem | None, form: str, name: str, value: str) -> str:
    """What was typed in the field `name` of `form` when it was refused, else `value`."""
    if problem is None or problem.form != form:
        return value
    return problem.typed.get(name, value)


def _tied(problem: Problem | None, form: str, name: str, problem_id: str) -> str | None:
    """`problem_id`, the id of the alert of `form`, when its problem is about the field `name`."""
    if problem is None or (problem.form, problem.field_name) != (form, name):
        return None
    return problem_id


def row_id(system: str, kind: str, key: str) -> str:
    """The id of an entry's row: its system, kind and key, each made safe, joined by dashes.

    No part holds a dash of its own, so two different rows never share an id.
    """
    return "-".join(id_safe(part) for part in (system, kind, key))


def id_safe(text: str) -> str:
    """`text` as part of an id: ASCII letters and digits kept, any other character (a dash too) as `_<hex>_`.

    Two different texts never give the same part, and no part holds a dash to join parts by.
    """
    return "".join(
        character if character.isascii() and character.isalnum() else f"_{ord(character):x}_" for character in text
    )


def _entry_path(system: str, kind: str, key: str, action: str = "entries") -> str:
    """The control route of one entry: its save (`entries`) or its `delete`; a slash in the key as %2F."""
    return f"/control/{system}/{action}/{kind}/{quote(key, safe='')}"


def served_table(
    state: SystemState, kind: EntryKind, selected: Selection, editing: Editing | None, problem: Problem | None
) -> Table:
    """The table of the entries of `kind`, with Edit and Delete, the edited row open as a form.

    Every link and form address keeps the page's tabs `selected`.
    """
    query = query_text(selected)
    rows: list[Row] = []
    for entry in state.entries(kind.name):
        key = str(entry[kind.key])
        if editing is not None and (editing.kind, editing.key) == (kind.name, key):
            rows.append(_edit_row(state.system.name, kind, entry, problem, selected))
            continue
        row = row_id(state.system.name, kind.name, key)
        rows.append(
            Row(
                cells=tuple(Cell(str(entry[field.name])) for field in kind.fields),
                edit_href=Editing(state.system.name, kind.name, key).address(selected),
                delete_action=_entry_path(state.system.name, kind.name, key, "delete") + query,
                edit_id=f"edit-{row}",
                delete_id=f"delete-{row}",
                key=key,
            )
        )
    headers = tuple(field.label for field in kind.fields)
    return Table(kind.label, headers, tuple(rows), actions=True, id=f"{state.system.name}-serves-{kind.name}")


def _edit_row(system: str, kind: EntryKind, entry: Entry, problem: Problem | None, selected: Selection) -> Row:
    """The row of `entry` open as a form: its key as text, each other field to change, Save and Cancel."""
    key = str(entry[kind.key])
    form = f"edit:{kind.name}:{key}"
    form_id = f"save-{system}-{kind.name}"
    problem_id = f"{form_id}-problem"
    cells = tuple(
        Cell(key)
        if field.name == kind.key
        else Cell(
            "",
            Input(
                f"{form_id}-{field.name}",
                field.name,
                field.label,
                _typed(problem, form, field.name, str(entry[field.name])),
                _tied(problem, form, field.name, problem_id),
                _inputmode(field),
            ),
        )
        for field in kind.fields
    )
    action = _entry_path(system, kind.name, key) + query_text(selected)
    save = SaveForm(form_id, action, _message(problem, form), problem_id, page_address(selected))
    return Row(cells=cells, save=save)


def add_form(system: str, kind: EntryKind, query: str, problem: Problem | None) -> AddForm:
    """The form that adds an entry of `kind`, a field for each of its fields, posting with the page's `query`."""
    form = f"add:{kind.name}"
    problem_id = f"add-{system}-{kind.name}-problem"
    inputs = tuple(
        Input(
            f"add-{system}-{kind.name}-{field.name}",
            field.name,
            field.label,
            _typed(problem, form, field.name, ""),
            _tied(problem, form, field.name, problem_id),
            _inputmode(field),
        )
        for field in kind.fields
    )
    action = f"/control/{system}/entries/{kind.name}{query}"
    return AddForm(f"Add to {kind.label}", action, inputs, _message(problem, form), problem_id)


def _inputmode(field: Field) -> str:
    """The keypad a phone shows for an entry's field: by the kind of value it holds."""
    return {"integer": "numeric", "decimal": "decimal"}.get(field.kind, "")


def received_table(state: SystemState, kind: EntryKind) -> Table:
    """The table of the entries of `kind` the system was sent."""
    rows = tuple(
        Row(cells=tuple(Cell(str(entry[field.name])) for field in kind.fields)) for entry in state.received(kind.name)
    )
    headers = tuple(field.label for field in kind.fields)
    caption = f"Sent to it: {kind.label}"
    return Table(caption, headers, rows, actions=False, id=f"{state.system.name}-received-{kind.name}")


def call_rows(state: SystemState, shown_path: Callable[[str], str]) -> tuple[CallRow, ...]:
    """The calls the system answered, newest first, each path as `shown_path` shortens it, its address left off."""
    address = f"/systems/{state.system.name}"
    header_names = state.system.call_headers
    return tuple(
        CallRow(
            at_iso=call.at.isoformat(),
            at_text=call.at.strftime("%H:%M:%S"),
            call=f"{call.method} {shown_path(call.path.removeprefix(address))}",
            headers=tuple(call.headers.get(name, "") for name in header_names),
            answer=call.answer,
            time=time_taken(call.milliseconds),
            tone=_tone(call.status),
        )
        for call in state.calls()
    )


def event_rows(state: SystemState) -> tuple[EventRow, ...]:
    """The events the system sent, newest first."""
    return tuple(
        EventRow(
            at_iso=event.at.isoformat(),
            at_text=event.at.strftime("%H:%M:%S"),
            event=event.event,
            key=event.key,
            answer=event.answer,
            tone="ok" if event.answer[:1] == "2" else "bad",  # "202 Accepted" was taken; anything else was not
        )
        for event in state.events()
    )


def _tone(status: int) -> str:
    """How an answer's status is coloured: "ok" for a success or a redirect, "bad" for a refusal or failure."""
    return "ok" if status < 400 else "bad"
