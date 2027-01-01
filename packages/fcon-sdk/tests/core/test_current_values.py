"""What a destination says it has now, asked and checked (`fcon_sdk.core.current_values`; approval-gate, decision 6)."""

from collections.abc import Sequence

import pytest

import fcon_sdk as fc
from fcon_sdk.changes import Record
from fcon_sdk.core.current_values import current_values

CHANGES = tuple(fc.Change(f"{key}#0", "upsert", key, {"price": 12}, f"idem-{key}") for key in ("1", "2", "3"))


class Tills(fc.Destination):
    """A destination that answers `current` with what the test gives it."""

    write_mode = "upsert"

    def __init__(self, answer: object) -> None:
        super().__init__("tills")
        self.answer = answer
        self.asked: list[str] = []

    def current(self, ctx: fc.Context, changes: Sequence[fc.Change]) -> dict[str, Record | None]:
        self.asked = [change.change_id for change in changes]
        return self.answer  # pyright: ignore[reportReturnType]  # a package's answer may be anything


def test_the_destination_is_asked_for_the_whole_block_at_once(ctx: fc.Context):
    tills = Tills({})

    current_values(tills, ctx, CHANGES)

    assert tills.asked == ["1#0", "2#0", "3#0"]


def test_its_records_come_back_by_change_none_for_one_it_lacks_and_nothing_for_one_it_cannot_say(ctx: fc.Context):
    assert current_values(Tills({"1#0": {"price": 9}, "2#0": None}), ctx, CHANGES) == {"1#0": {"price": 9}, "2#0": None}


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        ([{"price": 9}], "current\\(\\) returned a list, not the destination's records by change id"),
        ({"1#0": {}, "9#0": {}}, "current\\(\\) answered for 1 change\\(s\\) it was not asked about"),
        ({"1#0": 9}, "current\\(\\) gave a int for a change, not its record or None"),
    ],
    ids=["not-by-change", "not-asked", "not-a-record"],
)
def test_an_answer_that_is_not_records_by_change_is_the_connectors_mistake(
    ctx: fc.Context, answer: object, reason: str
):
    with pytest.raises(TypeError, match=reason):
        current_values(Tills(answer), ctx, CHANGES)
