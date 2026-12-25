"""The audit log, as an auditor reads it in the product's database: the
records of sign-ins and what else a scenario did. The table, its fields, the
values the product writes and the address the browsers come from live here;
the steps only ask questions.

A sign-in attempt is a row the store adds, so its audit record is an
`insert` into `fcon.sign_in_attempt` whose `after` holds the name tried, the
visitor's address and the outcome (design, decision 3; point 8). The run's
database serves every scenario and its audit is never emptied, so only the
records written since the scenario began are read there (World.audit_mark);
a database of the scenario's own is read whole.

A setting an operator sets is an `insert` (the first time) or `update` of
`fcon.operator_setting`, its `after` holding the setting and the value, by
`system:cli` from the command line, with the reason given; a change a
protected environment refuses is a `refused` record of that table whose
`row_key` is the entry's name and the setting, and whose reason is the refusal.

A token revoked is an `update` of `fcon.api_token` by `system:fcon-tokens`,
its `after` holding the token's name and the time it was revoked. The upgrade that retired the developer role is an `update` of `fcon.user` and of `fcon.api_token` by
`system:migration`, `before` holding the role `developer` and `after` the role `operator`. A server
command's caller is its token, `token:<id>`: a command refused for its role is
a `refused` record against the tenant (`fcon.tenant`) whose reason names the
action; a retry is an `update` of `fcon.task`, its `row_key` the task's id,
with the reason given.

An operator closing a readiness period (events-and-readiness design decision 8) is an
`insert` or `update` of `fcon.readiness_period` by `system:cli`, its `after` holding the
period's start, its split value and `is_closed` true, with the reason given.

A waiting record approved (approval-gate) is an `update` of `fcon.waiting_record`, by the approver's
token, its `after` holding the state `released`.

A package version published (package-registry) is an `update` of
`fcon.published_version`, by its caller (a token is `token:<id>`), whose `after`
holds the version, its file's checksum, its package's id and `published`; one installed, an
`update` whose `after` holds `installing`. A switch, its cancel or its try again is an `update` of
`fcon.package_state`, its `after` holding the state: `switching`, or `none` once cancelled. A
person on the dashboard is `user:<id>`.
"""

import json

import psycopg

from support import run_database

ATTEMPT_TABLE = "fcon.sign_in_attempt"
INSERT = "insert"
REFUSED = "refused"
SUCCEEDED = "succeeded"
SETTING_TABLE = "fcon.operator_setting"
SETTING_CHANGES = ("insert", "update")
BY_THE_COMMAND_LINE = "system:cli"
TOKEN_TABLE = "fcon.api_token"
UPDATE = "update"
BY_THE_TOKENS_COMMAND = "system:fcon-tokens"
BY_THE_UPGRADE = "system:migration"
WAITING_TABLE = "fcon.waiting_record"
HOLD_TABLE = "fcon.hold"
RELEASED = "released"  # a waiting record approved: a delivery of its own sends it
USER_TABLE = "fcon.user"
TENANT_TABLE = "fcon.tenant"
TASK_TABLE = "fcon.task"
BY_A_TOKEN = "token:"
NOT_ALLOWED_TO_RETRY = "not allowed to retry tasks"
PERIOD_TABLE = "fcon.readiness_period"
VERSION_TABLE = "fcon.published_version"
PUBLISHED = "published"
INSTALLING = "installing"
STATE_TABLE = "fcon.package_state"
BY_A_PERSON = "user:%s"
_USER_ID = "SELECT id FROM fcon.user WHERE name = %(name)s"
# Every browser of the run is on this machine and talks to 127.0.0.1.
USER_ADDRESS = "127.0.0.1"
# The fields of a record a password could hide in.
TEXT_FIELDS = ("row_key", "before", "after", "reason")


