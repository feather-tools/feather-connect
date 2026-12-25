"""What waits of a delivery under its route's policy (approval-gate, design decisions 2 and 4; specs: approvals).

A delivery is judged piece by piece (`judge`), and first as a whole when something in it may hold
more than one change (`Tally`, `Verdict`). The rules themselves are tested in `test_gate_matching`.
"""

import random
from collections.abc import Mapping
from decimal import Decimal

import pytest

from fcon_sdk.changes import Op, Record
from fcon_sdk.core.gate import NoRecord, Piece, read_rule
from fcon_sdk.core.gate_judging import (
    MASS_DELETE,
    NOT_KNOWN_HOW_MANY,
    Apart,
    HeldAlone,
    Holdings,
    Judged,
    Tally,
    Verdict,
    asks,
    can_be_mass_delete,
    group_digest,
    judge,
    judges_pieces,
    needs_current,
    needs_whole,
    waiting_group,
    whole_needs_current,
)
from fcon_sdk.core.gate_policy import Policy, Required, policy_in_force

DOUBLED = {"item": 1001, "price": Decimal("200.00"), "department": "dairy"}
SMALL = {"item": 1002, "price": Decimal("110.00"), "department": "bakery"}
AT_100 = {"price": Decimal("100.00"), "department": "dairy"}
MOVES = {"approval-rule.price-moves": "price moves over 30%"}
WHY_DOUBLED = "price moves from 100.00 to 200.00, more than 30%"


def policy(required: Required | None = None, /, **operator: str) -> Policy:
    """The policy of an operator's settings, `_` in a name standing for `-`; what is `required` is the flow's too."""
    lines = {name.replace("_", "-"): value for name, value in operator.items()}
    return policy_in_force(lines, {}, required or Required())


def rules(mode: str = "exceptions", *, required: bool = False, group: str = "slice", **named: str) -> Policy:
    """A policy of these rules by name, in the mode, all required or none."""
    lines = {f"approval-rule.{name.replace('_', '-')}": rule for name, rule in named.items()}
    names = frozenset(name.replace("_", "-") for name in named) if required else frozenset[str]()
    return policy_in_force({"approval": mode, "approval-group": group, **lines}, {}, Required(names))


def piece(record: Record | None = None, op: Op = "upsert", current: Record | NoRecord = AT_100) -> Piece:
    return Piece(op, record, current)


def deletes(count: int) -> dict[str, Piece]:
    return {str(2000 + n): piece(op="delete") for n in range(count)}


def verdict(said: Policy, pieces: Mapping[str, Piece], holdings: Holdings, *, replaces: bool = False) -> Verdict:
    tally = Tally(said, replaces_slices=replaces)
    for key, each in pieces.items():
        tally.add(key, each)
    return tally.verdict(holdings)


# What of a delivery has to be judged.


def test_the_default_policy_asks_nothing_of_a_piece():
    assert not judges_pieces(policy())


@pytest.mark.parametrize("mode", ["every-record", "by-group"])
def test_every_piece_is_judged_where_each_waits(mode: str):
    assert judges_pieces(policy(approval=mode, approval_group="department"))


def test_a_watched_rule_judges_every_piece():
    assert judges_pieces(rules("watch", dear="price above 100"))


def test_a_rule_not_required_judges_nothing_with_no_approval():
    assert not judges_pieces(rules("never", dear="price above 100"))


def test_a_required_rule_judges_every_piece_with_no_approval():
    assert judges_pieces(rules("never", required=True, dear="price above 100"))


@pytest.mark.parametrize(
    ("limits", "at_most", "can_be"),
    [
        ({}, 9, False),
        ({}, 10, True),
        ({"mass_delete_number": "50", "mass_delete_when": "both"}, 50, False),
        ({"mass_delete_number": "50", "mass_delete_when": "both"}, 51, True),
        ({"approval": "never"}, 1000, False),
        ({"approval": "every-record"}, 1000, False),
    ],
    ids=["below-the-least", "the-least", "at-the-number", "over-the-number", "no-approval", "each-waits-anyway"],
)
def test_too_few_possible_deletes_are_no_mass_delete(limits: dict[str, str], at_most: int, can_be: bool):
    assert can_be_mass_delete(policy(**limits), at_most) is can_be


