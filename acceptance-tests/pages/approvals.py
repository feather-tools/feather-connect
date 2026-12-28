"""The operator's and the approver's terminal for approvals: what waits on a route, set with
`fcon settings set`, and the holds listed, shown and decided with `fcon holds`.

The settings and the rules are in pages/approval_rules.py. Which holds wait comes from
`fcon holds --json`, and is checked against `fcon data waiting --json`. What a hold would change comes
from `fcon holds show <hold> --json` (pages/waiting_change.py). A decision is
`fcon holds approve|reject <hold> [--rule <name>] [--key <key>]... [--reason <text>]`; without a rule
or a key, of all that waits (design decision 9).

`fcon holds` calls a server of the scenario's own, with the token of an approver
(pages/server_commands.py) who may see personal data, unless the step names another token.
"""

from contextlib import contextmanager
from decimal import Decimal

import psycopg

from pages import approval_rules as rules
from pages import delivery_commands as dc
from pages.catalog_commands import COLUMNS
from pages.price_project import DEPARTMENT
from pages.waiting_change import DELETE, LAST_SENT, changes_in

SHOW = "show"
RULE_FLAG, KEY_FLAG, AS_SHOWN_FLAG = "--rule", "--key", "--as-shown"
OPERATOR = "operator"
APPROVER = "price-approver"
WAITING = "waiting"
WHOLE_DELIVERY = "delivery"  # a hold's kind: the delivery waits as a whole; "records" holds some of it
WAITING_TOO_LONG = "waiting_too_long"  # in a hold of `fcon holds --json`: true once it passes the route's limit
MATCHED_BY_RULE = "matched_by_rule"  # in a delivery of `fcon data deliveries --json`: {"price-moves": 1}
FLOW_REQUIRES = "the flow requires at least"
LAPSED = "the operator's, %s, no longer applies: the flow has no such precondition now"
NEEDS_A_REASON = "needs a reason"
SETTING_VALUE, SETTING_BY, SETTING_NOTE = 1, 2, -1  # the columns of `fcon settings show`: value, set by, note
OPERATORS, THE_DEFAULT = "operator", "default"  # who a setting in force is set by
THE_CODES = "the code's is %s"  # the note beside an operator's value

# A hold's own time moves, as time passing would move it: the product's clock is the machine's.
_HOLDS_MADE_EARLIER = """
    UPDATE fcon.hold SET created_at = created_at - make_interval(days => %s) WHERE state = 'waiting' RETURNING id
"""


