"""The rules and settings that say what waits for approval, as the approvals scenarios' words name them.

A rule is a name and one line of text in the approval-gate design's grammar (decision 5), written with symbols
(openspec/changes/approval-ticks, ADR 0058: `price change > 30%`, `price < 1.00`), the same from
the flow's code (pages/price_project.py) and from the operator, in the setting `approval-rule.<name>`
(pages/approvals.py). Each function here gives one rule as that pair, so an operator's limit and the
flow's are always about the same rule.
"""

# A route's approval settings.
MODE, GROUP = "approval", "approval-group"
BY_GROUP, EVERY_RECORD, NEVER, WATCH = "by-group", "every-record", "never", "watch"
SLICE = "slice"  # the group of a route that waits slice by slice; any other group is a field
MASS_DELETE_NUMBER, MASS_DELETE_SHARE, MASS_DELETE_WHEN = "mass-delete-number", "mass-delete-share", "mass-delete-when"
WHEN_BOTH = "both"
RULE_SETTING = "approval-rule.%s"
OFF = "off"
FLOW_CODE_HOLDING_GROUP = "flow code, hold group"  # the flow's own precondition, holding the change's whole group

PRICE_MOVES, PRICE_BELOW = "price-moves", "price-below"
ANY_DELETE = "any-delete"
CLEARANCE_ITEMS = "clearance-items"  # named after the flow's own function, clearance_items
# The rules without a limit, by the spec's words: each one's name and its line.
RULES_IN_WORDS = {
    "any change of the unit": ("unit-changes", "unit changes"),
    "any delete": (ANY_DELETE, "any delete"),
    "any new item": ("any-new", "any new"),
    "any update": ("any-update", "any update"),
}

# Why a change waits when no rule or mass delete is the reason (design decisions 7 and 8).
REJECTED_BEFORE = "was rejected before, and sent again"
CHANGED_AT_DESTINATION = "changed at the destination since it was approved"


def price_moves(percent):
    """The rule for a price that moves more than that share of its earlier value."""
    return PRICE_MOVES, "price change > %d%%" % percent


def price_below(limit, whole_delivery=False):
    """The rule for a price below the limit, that change alone, or its whole delivery."""
    return PRICE_BELOW, "price < %s%s" % (limit, ", hold delivery" if whole_delivery else "")
