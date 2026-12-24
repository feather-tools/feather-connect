"""Sending a block: the `maybe_sent` rule, the order of `find()` calls, and a missing outcome (#49 rounds 4 to 6; `fcon_core`).

A block is maybe sent when an earlier attempt of it started and did not return a full `Outcomes`,
whatever ended it: a crash, a lost lease, a `Retry` or an exception (round 6). Before `write`,
the hub asks a "search_first" destination's `find()` about each maybe-sent change, in the
block's order; what it finds is that change's outcome, and `write` gets only the changes still to
send. A change the destination gives no outcome for makes the block a `Retry`. `outcomes_of` puts
them together, as the deliver task and `fcon data deliver` send a block; a slice left with no
records is written as one empty complete block, so a destination that replaces slices clears it.
"""

from dataclasses import replace

from fcon_sdk.changes import ChangeBlock, Outcomes, Retry
from fcon_sdk.connectors import Context, Destination


def is_maybe_sent(started_before: bool, previous_outcomes_complete: bool) -> bool:
    """Whether a block's changes may have been sent: an earlier attempt started and gave no full outcomes."""
    return started_before and not previous_outcomes_complete


def find_before_write(destination: Destination, ctx: Context, block: ChangeBlock) -> tuple[Outcomes, ChangeBlock]:
    """The outcomes `find()` gives for the block's maybe-sent changes, and the block of the changes still to send.

    Only a "search_first" destination is asked, one change at a time in the block's order;
    another gets its whole block back. An error `find()` raises goes to the caller.
    """
    found = Outcomes()
    if destination.repeat_safe != "search_first":
        return found, block
    for change in block.changes:
        if change.maybe_sent and (outcome := destination.find(ctx, change)) is not None:
            found[change.change_id] = outcome
    remaining = tuple(change for change in block.changes if change.change_id not in found)
    return found, replace(block, changes=remaining)


def outcomes_or_retry(block: ChangeBlock, outcomes: Outcomes) -> Outcomes:
    """The destination's outcomes, when they answer every change of the block.

    Raises `Retry` naming the first change left out, and how many were.
    """
    missing = [change.change_id for change in block.changes if change.change_id not in outcomes]
    if missing:
        raise Retry(reason=f"the destination gave no outcome for {len(missing)} change(s), the first {missing[0]}")
    return outcomes


def outcomes_of(destination: Destination, ctx: Context, block: ChangeBlock, *, reversing: bool) -> Outcomes:
    """The destination's outcomes for the block: found for maybe-sent changes, else written; or all reversed.

    A reverse never asks `find()`: what it would find is what the delivery wrote, still to be
    undone. A block with nothing to send is not written, unless it says the slice has no records
    (a complete one, or a route's starting one). Raises `Retry` when an answer leaves a change out, and what the destination raises.
    """
    if reversing:
        return outcomes_or_retry(block, destination.reverse(ctx, block))
    found, rest = find_before_write(destination, ctx, block)
    says_the_slice_is_empty = block.kind in {"complete", "starting"} and not block.changes
    if not rest.changes and not says_the_slice_is_empty:
        return found
    return Outcomes({**found, **outcomes_or_retry(rest, destination.write(ctx, rest))})