def test_the_required_limits_count_with_no_approval():
    assert can_be_mass_delete(policy(Required(mass_delete=True), approval="never"), 10)


@pytest.mark.parametrize("scope", ["group", "delivery"])
def test_a_rule_that_holds_more_than_its_change_needs_the_whole_delivery(scope: str):
    assert needs_whole(rules(low=f"price below 1, hold {scope}"), 0, replaces_slices=False)


def test_a_rule_that_holds_only_its_change_does_not_need_the_whole_delivery():
    assert not needs_whole(rules(low="price below 1"), 0, replaces_slices=False)


def test_a_watched_rule_never_needs_the_whole_delivery():
    assert not needs_whole(rules("watch", low="price below 1, hold delivery"), 0, replaces_slices=False)


def test_any_rule_needs_the_whole_delivery_on_a_route_that_replaces_slices():
    assert needs_whole(rules(low="price below 1"), 0, replaces_slices=True)


@pytest.mark.parametrize(
    ("said", "replaces", "reads"),
    [
        (rules(moves="price moves over 30%"), False, False),
        (rules(moves="price moves over 30%, hold delivery"), False, True),
        (rules(moves="price moves over 30%", group="department"), False, False),
        (rules("by-group", moves="price moves over 30%", group="department"), False, True),
        (rules(moves="price moves over 30%"), True, True),
        (rules(gone="any delete, hold delivery"), False, False),
        (policy(), True, False),
    ],
)
def test_the_whole_pass_reads_the_destination_only_where_the_whole_verdict_needs_it(
    said: Policy, replaces: bool, reads: bool
):
    assert whole_needs_current(said, replaces_slices=replaces) is reads


@pytest.mark.parametrize("settings", [{"approval": "every-delivery"}, {"approval": "by-group"}])
def test_a_mode_that_holds_every_delivery_needs_it_whole(settings: dict[str, str]):
    assert needs_whole(policy(**settings), 0, replaces_slices=False)


def test_a_group_of_a_field_needs_no_more_than_its_block():
    assert not needs_whole(policy(approval="by-group", approval_group="department"), 0, replaces_slices=False)


def test_only_the_preconditions_in_force_are_asked():
    said = policy_in_force(
        {"approval": "never", "approval-rule.clearance": "flow code", "approval-rule.big": "flow code"},
        {},
        Required(frozenset({"clearance"})),
    )

    assert asks(said) == {"clearance"}


@pytest.mark.parametrize(
    ("said", "needs"),
    [
        (rules(moves="price moves over 30%"), True),
        (rules(unit="unit changes"), True),
        (rules(new="any new"), True),
        (rules(low="price below 1.00"), False),
        (rules(gone="any delete"), False),
        (policy(approval="by-group", approval_group="department"), True),
        (rules(group="department", low="price below 1, hold group"), True),
    ],
    ids=["moves", "changes", "any-new", "bounds", "any-delete", "by-a-field", "holds-a-fields-group"],
)
def test_the_destinations_value_is_read_first_only_for_what_compares(said: Policy, needs: bool):
    assert needs_current(said) is needs


# One piece.


def test_a_piece_no_rule_matches_goes():
    assert judge(rules(moves="price moves over 30%"), Verdict(), piece(SMALL)) == Judged()


def test_a_piece_a_rule_matches_waits_saying_why():
    judged = judge(rules(moves="price moves over 30%"), Verdict(), piece(DOUBLED))

    assert judged == Judged(True, "moves", "price moves over 30%", WHY_DOUBLED, matched=("moves",))


def test_every_rule_a_piece_matches_is_counted():
    judged = judge(rules(dear="price above 150", moves="price moves over 30%"), Verdict(), piece(DOUBLED))

    assert (judged.rule, judged.matched) == ("dear", ("dear", "moves"))


def test_a_watched_rule_is_counted_holding_nothing():
    assert judge(rules("watch", moves="price moves over 30%"), Verdict(), piece(DOUBLED)) == Judged(matched=("moves",))


def test_a_required_rule_holds_when_only_watching():
    assert judge(rules("watch", required=True, moves="price moves over 30%"), Verdict(), piece(DOUBLED)).waits


