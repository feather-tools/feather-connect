"""The operator's terminal for call budgets (openspec/changes/call-budgets, design decision 2):
`fcon budgets set|clear` and `fcon budgets --json`, sent to the scenario's environment as the
server commands are (pages/server_commands.py: FCON_ENV_<NAME>_URL and _TOKEN), with a token of
an operator's, and the audit records a change leaves.

- `fcon budgets set <name> [--per-second N] [--per-minute N] [--per-hour N] [--per-day N]
  [--reserved P] [--reason TEXT] --env <environment>` sets the budget's limits, the reserved share
  in whole percent; `fcon budgets clear <name> [--reason TEXT] --env <environment>` clears them.
  Each ends with exit 0.
- `fcon budgets --env <environment> --json` prints the command's JSON report, whose `budgets` is a
  list, one object per budget the code names, an operator set or a take counted: `name`,
  `per_second`, `per_minute`, `per_hour`, `per_day` (a number, or null when not limited),
  `reserved_percent` (0 to 90), and `windows`, one object per window counted now (`length`:
  `second`, `minute`, `hour` or `day`; `used`, its calls used now). The day's window is counted
  from a budget's first call: a budget with none has no window, and 0 used today.
- A change is an `insert` or `update` audit record of `fcon.budget`, by the operator's token
  (`token:<id>`), its `after` holding the budget's `name` and its limits by the column names
  above, with the reason given.

The environment's server is the one the scenario's work runs beside (its scheduler leader wakes
the budget's waiting work); the steps never see a flag, a key or a column, only questions.
"""

import psycopg

from pages.scheduling import ENVIRONMENT

BUDGETS, SET, CLEAR = "budgets", "set", "clear"
LIMIT_FLAGS = {"second": "--per-second", "minute": "--per-minute", "hour": "--per-hour", "day": "--per-day"}
RESERVED_FLAG = "--reserved"
REASON_FLAG = "--reason"
ENV_FLAG = "--env"
JSON_FLAG = "--json"
FINE = 0

# `fcon budgets --json`: the report's list of budgets, one object per budget, each with its counted windows.
BUDGETS_KEY = "budgets"
NAME = "name"
LIMIT_KEYS = {"second": "per_second", "minute": "per_minute", "hour": "per_hour", "day": "per_day"}
RESERVED = "reserved_percent"
WINDOWS, LENGTH, USED = "windows", "length", "used"
DAY = "day"

# The operator whose token sends the commands, and how the audit log names a token.
OPERATOR_TOKEN = "budget-operator"
OPERATOR_ROLE = "operator"
OPERATOR_USER = "budget-operator-user"
BUDGET_TABLE = "fcon.budget"
CHANGES = ("insert", "update")
BY_A_TOKEN = "token:%s"

_TOKEN_ID = "SELECT id FROM fcon.api_token WHERE name = %(name)s"


def _used_today(item):
    """The calls a listed budget has used today: its day window's, 0 while none is counted."""
    return sum(window.get(USED, 0) for window in item.get(WINDOWS) or [] if window.get(LENGTH) == DAY)


def _token_variable(environment):
    """FCON_ENV_<NAME>_TOKEN, as the command line reads it."""
    return "FCON_ENV_%s_TOKEN" % environment.upper().replace("-", "_")


