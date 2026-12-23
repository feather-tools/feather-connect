"""The operator's and the approver's terminal for approvals: what waits on a route, set with
`fcon settings set`, and the holds listed, shown and decided with `fcon holds`.

The settings' names and the rules' grammar are the approval-gate design's (decision 5): a rule is one
line of text in the setting `approval-rule.<name>`.

Which holds wait comes from `fcon holds --json`, and is checked against `fcon data waiting --json`.
What a hold would change comes from `fcon holds show <hold> --json`, which this suite expects to
answer {"hold": {..., "changes": [...]}}, one entry for every change still waiting:

- "key": the record's key; "op": "upsert" or "delete";
- "why": why it waits, in the spec's words ("would delete 40 of 200 records"), or null for a change
  that waits only because its whole delivery does;
- "record": what would be sent if it is approved, or null for a delete;
- "current": what the destination has now, as far as the hub knows, or null when it lacks the record;
- "behind": how many later changes of the record wait behind it.

The hold itself says how many later changes wait behind it as a whole, "behind" too: for a group,
those of any of its records.

Everything assumed about that answer is in `WaitingChange` and `Approvals.changes_of`.
`fcon holds` calls a server of the scenario's own, with the token of an approver
(pages/server_commands.py); `use_approver` makes one with or without the right to see personal data.
"""

from dataclasses import dataclass
from decimal import Decimal

from pages import delivery_commands as dc
from pages.price_project import DEPARTMENT, PRICE

SHOW = "show"
OPERATOR = "operator"
APPROVER = "price-approver"
BLIND_APPROVER = "price-approver-without-personal-data"
WAITING = "waiting"
WHOLE_DELIVERY = "delivery"  # a hold's kind: the delivery waits as a whole; "records" holds some of it
DELETE = "delete"