def test_every_record_waits_with_no_rule_to_name():
    assert judge(policy(approval="every-record"), Verdict(), piece(SMALL)) == Judged(True)


def test_a_change_waits_with_its_group():
    judged = judge(policy(approval="by-group", approval_group="department"), Verdict(), piece(DOUBLED))

    assert (judged.waits, judged.group) == (True, group_digest("dairy"))


def test_a_deletes_group_is_the_one_its_record_has_at_the_destination():
    judged = judge(policy(approval="by-group", approval_group="department"), Verdict(), piece(op="delete"))

    assert judged.group == group_digest("dairy")


def test_a_change_with_no_group_waits_with_the_others_that_have_none():
    nowhere = piece({"item": 1}, current=NoRecord.NOT_KNOWN)

    judged = judge(policy(approval="by-group", approval_group="department"), Verdict(), nowhere)

    assert judged.group == group_digest(None)


def test_a_group_is_told_by_a_digest_that_never_shows_its_value():
    assert "dairy" not in group_digest("dairy")


def test_a_change_waits_when_another_of_its_group_does():
    said = rules(group="department", low="price below 1.00, hold group")

    judged = judge(said, Verdict(groups={group_digest("bakery"): "low"}), piece(SMALL))

    assert judged == Judged(True, "low", "price below 1.00, hold group", group=group_digest("bakery"))


def test_a_change_of_another_group_goes():
    said = rules(group="department", low="price below 1.00, hold group")

    assert not judge(said, Verdict(groups={group_digest("dairy"): "low"}), piece(SMALL)).waits


def test_a_delete_waits_as_part_of_a_mass_delete():
    judged = judge(policy(), Verdict(mass_delete="would delete 40 of 200 records"), piece(op="delete"))

    why = "would delete 40 of 200 records"
    assert judged == Judged(True, MASS_DELETE, why, why, matched=(MASS_DELETE,))


def test_an_update_goes_beside_a_mass_delete():
    assert not judge(policy(), Verdict(mass_delete="would delete 40 of 200 records"), piece(SMALL)).waits


def test_a_mass_delete_only_watched_is_counted():
    seen = Verdict(mass_delete="would delete 40 of 200 records")

    assert judge(policy(approval="watch"), seen, piece(op="delete")) == Judged(matched=(MASS_DELETE,))


def test_a_field_not_sent_is_judged_as_sent_empty_where_it_is_cleared():
    said = rules(unit="unit changes")
    without = piece({"item": 1001}, current={"unit": "pc"})

    assert not judge(said, Verdict(), without).waits
    assert judge(said, Verdict(), without, clears_absent=True).why == "unit changes from pc to nothing"


# A whole delivery.


def test_forty_deletes_of_two_hundred_are_a_mass_delete():
    found = verdict(policy(), deletes(40), Holdings(200))

    assert (found.is_whole, found.mass_delete) == (False, "would delete 40 of 200 records")


def test_a_few_deletes_are_no_mass_delete():
    assert verdict(policy(), deletes(5), Holdings(200)) == Verdict()


def test_a_split_records_deletes_count_once():
    tally = Tally(policy(), replaces_slices=False)
    for key in deletes(9):
        tally.add(key, piece(op="delete"))
        tally.add(key, piece(op="delete"))

    assert tally.verdict(Holdings(20)) == Verdict()


def test_a_rule_that_holds_the_delivery_holds_it_whole():
    found = verdict(rules(low="price below 1, hold delivery"), {"1001": piece({"price": 0})}, Holdings(200))

    assert found == Verdict(is_whole=True, why="a change matches the rule low")


def test_a_rule_that_holds_a_slice_as_its_group_holds_the_delivery():
    assert verdict(rules(low="price below 1, hold group"), {"1001": piece({"price": 0})}, Holdings(200)).is_whole


def test_a_rule_that_holds_a_fields_group_holds_that_group():
    said = rules(group="department", low="price below 1, hold group")

    found = verdict(said, {"1001": piece({"price": 0, "department": "dairy"}), "1002": piece(SMALL)}, Holdings(200))

    assert found == Verdict(groups={group_digest("dairy"): "low"})