class Approvals:
    """What waits for approval on the scenario's routes, as an operator sets it and an approver decides it."""

    def __init__(self, project, server):
        self.project = project  # pages/price_project.py
        self.deliveries = project.deliveries  # pages/delivery_commands.py, on that project
        self.server = server  # pages/server_commands.py: the environment `fcon holds` calls
        self._modes = {}  # route -> the mode an operator set last, for letting_all_go

    # -- the operator says what waits ------------------------------------------------

    def _set(self, route, setting, value):
        """Sets one of the route's settings; fails when it is refused."""
        self.deliveries.ended_well(self.deliveries.change_setting(route, setting, value))

    def set_mode(self, route, mode):
        """Sets the route's mode, one of the modes of pages/approval_rules.py."""
        self._set(route, rules.MODE, mode)
        self._modes[route] = mode

    @contextmanager
    def letting_all_go(self, route):
        """As setup: the route needs no approval while the block runs, so that what the destination has already
        did not wait; then its mode is what it was."""
        before = self._modes.get(route)
        self._set(route, rules.MODE, rules.NEVER)
        yield
        if before is None:
            self.deliveries.ended_well(self.deliveries.clear_setting(route, rules.MODE))
        else:
            self._set(route, rules.MODE, before)

    def group_is(self, route, group):
        """What waits together on the route: "slice", or a field, whose every value is a group."""
        self._set(route, rules.GROUP, group)

    def by_group(self, route, group):
        """Every change of the route waits, by that group."""
        self.group_is(route, group)
        self.set_mode(route, rules.BY_GROUP)

    def set_rule(self, route, name, rule):
        """Sets the route's rule `name` to one line of the rules' grammar."""
        self._set(route, rules.RULE_SETTING % name, rule)

    def clear_rule(self, route, name):
        """The operator's own rule `name` cleared, so that the flow's applies again."""
        self.deliveries.ended_well(self.deliveries.clear_setting(route, rules.RULE_SETTING % name))

    def try_rule(self, route, name, rule):
        """Asks for the rule, which may be refused: `loosening_refused` says whether it was."""
        self.deliveries.change_setting(route, rules.RULE_SETTING % name, rule)

    def loosening_refused(self, limit):
        """Why the latest setting was not refused because the flow requires at least that limit, if so."""
        return self.deliveries.refused(FLOW_REQUIRES, limit)

    def _rule_shown(self, route, name):
        """The columns of the rule's line in `fcon settings show`; fails when it shows no such rule."""
        result = self.project.catalog.show(self.project.full_name(route))
        lines = [COLUMNS.split(line.strip()) for line in result.output.splitlines()]
        found = [columns for columns in lines if columns[0] == rules.RULE_SETTING % name]
        assert len(found) == 1, "the settings of %s show %d rules %s: %r" % (route, len(found), name, result)
        return found[0]

    def shows_rule(self, route, name, operators, flows):
        """Why `fcon settings show` does not give the operator's rule as in force and the flow's beside it, if so."""
        columns = self._rule_shown(route, name)
        shown = (columns[SETTING_VALUE], columns[SETTING_BY], columns[SETTING_NOTE])
        return None if shown == (operators, OPERATORS, THE_CODES % flows) else "it shows %r" % (shown,)

    def shows_rule_as(self, route, name, line):
        """Why `fcon settings show` does not give the rule's value in force as that line, if so."""
        shown = self._rule_shown(route, name)[SETTING_VALUE]
        return None if shown == line else "it shows %s as %r, not %r" % (rules.RULE_SETTING % name, shown, line)

    def shows_lapsed(self, route, name, operators):
        """Why `fcon settings show` does not give the rule as off, saying the operator's no longer applies, if so."""
        columns = self._rule_shown(route, name)
        shown = (columns[SETTING_VALUE], columns[SETTING_BY], columns[SETTING_NOTE])
        return None if shown == (rules.OFF, THE_DEFAULT, LAPSED % operators) else "it shows %r" % (shown,)

    def hold_price_moves(self, route, percent):
        """The route holds a price that moves more than that share of its earlier value."""
        self.set_rule(route, *rules.price_moves(percent))

    def hold_price_below(self, route, limit, whole_delivery=False):
        """The route holds a price below the limit: that change alone, or its whole delivery."""
        self.set_rule(route, *rules.price_below(limit, whole_delivery))

    def hold_in_words(self, route, words):
        """The route holds what the spec's words say, one of RULES_IN_WORDS."""
        self.set_rule(route, *rules.RULES_IN_WORDS[words])

    def mass_delete_needs_both(self, route, number, percent):
        """A mass delete on the route is over `number` records and over `percent` of what the destination has."""
        self._set(route, rules.MASS_DELETE_NUMBER, str(number))
        self._set(route, rules.MASS_DELETE_SHARE, "%d%%" % percent)
        self._set(route, rules.MASS_DELETE_WHEN, rules.WHEN_BOTH)

    # -- the approver -------------------------------------------------------------------

    def use_approver(self):
        """The token of an approver who may see personal data, made once; gives its name."""
        self.deliveries.environment()  # started before a token is made on its database
        if APPROVER not in self.server.tokens:
            self.server.add_token(APPROVER, OPERATOR, APPROVER, approver=True, user_is_approver=True,
                                  personal_data=True)  # fmt: skip
        return APPROVER

    def _holds(self, *arguments, token=None, as_json=True):
        """`fcon holds <arguments> --env <environment> --json`, sending the approver's token; its answer."""
        token = token or self.use_approver()
        command = [dc.HOLDS, *arguments, dc.ENV_FLAG, self.deliveries.environment()]
        command += [dc.JSON_FLAG] if as_json else []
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

    def shown(self, hold, token=None):
        """The hold as `fcon holds show --json` gives it to an approver."""
        answer = self._holds(SHOW, hold["id"], token=token)
        assert answer.exit_code == 0, "the hold %s could not be shown: %r" % (hold["id"], answer)
        return answer.json()["hold"]

    def changes_seen(self, hold, token):
        """The changes of the hold as `fcon holds show` gives them to that token."""
        return changes_in(self.shown(hold, token))

    @staticmethod
    def sees_price_change(changes, key, prices, why):
        """Why the changes shown are not the record's one, from and to those prices, held for that reason, if so."""
        seen = [(change.key, change.price_now(), change.price_if_approved(), change.why) for change in changes]
        expected = [(key, *(Decimal(price) for price in prices), why)]
        return None if seen == expected else "expected %r: %r" % (expected, changes)

    @staticmethod
    def sees_no_values(changes):
        """Why a change shown holds a record's values, if one does; why it waits is then the rule's own text."""
        shown = [change for change in changes if (change.record, change.current) != (None, None)]
        return "values are shown: %r" % shown if shown else None

    def printed(self, hold, token):
        """All that `fcon holds show` prints of the hold for that token, as text and as JSON."""
        return "".join(self._holds(SHOW, hold["id"], token=token, as_json=each).output for each in (False, True))

    def changes_of(self, hold):
        """The changes of the hold still waiting, as `fcon holds show` gives them to an approver."""
        return changes_in(self.shown(hold))

    def hold_of(self, route, field, value):
        """The hold waiting on the route whose every record has that value of the field, as shown; None for none."""
        for each in self.waiting_holds(route):
            hold = self.shown(each)
            if {(change.record or {}).get(field) for change in changes_in(hold)} == {value}:
                return hold
        return None

    def changes_waiting(self, route):
        """The changes of every hold waiting on the route."""
        return [change for hold in self.waiting_holds(route) for change in self.changes_of(hold)]

    def decide(self, hold, decision, reason=None, token=None, only=()):
        """`fcon holds approve|reject <hold>`, saying why when a reason is given; its answer.

        `only` is what part of it: (RULE_FLAG, a rule's name) or (KEY_FLAG, a record's key).
        """
        said = [] if reason is None else [dc.REASON_FLAG, reason]
        return self._holds(decision, hold["id"], *only, *said, token=token)

    def approve_as_shown(self, hold, reason, token):
        """`fcon holds approve <hold> --as-shown <row version> --reason <reason> --json`, at the row version the hold was
        shown at; its answer."""
        return self._holds(dc.APPROVE, hold["id"], AS_SHOWN_FLAG, str(hold["row_version"]), dc.REASON_FLAG, reason,
                           token=token)  # fmt: skip

    def approve_record(self, route, key):
        """The approver approves one record of the one hold waiting on the route, and no other."""
        self._decided(self.only_hold(route), dc.APPROVE, only=(KEY_FLAG, key))

    def approve_rule(self, route, rule, token):
        """The changes one rule holds approved, of the one hold waiting on the route, with that token."""
        self._decided(self.only_hold(route), dc.APPROVE, token=token, only=(RULE_FLAG, rule))

    def approve_group(self, route, field, value):
        """The approver approves the hold of the records with that value of the field."""
        hold = self.hold_of(route, field, value)
        assert hold is not None, "no hold on %s is of the %s %s alone" % (route, field, value)
        self._decided(hold, dc.APPROVE)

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
            self._decided(hold, dc.APPROVE)

    def _decided(self, hold, decision, reason=None, token=None, only=()):
        """The decision taken on the hold; fails when it is refused."""
        answer = self.decide(hold, decision, reason, token, only)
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

    def changes_wait(self, route, expected):
        """Why not exactly these changes, each a record's key and why it waits, wait on the route, if they do not."""
        changes = self.changes_waiting(route)
        if sorted((change.key, change.why) for change in changes) == sorted(expected):
            return None
        return "expected %r waiting on %s: %r" % (expected, route, changes)

    def records_waiting(self, route, keys):
        """Why not exactly one change of each of those records waits on the route, if so."""
        changes = self.changes_waiting(route)
        if sorted(change.key for change in changes) == sorted(keys):
            return None
        return "expected records %r waiting on %s: %r" % (keys, route, changes)

    def price_waits_over(self, route, key, now, price, why=None):
        """Why not exactly one change waits, the record's from the price `now` to `price` (for that reason), if so."""
        changes = self.changes_waiting(route)
        waiting = [(change.key, change.price_now(), change.price_if_approved()) for change in changes]
        if waiting == [(key, Decimal(now), Decimal(price))] and why in (None, changes[0].why):
            return None
        return "expected only record %s waiting on %s, at %s now and at %s if approved%s: %r" % (
            key, route, now, price, "" if why is None else ", because it %r" % why, changes)  # fmt: skip

    def last_value_sent(self, route, price):
        """Why the one change waiting on the route is not compared with that price, the last one sent, if so."""
        changes = self.changes_waiting(route)
        if [(change.price_now(), change.current_is) for change in changes] == [(Decimal(price), LAST_SENT)]:
            return None
        return "expected one change on %s compared with %s, the last value sent: %r" % (route, price, changes)

    def price_waits(self, route, key, price, behind=None):
        """Why not exactly one change waits, the record's to that price (with `behind` later ones, if given), if so."""
        changes = self.changes_waiting(route)
        waiting = [(change.key, change.price_if_approved()) for change in changes]
        if waiting == [(key, Decimal(price))] and behind in (None, changes[0].behind):
            return None
        later = "" if behind is None else ", with %d later changes behind it" % behind
        return "expected only record %s waiting on %s at %s%s: %r" % (key, route, price, later, changes)

    def records_wait(self, route, field, values):
        """Why not exactly the changes whose records hold those values of the field wait on the route, if so."""
        changes = self.changes_waiting(route)
        if sorted((change.record or {}).get(field, "") for change in changes) == sorted(values):
            return None
        return "expected %r waiting on %s: %r" % (values, route, changes)

    def delete_waits_again(self, route, key):
        """Why not exactly one change, the delete rejected before, waits on the route, saying so, if so."""
        changes = self.changes_waiting(route)
        if [(change.key, change.op, change.why) for change in changes] == [(key, DELETE, rules.REJECTED_BEFORE)]:
            return None
        return "expected only the delete of %s waiting on %s because it %r: %r" % (
            key, route, rules.REJECTED_BEFORE, changes)  # fmt: skip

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

    def department_waits(self, route, department, behind=None):
        """Why no hold on the route is of the department alone (with `behind` later changes behind it, if given), if so."""
        hold = self.hold_of(route, DEPARTMENT, department)
        if hold is not None and behind in (None, hold.get("behind")):
            return None
        later = "" if behind is None else ", with %d later changes behind it" % behind
        return "expected a hold of the department %r on %s%s: %r" % (department, route, later, hold)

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

    # -- a hold nobody decides, and what a route only watched ---------------------------------

    def days_pass(self, days):
        """Every waiting hold as if it had been made `days` earlier: its own time moves back."""
        world = self.project.world
        with psycopg.connect(world.product_database_url(), autocommit=True) as connection:
            moved = connection.execute(_HOLDS_MADE_EARLIER, (days,)).fetchall()
        assert moved, "no hold waits"
        world.screen.note("%d days passed (the time of %d waiting holds moved back)" % (days, len(moved)))

    def waiting_too_long(self, route):
        """Why the route's one hold is not marked as waiting too long, if it is not."""
        hold = self.only_hold(route)
        return None if hold.get(WAITING_TOO_LONG) is True else "the hold is not marked: %r" % hold

    def would_have_waited(self, route, rule, count):
        """Why the route's latest delivery does not say the rule matched `count` of its changes, if it does not."""
        latest = max(self.deliveries.deliveries(route), key=lambda each: each["commit_number"])
        if latest.get(MATCHED_BY_RULE) == {rule: count}:
            return None
        return "expected %d changes matched by %s: %r" % (count, rule, latest)

    @staticmethod
    def refused_for_a_reason(answer):
        """Why a decision was not refused, asking for a reason, if it was not."""
        if answer.exit_code != 0 and NEEDS_A_REASON in answer.output:
            return None
        return "expected a refusal saying it %r: %r" % (NEEDS_A_REASON, answer)
