"""The operator's and the approver's terminal for approvals: what waits on a route, set with
`fcon settings set`, and the holds listed, shown and decided with `fcon holds`.

The settings' names and the rules' grammar are the approval-gate design's (decision 5): a rule is one
line of text in the setting `approval-rule.<name>`.

Which holds wait comes from `fcon holds --json`, and is checked against `fcon data waiting --json`.
What a hold would change comes from `fcon holds show <hold> --json`, which this suite expects to
answer {"hold": {..., "changes": [...]}}, one entry for every change still waiting:

- "key": the record's key; "op": "upsert" or "delete";
- "why": why it waits, in the spec's words ("would delete 40 of 200 records"), or null for a change
  that waits only because its whole delivery does.

Everything assumed about that answer is in `WaitingChange` and `Approvals.changes_of`.
`fcon holds` calls a server of the scenario's own, with the token of an approver
(pages/server_commands.py); `use_approver` makes one with or without the right to see personal data.
"""

from dataclasses import dataclass

from pages import delivery_commands as dc

SHOW = "show"
OPERATOR = "operator"
APPROVER = "price-approver"
BLIND_APPROVER = "price-approver-without-personal-data"
WAITING = "waiting"
WHOLE_DELIVERY = "delivery"  # a hold's kind: the delivery waits as a whole; "records" holds some of it
FOR_APPROVAL = "approval"  # what a record of `fcon data waiting` waits for
DELETE = "delete"

# A route's approval settings (design decision 5).
MODE = "approval"
MASS_DELETE_NUMBER, MASS_DELETE_SHARE, MASS_DELETE_WHEN = "mass-delete-number", "mass-delete-share", "mass-delete-when"
WHEN_BOTH = "both"
RULE_SETTING = "approval-rule.%s"
PRICE_MOVES_RULE, PRICE_MOVES_OVER = "price-moves", "price moves over %d%%"
PRICE_BELOW_RULE, PRICE_BELOW = "price-below", "price below %s"
HOLD_DELIVERY = ", hold delivery"  # ends a rule that holds the whole delivery, not only the change it matches
# The rules without a limit, by the spec's words: each one's name and its line.
RULES_IN_WORDS = {
    "any change of the unit": ("unit-changes", "unit changes"),
    "any delete": ("any-delete", "any delete"),
    "any new item": ("any-new", "any new"),
    "any update": ("any-update", "any update"),
}


@dataclass(frozen=True)
class WaitingChange:
    """One change of a hold, as `fcon holds show --json` gives it: the record's key, what it does, why it waits."""

    key: str
    op: str
    why: str | None

    @classmethod
    def shown(cls, entry):
        """The change of one entry of the hold's "changes"."""
        return cls(str(entry["key"]), entry["op"], entry.get("why"))


