"""What a route's What waits page says of its counts: how many of the last 7 days' changes a rule, a box or the limits would have held (dashboard-pages, #188).

Texts only, from the counts `fcon_server.delivery.trying` gives; no text holds a record's key or value.
"""

from fcon_sdk.core.gate_policy import RULE
from fcon_server.delivery.trying import DAYS, Tried, WouldHold

UNSEEN = "No change read sends its field"
WITHHELD = (
    "How many changes {} is not shown: the dataset has personal fields, which you may not see, and one limit"
    " after another would tell their values."
)


def changes_text(count: int) -> str:
    """So many changes, in words."""
    return f"{count:,} change{'' if count == 1 else 's'}"


def held_text(subject: str, verb: str, held: WouldHold) -> str:
    """How many of the last days' changes the subject would have held, or `matched`, and what could not be told."""
    if held.changes is None:
        return WITHHELD.format(f"it would have {verb}")
    count = changes_text(held.changes) if held.changes else "none of the changes"
    text = f"{subject} would have {verb} {count} of the last {DAYS} days."
    if held.not_compared:
        text += f" {changes_text(held.not_compared)} could not be compared: what was there before is no longer known."
    return text


def tried_text(tried: Tried, verb: str) -> str:
    """What the value typed would have held, or `matched`, and that no change sends its field when none does."""
    subject = f"'{tried.value}'" if tried.setting.startswith(RULE) else f"With {tried.value}, these limits"
    unseen = f" {UNSEEN}: check its name." if tried.would_hold.is_unseen else ""
    return f"{held_text(subject, verb, tried.would_hold)}{unseen} Nothing is saved yet."


def count_cell(held: WouldHold | None) -> str:
    """A rule's count of the last days, or that it isn't known or shown; empty for one that is off."""
    if held is None:
        return ""
    if held.changes is None:
        return "not shown" if held.is_withheld else "not known"
    return f"{held.changes:,}"
