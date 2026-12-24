"""What a route's changes are shown by when a person approves them: `Review` (dashboard-pages, approvals).

Given to a route as `Route(destination, review=Review(title="name", fields=("price",)))`. Nothing is
sent, held or judged by it: it only says how the approval pages show a change, so what is left out
costs a reader time and never a decision. Checked when it is made, as every declaration is, and by
`read_review` when a definitions file is read.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import cast

from fcon_sdk.errors import FlowCodeError

MOST_FIELDS = 20  # a line of a page names a few; more would say that nothing matters most
LONGEST_NAME = 200
WHAT_A_REVIEW_IS = (
    f"Give title, a field's name, fields, up to {MOST_FIELDS} different fields' names, or both; "
    f"a name is at most {LONGEST_NAME} characters on one line."
)


@dataclass(frozen=True)
class Review:
    """How a route's changes are shown to the person who approves them.

    `title` is the field that names a record to a person, such as an item's name, shown before its
    key; without one the key is shown alone. `fields` are those that matter most, first among a
    change's fields and in its one line, and what the biggest change is counted by::

        Route(tills, review=Review(title="name", fields=("price", "vat_rate")))

    Both name fields of what the route sends. A record without such a field is shown without it.
    """

    title: str | None = None
    fields: Sequence[str] = ()

    def __post_init__(self) -> None:
        fields = cast(object, self.fields)  # the code that made it is not type-checked
        if not _is_review(self.title, fields):
            raise bad_review("Review", self)
        object.__setattr__(self, "fields", tuple(self.fields))

    def as_json(self) -> dict[str, object]:
        """The review as the route's definition keeps it."""
        return {"title": self.title, "fields": list(self.fields)}


def bad_review(where: str, given: object) -> FlowCodeError:
    """The refusal of a review that names no fields, or is no `Review`."""
    return FlowCodeError("bad-review", where, f"the review is {given!r}", WHAT_A_REVIEW_IS)


def read_review(given: object) -> Review | None:
    """The review a route's definition says, or None for a value that is not one."""
    if not isinstance(given, Mapping):
        return None
    said = cast(Mapping[str, object], given)
    title, fields = said.get("title"), said.get("fields")
    if not isinstance(fields, list) or not _is_review(title, cast(object, fields)):
        return None
    return Review(cast(str | None, title), tuple(cast(list[str], fields)))


def _is_review(title: object, fields: object) -> bool:
    """Whether the two name a title, some fields, or both."""
    if not isinstance(fields, list | tuple):
        return False
    names = cast(Sequence[object], fields)
    if not all(_is_name(name) for name in names) or not len(set(names)) == len(names) <= MOST_FIELDS:
        return False
    return _is_name(title) or (title is None and bool(names))


def _is_name(value: object) -> bool:
    """Whether the value can be a field's name."""
    return isinstance(value, str) and bool(value.strip()) and value.isprintable() and len(value) <= LONGEST_NAME