@pytest.mark.parametrize("settings", [{"approval": "every-delivery"}, {"approval": "by-group"}])
def test_every_delivery_waits_whole(settings: dict[str, str]):
    found = verdict(policy(**settings), {"1001": piece(SMALL)}, Holdings(200))

    assert (found.is_whole, found.why) == (True, "every delivery needs approval")


def test_a_mass_delete_is_said_of_a_delivery_that_waits_anyway():
    found = verdict(policy(approval="every-delivery"), deletes(40), Holdings(200))

    assert (found.is_whole, found.why) == (True, "would delete 40 of 200 records")


def test_a_watched_rule_holds_no_delivery():
    said = rules("watch", low="price below 1, hold delivery")

    assert verdict(said, {"1001": piece({"price": 0})}, Holdings(200)) == Verdict()


# A route that replaces slices.


def holding(count: int) -> Holdings:
    """What the destination has of a slice: `count` items, numbered from 2000, sent by the last delivery."""
    return Holdings(count, frozenset(str(2000 + n) for n in range(count)))


def sent(first: int, count: int) -> dict[str, Piece]:
    return {str(first + n): piece(SMALL) for n in range(count)}


def test_records_a_replacement_leaves_out_are_deletes_that_hold_it_whole():
    found = verdict(policy(), sent(2000, 160), holding(200), replaces=True)

    why = "would delete 40 of 200 records"
    assert found == Verdict(is_whole=True, why=why, mass_delete=why)


def test_a_replacement_of_other_records_deletes_the_ones_before():
    found = verdict(policy(), sent(3000, 200), holding(200), replaces=True)

    assert found.why == "would delete 200 of 200 records"


def test_any_match_holds_a_replacement_whole():
    found = verdict(rules(moves="price moves over 30%"), {"2000": piece(DOUBLED)}, holding(1), replaces=True)

    assert found == Verdict(is_whole=True, why="a change matches the rule moves")


@pytest.mark.parametrize("required", [False, True])
def test_a_record_a_replacement_leaves_out_is_a_delete_its_rules_judge(required: bool):
    found = verdict(rules(gone="any delete", required=required), sent(2000, 199), holding(200), replaces=True)

    assert found == Verdict(is_whole=True, why="a change matches the rule gone")


def test_a_replacement_that_leaves_nothing_out_is_no_delete_to_its_rules():
    assert verdict(rules(gone="any delete"), sent(2000, 200), holding(200), replaces=True) == Verdict()


def test_a_record_a_replacement_deletes_is_not_also_left_out():
    tally = Tally(policy(), replaces_slices=True)
    for key, each in {**sent(2000, 150), "2150": piece(op="delete")}.items():
        tally.add(key, each)

    assert tally.removed(holding(200)) == frozenset(str(2000 + n) for n in range(151, 200))
    assert tally.verdict(holding(200)).mass_delete == "would delete 50 of 200 records"


def test_a_replacement_waits_when_what_it_replaces_is_not_known():
    found = verdict(policy(), sent(2000, 1), Holdings(None), replaces=True)

    assert found == Verdict(is_whole=True, why=NOT_KNOWN_HOW_MANY, mass_delete=NOT_KNOWN_HOW_MANY)


@pytest.mark.parametrize(
    ("settings", "pieces"),
    [({"approval": "every-delivery"}, {}), (MOVES, {"2000": DOUBLED})],
    ids=["every delivery", "a rule matched"],
)
def test_a_replacement_held_for_another_reason_still_says_its_deletes_are_not_known(
    settings: dict[str, str], pieces: Mapping[str, Record]
):
    found = verdict(
        policy(**settings), {key: piece(record) for key, record in pieces.items()}, Holdings(None), replaces=True
    )

    assert (found.is_whole, found.mass_delete) == (True, NOT_KNOWN_HOW_MANY)


def test_a_replacement_goes_unknown_when_no_mass_delete_is_held():
    assert verdict(policy(approval="never"), sent(2000, 1), Holdings(None), replaces=True) == Verdict()


def test_a_replacement_that_only_watches_goes_counting_its_deletes():
    found = verdict(policy(approval="watch"), sent(2000, 160), holding(200), replaces=True)

    assert found == Verdict(mass_delete="would delete 40 of 200 records")


