"""What the rule maker of a route's What waits page prints: its column, condition, value and what waits, and what a rule tried would have held (approval-ticks, decision 4).

The columns to choose from are the fields the route's changes sent in the last 7 days, sorted; with
none known, the column is typed. Trying asks for the page again with the choices in its address
(`COLUMN_FIELD` and the others), so nothing is written until Save.
"""

from dataclasses import dataclass

from fcon_server.delivery.trying import DAYS
from fcon_server.rule_maker import CONDITIONS, SCOPES, Made
from fcon_server.run_views import ActionForm, Choice

COLUMN_FIELD, CONDITION_FIELD, WAITS_FIELD = "column", "condition", "waits"  # the maker's fields in the address
RULE_FIELD, VALUE_FIELD = "rule", "value"  # the name of the rule the maker changes, and the value typed
NOTHING_SENT = f"No change of the last {DAYS} days sent a field to choose from: type the column's name."
FIELDS_WITHHELD = (
    "The dataset has personal fields, which you may not see, so its fields are not listed: type the column's name."
)


@dataclass(frozen=True)
class Maker:
    """The rule maker: where Try asks, its heading, its fields as chosen, the rule's name when it changes one, and what was tried.

    `columns` is empty when the column is typed; `column_detail` then says why. `value_problem` says
    what is wrong with the value typed, beside its field.
    """

    path: str
    heading: str
    columns: tuple[Choice, ...]
    column: str
    column_detail: str | None
    conditions: tuple[Choice, ...]
    value: str
    scopes: tuple[Choice, ...]
    fixed: str | None
    tried: str | None
    save: ActionForm | None
    value_problem: str | None = None


def maker(  # noqa: PLR0913  # the page, the fields sent, what was chosen, the rule changed, and what came of trying it
    path: str,
    fields: frozenset[str] | None,
    made: Made | None,
    fixed: str | None,
    tried: str | None,
    save: ActionForm | None,
) -> Maker:
    """The rule maker of the page at `path`, its fields as `made`, changing the rule `fixed` when one is."""
    chosen = made or Made("", "", "", "change")
    known = set(fields or ())
    if known and chosen.column:  # a rule about a field nothing sent keeps its column
        known.add(chosen.column)
    names = sorted(known)
    detail = None if names else (FIELDS_WITHHELD if fields is None else NOTHING_SENT)
    return Maker(
        path=path,
        heading="Add a rule" if fixed is None else f"Change {fixed}",
        columns=tuple(Choice(name, name, name == chosen.column) for name in names),
        column=chosen.column,
        column_detail=detail,
        conditions=tuple(Choice(each.key, each.text, each.key == chosen.condition) for each in CONDITIONS),
        value=chosen.value,
        scopes=tuple(Choice(key, text, key == chosen.scope) for key, text in SCOPES),
        fixed=fixed,
        tried=tried,
        save=save,
    )