class Approvals:
    """What waits for approval on the scenario's routes, as an operator sets it and an approver decides it."""

    def __init__(self, project, server):
        self.project = project  # pages/price_project.py
        self.deliveries = project.deliveries  # pages/delivery_commands.py, on that project
        self.server = server  # pages/server_commands.py: the environment `fcon holds` calls

    # -- the operator says what waits ------------------------------------------------

    def set_mode(self, route, mode):
        """Sets the route's mode: "never", "every-record", "every-delivery", "by-group", "watch" or "exceptions"."""
        self.deliveries.ended_well(self.deliveries.change_setting(route, MODE, mode))

    def set_rule(self, route, name, rule):
        """Sets the route's rule `name` to one line of the rules' grammar."""
        self.deliveries.ended_well(self.deliveries.change_setting(route, RULE_SETTING % name, rule))

    def hold_price_moves(self, route, percent):
        """The route holds a price that moves more than that share of its earlier value."""
        self.set_rule(route, PRICE_MOVES_RULE, PRICE_MOVES_OVER % percent)

    def hold_price_below(self, route, limit, whole_delivery=False):
        """The route holds a price below the limit: that change alone, or its whole delivery."""
        self.set_rule(route, PRICE_BELOW_RULE, PRICE_BELOW % limit + (HOLD_DELIVERY if whole_delivery else ""))

    def hold_in_words(self, route, words):
        """The route holds what the spec's words say, one of RULES_IN_WORDS."""
        self.set_rule(route, *RULES_IN_WORDS[words])

    def mass_delete_needs_both(self, route, number, percent):
        """A mass delete on the route is over `number` records and over `percent` of what the destination has."""
        limits = {MASS_DELETE_NUMBER: str(number), MASS_DELETE_SHARE: "%d%%" % percent, MASS_DELETE_WHEN: WHEN_BOTH}
        for setting, value in limits.items():
            self.deliveries.ended_well(self.deliveries.change_setting(route, setting, value))

    # -- the approver -------------------------------------------------------------------

    def use_approver(self, sees_personal_data=True):
        """The token of an approver with, or without, the right to see personal data, made once; gives its name."""
        name = APPROVER if sees_personal_data else BLIND_APPROVER
        self.deliveries.environment()  # started before a token is made on its database
        if name not in self.server.tokens:
            self.server.add_token(name, OPERATOR, name, approver=True, user_is_approver=True,
                                  personal_data=sees_personal_data)  # fmt: skip
        return name

    def _holds(self, *arguments, token=None):
        """`fcon holds <arguments> --env <environment> --json`, sending the approver's token; its answer."""
        token = token or self.use_approver()
        command = [dc.HOLDS, *arguments, dc.ENV_FLAG, self.deliveries.environment(), dc.JSON_FLAG]
        return self.deliveries.holds_command(command, token)

    def waiting_holds(self, route):
        """The holds of the route nobody has decided."""
        name = self.project.full_name(route)
        listed = self.deliveries.holds(self.use_approver())
        return [hold for hold in listed if hold["route"] == name and hold["state"] == WAITING]

    def only_hold(self, route):
        """The one hold waiting on the route; fails when there is none, or more than one."""
        holds = self.waiting_holds(route)
        assert len(holds) == 1, "expected one hold waiting on %s, found %d: %r" % (route, len(holds), holds)
        return holds[0]

    def changes_of(self, hold, token=None):
        """The changes of the hold still waiting, as `fcon holds show` gives them to an approver."""
        answer = self._holds(SHOW, hold["id"], token=token)
        assert answer.exit_code == 0, "the hold %s could not be shown: %r" % (hold["id"], answer)
        return [WaitingChange.shown(entry) for entry in answer.json()["hold"]["changes"]]

    def decide(self, hold, decision, reason=None):
        """`fcon holds approve|reject <hold>`, saying why when a reason is given; its answer."""
        said = [] if reason is None else [dc.REASON_FLAG, reason]
        return self._holds(decision, hold["id"], *said)

    def approve(self, route, reason=None):
        """The approver approves the one hold waiting on the route, saying why when a reason is given."""
        self._decided(self.only_hold(route), dc.APPROVE, reason)

    def reject(self, route, reason):
        """The approver rejects the one hold waiting on the route, saying why."""
        self._decided(self.only_hold(route), dc.REJECT, reason)

    def _decided(self, hold, decision, reason):
        """The decision taken on the hold; fails when it is refused."""
        answer = self.decide(hold, decision, reason)
        assert answer.exit_code == 0, "could not %s the hold %s: %r" % (decision, hold["id"], answer)

    # -- what waits: each gives why it is not so, or None -----------------------------------

    def nothing_waits(self, route):
        """Why something waits for approval on the route, if it does: a hold, or a record taken out of its delivery."""
        holds = self.waiting_holds(route)
        records = [record for record in self.deliveries.waiting(route)
                   if record["waits_for"] == FOR_APPROVAL and record["state"] == WAITING]  # fmt: skip
        return "still waiting on %s: %r %r" % (route, holds, records) if holds or records else None

    def deletes_wait(self, route, count, reason):
        """Why not exactly `count` deletes, and nothing else, wait on the route for that reason, if they do not."""
        changes = [change for hold in self.waiting_holds(route) for change in self.changes_of(hold)]
        expected = [change for change in changes if change.op == DELETE and change.why == reason]
        if len(changes) == len(expected) == count:
            return None
        return "expected %d deletes waiting on %s because they %r; %d changes wait: %r" % (
            count, route, reason, len(changes), changes)  # fmt: skip

    def only_change_waits(self, route, key, reason):
        """Why not exactly one change, the record's, waits on the route for that reason, if it does not."""
        changes = [change for hold in self.waiting_holds(route) for change in self.changes_of(hold)]
        if [(change.key, change.why) for change in changes] == [(key, reason)]:
            return None
        return "expected only record %s waiting on %s because %r: %r" % (key, route, reason, changes)

    def whole_delivery_of(self, route, keys):
        """Why the route's one hold is not of a whole delivery with exactly those records' changes, if it is not."""
        hold = self.only_hold(route)
        changes = self.changes_of(hold)
        if hold["kind"] == WHOLE_DELIVERY and sorted(change.key for change in changes) == sorted(keys):
            return None
        return "expected the whole delivery of %r waiting on %s: %r %r" % (keys, route, hold, changes)

    def whole_delivery_waits(self, route, reason, key=None):
        """Why the route's one hold is not of a whole delivery, held for that reason (of that record), if it is not."""
        hold = self.only_hold(route)
        if hold["kind"] != WHOLE_DELIVERY:
            return "the hold on %s is not of a whole delivery: %r" % (route, hold)
        changes = self.changes_of(hold)
        if any(change.why == reason and key in (None, change.key) for change in changes):
            return None
        return "no change waits on %s because %r%s: %r" % (
            route, reason, "" if key is None else ", record %s" % key, changes)  # fmt: skip