# A route's approval settings (design decision 5).
MODE, GROUP = "approval", "approval-group"
BY_GROUP, EVERY_RECORD, NEVER = "by-group", "every-record", "never"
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
    """One change of a hold, as `fcon holds show --json` gives it; the module's description says what each field is."""

    key: str
    op: str
    why: str | None
    record: dict | None
    current: dict | None
    behind: int | None

    @classmethod
    def shown(cls, entry):
        """The change of one entry of the hold's "changes"; what the answer does not say yet is None."""
        return cls(str(entry["key"]), entry["op"], entry.get("why"), entry.get("record"), entry.get("current"),
                   entry.get("behind"))  # fmt: skip

    @staticmethod
    def _price(record):
        return None if record is None or record.get(PRICE) is None else Decimal(str(record[PRICE]))

    def price_if_approved(self):
        """The price that would be sent, or None."""
        return self._price(self.record)

    def price_now(self):
        """The price the destination has now, or None."""
        return self._price(self.current)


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

    def by_group(self, route, group):
        """The route's changes wait by group: "slice", or a field, whose every value is a group."""
        self.deliveries.ended_well(self.deliveries.change_setting(route, GROUP, group))
        self.set_mode(route, BY_GROUP)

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

    def _shown(self, hold, token=None):
        """The hold as `fcon holds show` gives it to an approver."""
        answer = self._holds(SHOW, hold["id"], token=token)
        assert answer.exit_code == 0, "the hold %s could not be shown: %r" % (hold["id"], answer)
        return answer.json()["hold"]

    def changes_of(self, hold, token=None):
        """The changes of the hold still waiting, as `fcon holds show` gives them to an approver."""
        return [WaitingChange.shown(entry) for entry in self._shown(hold, token)["changes"]]

    def changes_waiting(self, route):
        """The changes of every hold waiting on the route."""
        return [change for hold in self.waiting_holds(route) for change in self.changes_of(hold)]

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

    def approve_all(self, route):
        """The approver approves every hold waiting on the route, the newest first, so that the order the
        changes are then sent in is never just the order they were approved in."""
        holds = self.waiting_holds(route)  # oldest first, as `fcon holds` lists them
        assert holds, "no hold waits on %s" % route
        for hold in reversed(holds):
            self._decided(hold, dc.APPROVE, None)

    def _decided(self, hold, decision, reason):
        """The decision taken on the hold; fails when it is refused."""
        answer = self.decide(hold, decision, reason)
        assert answer.exit_code == 0, "could not %s the hold %s: %r" % (decision, hold["id"], answer)

    # -- what waits: each gives why it is not so, or None -----------------------------------

    def nothing_waits(self, route):
        """Why something waits for approval on the route, if it does: a hold, a record taken out of its delivery,
        or one behind it (a record waiting for its parent waits for no approval)."""
        holds = self.waiting_holds(route)
        records = [record for record in self.deliveries.waiting(route)
                   if record["waits_for"] != dc.WAITS_FOR_PARENT and record["state"] == WAITING]  # fmt: skip
        return "still waiting on %s: %r %r" % (route, holds, records) if holds or records else None

    def deletes_wait(self, route, count, reason=None):
        """Why not exactly `count` deletes, and nothing else, wait on the route (for that reason), if they do not."""
        changes = self.changes_waiting(route)
        expected = [change for change in changes if change.op == DELETE and reason in (None, change.why)]
        if len(changes) == len(expected) == count:
            return None
        return "expected %d deletes waiting on %s because they %r; %d changes wait: %r" % (
            count, route, reason, len(changes), changes)  # fmt: skip

    def only_change_waits(self, route, key, reason):
        """Why not exactly one change, the record's, waits on the route for that reason, if it does not."""
        changes = self.changes_waiting(route)
        if [(change.key, change.why) for change in changes] == [(key, reason)]:
            return None
        return "expected only record %s waiting on %s because %r: %r" % (key, route, reason, changes)

    def records_waiting(self, route, keys):
        """Why not exactly one change of each of those records waits on the route, if so."""
        changes = self.changes_waiting(route)
        if sorted(change.key for change in changes) == sorted(keys):
            return None
        return "expected records %r waiting on %s: %r" % (keys, route, changes)

    def price_waits_over(self, route, key, now, price):
        """Why not exactly one change waits on the route, the record's from the price `now` to `price`, if so."""
        changes = self.changes_waiting(route)
        waiting = [(change.key, change.price_now(), change.price_if_approved()) for change in changes]
        if waiting == [(key, Decimal(now), Decimal(price))]:
            return None
        return "expected only record %s waiting on %s, at %s now and at %s if approved: %r" % (
            key, route, now, price, changes)  # fmt: skip

    def price_waits(self, route, key, price, behind=0):
        """Why not exactly one change waits on the route, the record's to that price with `behind` later ones, if so."""
        changes = self.changes_waiting(route)
        waiting = [(change.key, change.price_if_approved(), change.behind) for change in changes]
        if waiting == [(key, Decimal(price), behind)]:
            return None
        return "expected only record %s waiting on %s at %s, with %d later changes behind it: %r" % (
            key, route, price, behind, changes)  # fmt: skip

    def records_wait(self, route, field, values):
        """Why not exactly the changes whose records hold those values of the field wait on the route, if so."""
        changes = self.changes_waiting(route)
        if sorted((change.record or {}).get(field, "") for change in changes) == sorted(values):
            return None
        return "expected %r waiting on %s: %r" % (values, route, changes)

    def delete_waits(self, route, key):
        """Why not exactly one change, the record's delete, waits on the route, if so."""
        changes = self.changes_waiting(route)
        if [(change.key, change.op) for change in changes] == [(key, DELETE)]:
            return None
        return "expected only the delete of %s waiting on %s: %r" % (key, route, changes)

    def set_aside_saying(self, route, count, reason):
        """Why the route's set-aside records are not `count` open ones, each with that reason, if they are not."""
        records = self.deliveries.set_aside(route)
        if len(records) == count and all((each["state"], each["reason"]) == (dc.OPEN, reason) for each in records):
            return None
        return "expected %d records of %s set aside, saying %r: %r" % (count, route, reason, records)

    def only_price_waits(self, route, price):
        """Why not exactly one change waits on the route, one to that price, if so: the change a decision names."""
        changes = self.changes_waiting(route)
        if [change.price_if_approved() for change in changes] == [Decimal(price)]:
            return None
        return "expected only a change to %s waiting on %s: %r" % (price, route, changes)

    def department_waits(self, route, department, behind=0):
        """Why no hold on the route is of the department alone, with `behind` later changes behind it, if so."""
        shown = [self._shown(hold) for hold in self.waiting_holds(route)]
        for hold in shown:
            records = [WaitingChange.shown(entry).record or {} for entry in hold["changes"]]
            if {record.get(DEPARTMENT) for record in records} == {department} and hold.get("behind") == behind:
                return None
        return "expected a hold of the department %r on %s, with %d later changes behind it: %r" % (
            department, route, behind, shown)  # fmt: skip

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