class AuditLog:
    def __init__(self, world):
        self.world = world

    def records(self):
        """The scenario's audit records, oldest first, each a dict of the
        audit table's columns."""
        reader = self.world.audit_reader
        if reader is not None:
            return reader(run_database.AUDIT_QUERY_ALL)
        if self.world.scenario_database is not None:
            return run_database.audit_records(None, self.world.scenario_database)
        return run_database.audit_records(self.world.audit_mark)

    def _id_of(self, table, name):
        """The id of the row of that name the scenario added to the table, as its audit record's key gives it."""
        return next(r["row_key"] for r in self.records()
                    if r["table_name"] == table and r["action"] == INSERT and r["after"].get("name") == name)  # fmt: skip

    def records_released_by(self, token, user):
        """The keys of the waiting records approved with the token, which belongs to the user."""
        records = self.records()
        made = next(r["after"] for r in records
                    if r["table_name"] == TOKEN_TABLE and r["action"] == INSERT and r["after"].get("name") == token)  # fmt: skip
        assert str(made["user_id"]) == self._id_of(USER_TABLE, user), "the token %s is not of %s" % (token, user)
        by_token = BY_A_TOKEN + self._id_of(TOKEN_TABLE, token)
        return [r["after"].get("key") for r in records
                if r["table_name"] == WAITING_TABLE and r["action"] == UPDATE and r["created_by"] == by_token
                and r["after"].get("state") == RELEASED]  # fmt: skip

    def hold_decided_totals(self, hold_id):
        """The totals the audit record of the hold's decision gives; None when no record gives them."""
        found = [r["after"].get("decided_totals") for r in self.records()
                 if r["table_name"] == HOLD_TABLE and r["action"] == UPDATE and str(hold_id) in str(r["row_key"])
                 and r["after"].get("decided_totals") is not None]  # fmt: skip
        return found[-1] if found else None

    def _show(self, records):
        return "the scenario's audit records:\n  %s" % "\n  ".join(
            "%s %s %s after=%s reason=%s" % (r.get("table_name"), r.get("action"), r.get("created_by"),
                                             json.dumps(r.get("after")), r.get("reason"))
            for r in records
        ) if records else "the scenario wrote no audit record"  # fmt: skip

    def sign_ins(self, name, records=None):
        """The `after` of each recorded sign-in attempt for `name`, oldest first."""
        records = self.records() if records is None else records
        return [
            r["after"] for r in records
            if r.get("table_name") == ATTEMPT_TABLE and r.get("action") == INSERT
            and isinstance(r.get("after"), dict) and r["after"].get("name") == name
        ]  # fmt: skip

    def refused_and_successful_sign_in_problems(self, name, address=USER_ADDRESS):
        """Why the log does not hold, for `name`, a refused and then a
        successful sign-in attempt, both from `address`."""
        records = self.records()
        attempts = self.sign_ins(name, records)
        outcomes = [a.get("outcome") for a in attempts]
        problems = []
        for outcome in (REFUSED, SUCCEEDED):
            if outcome not in outcomes:
                problems.append("no %s sign-in for %r is recorded" % (outcome, name))
        wrong = [a for a in attempts if a.get("address") != address]
        if wrong:
            problems.append("%d sign-in(s) for %r are recorded from another address than %s: %r"
                            % (len(wrong), name, address, wrong))  # fmt: skip
        if REFUSED in outcomes and SUCCEEDED in outcomes and outcomes.index(REFUSED) > outcomes.index(SUCCEEDED):
            problems.append("the refused sign-in is recorded after the successful one")
        if problems:
            problems.append(self._show(records))
        return problems

    def successful_sign_in_address(self, name):
        """(the address of the last successful sign-in recorded for `name`, or
        None, what the log holds)."""
        records = self.records()
        good = [a for a in self.sign_ins(name, records) if a.get("outcome") == SUCCEEDED]
        return (good[-1].get("address") if good else None), self._show(records)

    def password_problems(self, passwords):
        """Which of `passwords` appear in any record of the scenario, in any field."""
        if not passwords:
            return ["the scenario typed no password to look for"]
        records = self.records()
        if not records:
            return [self._show(records)]
        problems = []
        for password in sorted(set(passwords)):
            for record in records:
                text = json.dumps([record.get(field) for field in TEXT_FIELDS])
                if password in text:
                    problems.append("a password appears in the %s %s record by %s"
                                    % (record.get("table_name"), record.get("action"), record.get("created_by")))  # fmt: skip
        return problems

    def setting_change_problems(self, setting, value, reason):
        """Why the log does not hold a change of `setting` to `value` by the
        command line, with `reason`, if it does not."""
        records = self.records()
        changes = [
            r for r in records
            if r.get("table_name") == SETTING_TABLE and r.get("action") in SETTING_CHANGES
            and isinstance(r.get("after"), dict)
            and r["after"].get("setting") == setting and r["after"].get("value") == value
        ]  # fmt: skip
        good = [r for r in changes if r.get("created_by") == BY_THE_COMMAND_LINE and r.get("reason") == reason]
        return None if good else "no change of the %s to %r by %s with the reason %r; %s" % (
            setting, value, BY_THE_COMMAND_LINE, reason, self._show(records))  # fmt: skip

    def setting_refusal_problems(self, name, setting, refusal):
        """Why the log does not hold a refused change of `setting` of `name`,
        by the command line, whose reason holds `refusal`, if it does not."""
        records = self.records()
        refused = [
            r for r in records
            if r.get("table_name") == SETTING_TABLE and r.get("action") == REFUSED
            and r.get("row_key") == "%s/%s" % (name, setting) and r.get("created_by") == BY_THE_COMMAND_LINE
            and refusal in (r.get("reason") or "")
        ]  # fmt: skip
        return None if refused else "no refused change of the %s of %s saying %r; %s" % (
            setting, name, refusal, self._show(records))  # fmt: skip

    def token_revocation_problems(self, name):
        """Why the log does not hold the revocation of the token `name` by the tokens command, if it does not."""
        records = self.records()
        revoked = [
            r for r in records
            if r.get("table_name") == TOKEN_TABLE and r.get("action") == UPDATE
            and r.get("created_by") == BY_THE_TOKENS_COMMAND and isinstance(r.get("after"), dict)
            and r["after"].get("name") == name and r["after"].get("revoked_at")
        ]  # fmt: skip
        return None if revoked else "no revocation of the token %s; %s" % (name, self._show(records))

    def role_upgrade_problems(self, table, name, before, after):
        """Why the log does not hold, once, the upgrade changing the role of the user or token (`table`) called
        `name` from `before` to `after`, if it does not."""
        records = self.records()
        changed = [
            r for r in records
            if r.get("table_name") == table and r.get("action") == UPDATE and r.get("created_by") == BY_THE_UPGRADE
            and isinstance(r.get("before"), dict) and isinstance(r.get("after"), dict)
            and r["after"].get("name") == name
            and (r["before"].get("role"), r["after"].get("role")) == (before, after)
        ]  # fmt: skip
        return None if len(changed) == 1 else "%d changes of %s %s from %s to %s by %s, not 1; %s" % (
            len(changed), table, name, before, after, BY_THE_UPGRADE, self._show(records))  # fmt: skip

    def retry_refusal_problems(self):
        """Why the log does not hold a token's retry refused for its role, if it does not."""
        records = self.records()
        refused = [
            r for r in records
            if r.get("table_name") == TENANT_TABLE and r.get("action") == REFUSED
            and (r.get("created_by") or "").startswith(BY_A_TOKEN) and NOT_ALLOWED_TO_RETRY in (r.get("reason") or "")
        ]  # fmt: skip
        return None if refused else "no refused retry by a token; %s" % self._show(records)

    def retry_problems(self, task_id, reason):
        """Why the log does not hold a token's retry of the task with `reason`, if it does not."""
        records = self.records()
        retried = [
            r for r in records
            if r.get("table_name") == TASK_TABLE and r.get("action") == UPDATE and r.get("row_key") == task_id
            and (r.get("created_by") or "").startswith(BY_A_TOKEN) and r.get("reason") == reason
        ]  # fmt: skip
        return None if retried else "no retry of the task %s with the reason %r; %s" % (
            task_id, reason, self._show(records))  # fmt: skip

    def period_close_problems(self, day, split, reason):
        """Why the log does not hold the command line closing the period of that day and split value, with
        `reason`, if it does not."""
        records = self.records()
        closed = [
            r for r in records
            if r.get("table_name") == PERIOD_TABLE and r.get("action") in SETTING_CHANGES
            and isinstance(r.get("after"), dict) and r["after"].get("is_closed") is True
            and str(r["after"].get("split_value")) == str(split)
            and str(r["after"].get("starts_at", "")).startswith(day.isoformat())
            and r.get("created_by") == BY_THE_COMMAND_LINE and r.get("reason") == reason
        ]  # fmt: skip
        return None if closed else "no close of the period %s (%s) by %s with the reason %r; %s" % (
            day, split, BY_THE_COMMAND_LINE, reason, self._show(records))  # fmt: skip

    def publish_problems(self, package_id, version, checksum, actor):
        """Why the log does not hold the publish of the package `package_id`'s `version` with `checksum` by
        `actor` (`token:<id>`), if it does not: an update of `fcon.published_version` to `published`."""
        records = self.records()
        published = [
            r for r in records
            if r.get("table_name") == VERSION_TABLE and r.get("action") == UPDATE and r.get("created_by") == actor
            and isinstance(r.get("after"), dict) and r["after"].get("state") == PUBLISHED
            and str(r["after"].get("package_id")) == package_id and r["after"].get("version") == version
            and r["after"].get("checksum") == checksum
        ]  # fmt: skip
        return None if published else "no publish of version %s with the checksum %s by %s; %s" % (
            version, checksum, actor, self._show(records))  # fmt: skip

    def _person(self, name):
        """The actor of what the user `name` does on the dashboard."""
        with psycopg.connect(self.world.product_database_url(), autocommit=True) as connection:
            row = connection.execute(_USER_ID, {"name": name}).fetchone()
        if row is None:
            raise AssertionError("there is no user %s" % name)
        return BY_A_PERSON % row[0]

    def install_problems(self, version, name):
        """Why the log does not hold an install of the version asked for by the user `name`, if it does not."""
        records, actor = self.records(), self._person(name)
        asked = [
            r for r in records
            if r.get("table_name") == VERSION_TABLE and r.get("action") == UPDATE and r.get("created_by") == actor
            and isinstance(r.get("after"), dict) and r["after"].get("state") == INSTALLING
            and r["after"].get("version") == version
        ]  # fmt: skip
        return None if asked else "no install of version %s by %s (%s); %s" % (version, name, actor, self._show(records))

    def switch_problems(self, states, name):
        """Why the log does not hold the user `name` moving a package's switch to each of `states`, in order and
        no other, if it does not."""
        records, actor = self.records(), self._person(name)
        moved = [
            r["after"].get("state") for r in records
            if r.get("table_name") == STATE_TABLE and r.get("action") == UPDATE and r.get("created_by") == actor
            and isinstance(r.get("after"), dict)
        ]  # fmt: skip
        return None if moved == list(states) else "%s (%s) moved the switch to %r, not %r; %s" % (
            name, actor, moved, list(states), self._show(records))  # fmt: skip

    def setting_changes(self, setting):
        """The values the setting was changed to, by anyone, in order (every scenario has one entry to change)."""
        return [
            r["after"].get("value") for r in self.records()
            if r.get("table_name") == SETTING_TABLE and r.get("action") in SETTING_CHANGES
            and isinstance(r.get("after"), dict) and r["after"].get("setting") == setting
        ]  # fmt: skip