# How a verdict is kept.


def test_a_verdict_reads_back_as_it_was_kept():
    kept = Verdict(is_whole=True, why="w", mass_delete="m", groups={"9f86": "low"})

    assert Verdict.from_json(kept.as_json()) == kept


# A group that waits already.


@pytest.mark.parametrize(
    ("said", "department", "is_behind"),
    [
        (policy(approval="by-group", approval_group="department"), "dairy", True),
        (policy(approval="never", approval_group="department"), "dairy", True),
        (policy(approval="by-group", approval_group="department"), "bakery", False),
        (policy(approval="by-group"), "dairy", False),
    ],
    ids=["its-group", "whatever-the-mode", "another-group", "groups-are-slices"],
)
def test_a_piece_of_a_group_that_waits_names_it(said: Policy, department: str, is_behind: bool):
    dairy = group_digest("dairy")

    found = waiting_group(said, piece({"department": department}), {dairy, group_digest("meat")})

    assert found == (dairy if is_behind else None)


# -- each rule apart ---------------------------------------------------------------------------

ALONE = {
    "moves": "price moves over 30%",
    "moves-group": "price moves over 50.00, hold group",
    "low": "price below 60, hold delivery",
    "high": "price above 150",
    "kind": "department changes",
    "new": "any new, hold group",
    "gone": "any delete",
}


def _held_by_the_gate(alone: Policy, pieces: list[tuple[str, Piece]], holdings: Holdings, *, replaces: bool) -> int:
    """How many changes a policy of one rule holds, as a sender judges the delivery: the records left out with the whole."""
    tally = Tally(alone, replaces_slices=replaces)
    for key, each in pieces:
        tally.add(key, each)
    verdict = tally.verdict(holdings)
    left_out = len(tally.removed(holdings)) if verdict.is_whole else 0
    return left_out + sum(judge(alone, verdict, each, clears_absent=replaces).waits for _, each in pieces)


@pytest.mark.parametrize("replaces", [False, True])
@pytest.mark.parametrize("group", ["slice", "department"])
def test_each_rule_apart_holds_what_the_gate_would_were_it_the_only_one(replaces: bool, group: str):
    chance = random.Random(7)  # noqa: S311  # the cases of a test, the same each time
    for _ in range(60):
        pieces: list[tuple[str, Piece]] = []
        for number in range(chance.randint(0, 6)):
            price, was = (Decimal(chance.choice([10, 50, 100, 110, 200])) for _ in range(2))
            department = {} if chance.random() < 0.3 else {"department": chance.choice(["dairy", "bakery"])}
            current = chance.choice([{"price": was, "department": "dairy"}, NoRecord.NOT_THERE])
            op: Op = chance.choice(["upsert", "upsert", "delete"])
            pieces.append((str(number), piece({"price": price, **department}, op, current)))
        keys = frozenset(str(number) for number in range(chance.randint(0, 9)))
        holdings = Holdings(len(keys), keys if replaces else frozenset())
        no_limits = {"mass-delete-number": "none", "mass-delete-share": "none", "approval-group": group}
        policies = {name: policy(**no_limits, **{f"approval-rule.{name}": line}) for name, line in ALONE.items()}

        apart = Apart({name: each.rules[name].rule for name, each in policies.items()}, group, replaces_slices=replaces)
        for key, each in pieces:
            apart.add(key, each)

        assert {name: held.changes for name, held in apart.held(holdings).items()} == {
            name: _held_by_the_gate(each, pieces, holdings, replaces=replaces) for name, each in policies.items()
        }


def test_a_change_beside_a_record_not_known_is_not_compared_apart():
    unknown = piece(DOUBLED, current=NoRecord.NOT_KNOWN)
    apart = Apart(
        {"moves": read_rule("price moves over 30%, hold group"), "high": read_rule("price above 150")},
        "department",
        replaces_slices=False,
    )
    for key, each in (("1001", unknown), ("1002", piece(DOUBLED)), ("1003", piece(SMALL))):
        apart.add(key, each)

    assert apart.held(Holdings(3)) == {"moves": HeldAlone(1, not_compared=1), "high": HeldAlone(2, not_compared=0)}