class BudgetCommands:
    """`fcon budgets` against the scenario's environment, sent with an operator's token, and their audit records."""

    def __init__(self, world, server_commands, audit_log):
        self.world = world
        self.server = server_commands  # pages/server_commands.py: the environment, its tokens, the project's `fcon`
        self.audit_log = audit_log
        self.listing = None  # the latest `fcon budgets --json`
        self.last_set = None  # (budget, limits, reserved, reason) of the latest `fcon budgets set`

    def _send(self, *arguments):
        """`fcon budgets <arguments> --env <environment>` with the operator's token: its answer."""
        self.server.start(ENVIRONMENT)
        if OPERATOR_TOKEN not in self.server.tokens:
            self.server.add_token(OPERATOR_TOKEN, OPERATOR_ROLE, OPERATOR_USER)
        settings = dict(self.server.settings)
        settings[_token_variable(ENVIRONMENT)] = self.server.tokens[OPERATOR_TOKEN]
        return self.server.project.fcon(BUDGETS, *arguments, ENV_FLAG, ENVIRONMENT, settings=settings)

    def set(self, budget, limits, reserved=None, reason=None):
        """Sets the budget's limits, `limits` by window length ({"day": 100}); fails the step when the command does."""
        arguments = [SET, budget]
        for length, calls in limits.items():
            arguments += [LIMIT_FLAGS[length], str(calls)]
        if reserved is not None:
            arguments += [RESERVED_FLAG, str(reserved)]
        if reason is not None:
            arguments += [REASON_FLAG, reason]
        answer = self._send(*arguments)
        assert answer.exit_code == FINE, "the budget %s was not set: %r" % (budget, answer)
        self.last_set = (budget, dict(limits), reserved, reason)

    def clear(self, budget, reason=None):
        """Clears the budget's limits; fails the step when the command does."""
        answer = self._send(CLEAR, budget, *([REASON_FLAG, reason] if reason is not None else []))
        assert answer.exit_code == FINE, "the budget %s was not cleared: %r" % (budget, answer)

    def listed(self, budget):
        """(the budget as `fcon budgets --json` lists it, or None; the whole list, for a failure message)."""
        answer = self._send(JSON_FLAG)
        assert answer.exit_code == FINE, "the budgets could not be listed: %r" % answer
        self.listing = (answer.json() or {}).get(BUDGETS_KEY)
        assert isinstance(self.listing, list), "`fcon budgets --json` printed no list of budgets: %r" % answer
        found = [each for each in self.listing if each.get(NAME) == budget]
        return (found[0] if len(found) == 1 else None), repr(self.listing)

    def shows_limit(self, budget, length, calls, reserved, used_today):
        """Why the list does not show the budget with `calls` a `length`, `reserved`% kept and `used_today` used."""
        item, listing = self.listed(budget)
        if item is None:
            return "no budget %s is listed: %s" % (budget, listing)
        wanted = (calls, reserved, used_today)
        shown = (item.get(LIMIT_KEYS[length]), item.get(RESERVED), _used_today(item))
        return None if shown == wanted else "%s is listed with %r (limit, reserved, used today), not %r: %r" % (
            budget, shown, wanted, item)  # fmt: skip

    def shows_used_today(self, budget, used_today):
        """Why the list does not show the budget with `used_today` calls used today, if it does not."""
        item, listing = self.listed(budget)
        if item is None:
            return "no budget %s is listed: %s" % (budget, listing)
        used = _used_today(item)
        return None if used == used_today else "%s is listed with %r used today, not %d: %r" % (
            budget, used, used_today, item)  # fmt: skip

    def _operator(self):
        """How the audit log names the operator: their token."""
        with psycopg.connect(self.world.scenario_database, autocommit=True) as connection:
            rows = connection.execute(_TOKEN_ID, {"name": OPERATOR_TOKEN}).fetchall()
        assert len(rows) == 1, "no token %s in the scenario's database" % OPERATOR_TOKEN
        return BY_A_TOKEN % rows[0][0]

    def last_change_audited(self):
        """Why the audit log holds no record of the latest `fcon budgets set`, by the operator, with its reason."""
        budget, limits, reserved, reason = self.last_set
        records = self.audit_log.records()
        by = self._operator()
        after = {LIMIT_KEYS[length]: calls for length, calls in limits.items()}
        if reserved is not None:
            after[RESERVED] = reserved
        found = [
            r for r in records
            if r.get("table_name") == BUDGET_TABLE and r.get("action") in CHANGES and isinstance(r.get("after"), dict)
            and r["after"].get(NAME) == budget and all(r["after"].get(key) == value for key, value in after.items())
            and r.get("created_by") == by and r.get("reason") == reason
        ]  # fmt: skip
        if found:
            return None
        changes = [(r.get("action"), r.get("created_by"), r.get("after"), r.get("reason"))
                   for r in records if r.get("table_name") == BUDGET_TABLE]  # fmt: skip
        return "no change of %s to %r by %s with the reason %r; its changes: %r" % (budget, after, by, reason, changes)
