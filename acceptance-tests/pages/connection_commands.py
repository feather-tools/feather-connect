"""The operator's terminal for connections: `fcon connections list|show|set|clear|set-secret|test` and
`fcon connectors check|list`, what they printed, the audit records they left, and a scan of every table
for a secret's value.

The commands run as an operator runs them on the server: on the scenario's own
database (the one the catalog's page object records on), with the run's key for
secrets (FCON_ENCRYPTION_KEY) unless the scenario says the server has none.
`set-secret` reads the value from standard input, never from an argument; every
change gives a reason (`--reason`) and may name the version it read
(`--version`). A change the words make without a reason, as setup, gives
SETUP_REASON.

`fcon connections list` prints a table: CONNECTION, USED BY, SETTINGS ("1 of 2
set"), SECRETS ("0 of 1 set"), LAST TEST ("no test yet", "ok <time> UTC" or
"failed <time> UTC: <reason>"). `fcon connections show <name>` prints a title
line, a last-test line, then a table: SETTING, VALUE, SOURCE, VERSION; a plain
setting's source is `code` or `operator: <who>, <YYYY-MM-DD HH:MM> UTC`, its
value "not set" when neither gives one; a secret, by its secret's name, is
"Set" or "Not set". Columns are apart by two spaces or more. A refusal is a
problem of the error helper: exit 2, an "error: ..." line.

A connection made by a connector package has a read side and a write side: each
side's setting or secret is named `<side>.<name>` (`read.api-key`), in every
command (design decision 4). Testing such a connection runs its package's
self-check (`fcon connections test`, or `fcon connectors check`, which prints
the same): after the first line, "ok: <name>" or "failed: <name>: <reason>",
one line per side, stream and operation, "  <part>: <outcome>[, <detail>]"
(the part "read side", "stream invoices", "operation prices"; the outcome ok,
failed, not tried or not configured), then a line "warning: <text>" for each
warning.

A side that signs in with OAuth2 (openspec/changes/oauth2-tokens) has a Sign-in line in `show`, one per
side, "Sign-in (<side> side): <words>", the words the connection's page uses (pages/connection_pages.py):
"signed in until <when>", "sign-in failed at <when>: <reason>", "paused until <when>: <why>" or "not
signed in yet".

A write side that signs in with the read side's client unless it has its own
(openspec/changes/write-side-read-client) shows in `show` the read side's client id
for its `write.client_id`, the source "read side", and its `write.client-secret` as
"Set (the read side's)", or "Not set (the read side's is for other addresses)" when
the read side's secret was saved for other addresses; its Sign-in line ends ", same
client as the read side" (the page's words, pages/connection_pages.py).

The commands, their flags, the headings and every text the steps rely on live
here; the steps only ask questions.
"""

import json
import re
from datetime import UTC, datetime

import psycopg
from psycopg import sql

from pages import connection_project as cp
from pages import connection_pages as pages
from pages.connection_pages import PAUSED_UNTIL, SIGN_IN_FAILED_AT
from pages.database_commands import Result
from support import stack

CAPABILITY = "Connections"  # the capability whose scenarios these are
CONNECTIONS = "connections"
LIST = "list"
SHOW = "show"
SET = "set"
CLEAR = "clear"
SET_SECRET = "set-secret"
TEST = "test"
CONNECTORS = "connectors"
CHECK = "check"
LIST_CONNECTORS = "list"
REASON_FLAG = "--reason"
VERSION_FLAG = "--version"
PACKAGE_FLAG = "--package"
DATABASE_SETTING = "FCON_DATABASE_URL"
REFUSED_EXIT = 2  # the error helper's exit code for a problem only a person can fix
TEST_FAILED_EXIT = 1
SETUP_REASON = "set up by the acceptance suite"
SETUP_CLIENT_ID = "trial-client"
SECRET_OF_NO_CONSEQUENCE = "s3cret-0f-no-consequence"  # what a scenario sets when its words give no value
FIRST_OPERATOR_REASON = "the first operator's change"
SECOND_OPERATOR_REASON = "the second operator's change"

COLUMNS = re.compile(r"\s{2,}")
LIST_HEADINGS = ("CONNECTION", "USED BY", "SETTINGS", "SECRETS", "LAST TEST")
SHOW_HEADINGS = ("SETTING", "VALUE", "SOURCE", "VERSION")
COUNT = "%d of %d set"
NO_TEST_YET = "no test yet"
FROM_THE_CODE = "code"
NOT_SET = "not set"
SECRET_SET = "Set"
OPERATOR_SOURCE = re.compile(r"^operator: (?P<who>\S.*), (?P<at>\d{4}-\d{2}-\d{2} \d{2}:\d{2}) UTC$")
TEST_OK = re.compile(r"\bok (?P<at>\d{4}-\d{2}-\d{2} \d{2}:\d{2}) UTC\b")
TEST_FAILED = re.compile(r"\bfailed (?P<at>\d{4}-\d{2}-\d{2} \d{2}:\d{2}) UTC: (?P<reason>.+)$", re.MULTILINE)
TIME_FORMAT = "%Y-%m-%d %H:%M"
OK = "ok"
FAILED = "failed"
MASK = "****"  # how the product masks a secret's value in a log line
SECRET_NOT_SET = "Not set"

# A side's setting or secret, as the commands name it (design decision 4).
SIDES = ("read", "write")
SIDE_NAME = "%s.%s"

# The self-check's lines in what a test printed.
CHECK_LINE = re.compile(
    r"^  (?P<part>(?:read|write) side|stream \S+|operation \S+): "
    r"(?P<outcome>ok|failed|not tried|not configured)(?:, (?P<detail>.+))?$"
)
WARNING_LINE = re.compile(r"^warning: (?P<text>.+)$")
SIDE_PART, STREAM_PART, OPERATION_PART = "%s side", "stream %s", "operation %s"
LINE_OK, LINE_NOT_TRIED, LINE_NOT_CONFIGURED = "ok", "not tried", "not configured"
CANT_CHECK_WITHOUT_WRITING = "it can't be checked without writing"
SIGN_IN_LINE = re.compile(r"^Sign-in \((?P<side>read|write) side\): (?P<words>.+)$")  # a side's, in `show`
FLOW_NAMES_WHAT_IT_READS = "a flow names what it reads"  # a general stream's line
NOT_SEPARATED = "writes are not separated from reads"
# A write side's values taken from the read side, as `show` prints them: the page's words.
WITH_NOTE = "%s (%s)"
SECRET_OF_READ_SIDE = WITH_NOTE % (pages.SECRET_SET, pages.READ_SIDES_SECRET)
SECRET_FOR_OTHER_ADDRESSES = WITH_NOTE % (pages.SECRET_NOT_SET, pages.READ_SIDES_SECRET_ELSEWHERE)

# What a refusal's "error:" line names, lower case, by what it refuses.
NOT_A_WHOLE_NUMBER = ("batch_size", "a whole number")
NO_KEY_FOR_SECRETS = ("fcon_encryption_key",)
NEEDS_A_REASON = ("reason",)
CHANGED_SINCE_READ = ("someone else", "since it was read")

# The audit records of connection values.
SETTING_TABLE = "fcon.connection_setting"
SECRET_TABLE = "fcon.connection_secret"
CHANGES = ("insert", "update")
REFUSED = "refused"

# Column types a value could hide in, for the scan of every table.
TEXT_TYPES = ("text", "character varying", "character", "json", "jsonb", "name")
BYTES_TYPE = "bytea"
_COLUMNS_QUERY = """
SELECT table_schema, table_name, column_name, data_type
FROM information_schema.columns
WHERE table_schema NOT IN ('pg_catalog', 'information_schema') AND table_schema NOT LIKE 'pg\\_%%'
ORDER BY table_schema, table_name, ordinal_position
"""


def _now():
    return datetime.now(UTC)


def _minute(moment):
    """The moment, to the minute, as the commands print times."""
    return moment.replace(second=0, microsecond=0)


def _parse_time(text):
    return datetime.strptime(text, TIME_FORMAT).replace(tzinfo=UTC)


class ShownRow:
    """One row of `fcon connections show`: the setting, its value, its source, its version."""

    def __init__(self, columns):
        padded = [*columns, "", "", "", ""]
        self.setting, self.value, self.source, self.version = padded[:4]

    def operator_change(self):
        """(who, when) of an operator's source, or None for another source."""
        found = OPERATOR_SOURCE.match(self.source)
        return (found["who"], _parse_time(found["at"])) if found else None

    def __repr__(self):
        return "%s | %s | %s | %s" % (self.setting, self.value, self.source, self.version)


class ConnectionCommands:
    """The scenario's `fcon connections` commands and what they left behind."""

    def __init__(self, world, project, audit_log, workers, feature_name):
        self.world = world
        self.in_this_capability = feature_name == CAPABILITY  # the steps it shares with the catalog's mean it
        self.project = project
        self.audit_log = audit_log
        self.workers = workers
        self.with_key = True
        self.keys = {stack.ENCRYPTION_KEY_SETTING: stack.ENCRYPTION_KEY}  # the server's now (pages/secrets_key.py changes them)
        self.result = None
        self.results = []  # every command of the scenario, in order
        self.began = _now()  # no change the scenario makes, by command or on a page, is older
        self.started = []  # when each began, in UTC
        self.last_change = None  # (connection, setting, value) of the latest change asked for
        self.last_change_at = None  # when the latest change began, in UTC
        self.read_versions = {}  # (connection, setting) -> the version an operator read
        self.test_result = None
        self.secret_values = []  # every secret value the scenario typed, in order

    # -- the scenario's environment ------------------------------------------

    def server_without_key(self):
        """From now on the commands run without FCON_ENCRYPTION_KEY."""
        self.with_key = False
        self.world.screen.note("the server has no %s" % stack.ENCRYPTION_KEY_SETTING)

    def _settings(self):
        if self.world.scenario_database is None:
            self.world.own_database(upgraded=True)
        settings = {DATABASE_SETTING: self.world.scenario_database}
        if self.with_key:
            settings.update(self.keys)
        return settings

    def run(self, arguments, stdin_text=None):
        """`fcon <arguments>` as an administrator runs it beside the server, with its database and keys, kept with the others."""
        return self._run(arguments, stdin_text=stdin_text)

    def _run(self, arguments, stdin_text=None):
        settings = self._settings()
        started = _now()
        process = stack.start_fcon(arguments, settings, stdin_text=stdin_text)
        code, out, err, timed_out = stack.finish_fcon(process)
        result = Result(" ".join(arguments), code, out, err, timed_out)
        self.world.screen.command("fcon " + result.command, out + err, code)
        self.results.append(result)
        self.started.append(started)
        self.result = result
        return result

    # -- the commands --------------------------------------------------------

    def list_connections(self):
        return self._run([CONNECTIONS, LIST])

    def show(self, name):
        return self._run([CONNECTIONS, SHOW, name])

    @staticmethod
    def _change_flags(reason, version):
        flags = []
        if reason is not None:
            flags += [REASON_FLAG, reason]
        if version is not None:
            flags += [VERSION_FLAG, str(version)]
        return flags

    def set(self, name, setting, value, reason=None, version=None):
        """`fcon connections set <name> <setting> <value>`: `setting` as the words name it ("base address")."""
        field = cp.SETTING_FIELDS[setting]
        self.last_change = (name, field, value)
        self.last_change_at = _now()
        return self._run([CONNECTIONS, SET, name, field, value, *self._change_flags(reason, version)])

    def clear(self, name, setting, reason=None, version=None):
        field = cp.SETTING_FIELDS[setting]
        self.last_change = (name, field, None)
        self.last_change_at = _now()
        return self._run([CONNECTIONS, CLEAR, name, field, *self._change_flags(reason, version)])

    def set_secret(self, name, secret, value, reason=None, version=None):
        """`fcon connections set-secret <name> <secret>`, the value typed on standard input."""
        self.last_change = (name, secret, None)
        self.secret_values.append(value)
        self.last_change_at = _now()
        return self._run([CONNECTIONS, SET_SECRET, name, secret, *self._change_flags(reason, version)],
                         stdin_text=value + "\n")  # fmt: skip

    def test(self, name, folder=None):
        """`fcon connections test <name> --package <folder>`, by default the connections scenarios' package."""
        folder = folder or self.project.folder
        self.test_result = self._run([CONNECTIONS, TEST, name, PACKAGE_FLAG, str(folder)])
        return self.test_result

    def check_connector(self, name, folder):
        """`fcon connectors check <name> --package <folder>`: the same test as `fcon connections test`."""
        self.test_result = self._run([CONNECTORS, CHECK, name, PACKAGE_FLAG, str(folder)])
        return self.test_result

    def list_connectors(self):
        """`fcon connectors list`: the connector packages the recorded code uses (pages/connector_listing.py reads it)."""
        return self._run([CONNECTORS, LIST_CONNECTORS])

    @staticmethod
    def side_name(side, name):
        """A side's setting or secret as the commands name it: ("read", "api-key") -> "read.api-key"."""
        if side not in SIDES:
            raise AssertionError("a connection's sides are %r, not %s" % (SIDES, side))
        return SIDE_NAME % (side, name)

    def set_side_secret(self, name, side, secret, value, reason=None):
        """`fcon connections set-secret <name> <side>.<secret>`, the value typed on standard input."""
        return self.set_secret(name, self.side_name(side, secret), value, reason=reason)

    def set_side_setting(self, name, side, setting, value, reason=None):
        """`fcon connections set <name> <side>.<setting> <value>`, the setting by its field's name (`token_url`)."""
        field = self.side_name(side, setting)
        self.last_change = (name, field, value)
        self.last_change_at = _now()
        return self._run([CONNECTIONS, SET, name, field, value, *self._change_flags(reason, None)])

    @staticmethod
    def is_connection(name):
        """Whether a name the words give is the connection's, not a catalog entry's."""
        return name == cp.CONNECTION

    # -- setup ---------------------------------------------------------------

    def _done(self, result, what):
        if not result.ended_well():
            raise AssertionError("%s did not work: %r" % (what, result))

    def has_set(self, name, setting, value, reason=SETUP_REASON):
        """As setup: the operator's value of the setting."""
        self._done(self.set(name, setting, value, reason=reason), "setting the %s of %s" % (setting, name))

    def has_set_secret(self, name, secret, value, reason=SETUP_REASON):
        """As setup: the operator's value of the secret."""
        self._done(self.set_secret(name, secret, value, reason=reason), "setting the secret %s of %s" % (secret, name))

    def has_set_side_setting(self, name, side, setting, value, reason=SETUP_REASON):
        """As setup: the operator's value of a side's setting, by its field's name (`host`)."""
        result = self.set_side_setting(name, side, setting, value, reason=reason)
        self._done(result, "setting the %s side's %s of %s" % (side, setting, name))

    def has_set_side_secret(self, name, side, secret, value, reason=SETUP_REASON):
        """As setup: the operator's value of a side's secret."""
        result = self.set_side_secret(name, side, secret, value, reason=reason)
        self._done(result, "setting the %s side's secret %s of %s" % (side, secret, name))

    def ready_to_connect(self, name):
        """As setup: the client id the code leaves to the operator, which every sign-in needs."""
        self.has_set(name, "client id", SETUP_CLIENT_ID)

    def worker_hosting(self):
        """As setup: the connection ready to connect, and a worker on the package's folder, seen live and hosting it."""
        self.project.ensure_recorded()
        self.ready_to_connect(cp.CONNECTION)
        self.workers.folders[(cp.PACKAGE, cp.VERSION)] = self.project.folder
        why = self.workers.running((cp.PACKAGE, cp.VERSION))
        if why is not None:
            raise AssertionError(why)

    def no_worker_hosting(self):
        """Why `fcon workers` lists a live worker hosting the package, if it does."""
        listing, result = self.workers.list_workers()
        if listing is None:
            return "the workers could not be listed: %r" % result
        hosting = [worker for worker in self.workers.live(listing) if (cp.PACKAGE, cp.VERSION) in self.workers.hosts(worker)]
        return "a live worker hosts %s %s: %r" % (cp.PACKAGE, cp.VERSION, hosting) if hosting else None

    def read_version(self, name, setting):
        """The version of the setting `show` gives an operator, remembered as the one read."""
        row, shown = self.row(name, cp.SETTING_FIELDS[setting])
        if row is None or not row.version.isdigit():
            raise AssertionError("the %s of %s shows no version: %s" % (setting, name, shown))
        self.read_versions[(name, setting)] = int(row.version)
        return int(row.version)

    # -- reading what they printed -------------------------------------------

    @staticmethod
    def _rows(result, headings):
        """The rows under the line of headings, each a list of its columns; None when there is no such line."""
        lines = result.output.splitlines()
        for index, line in enumerate(lines):
            if tuple(COLUMNS.split(line.strip())[: len(headings)]) == headings:
                return [COLUMNS.split(row.strip()) for row in lines[index + 1 :] if row.strip()]
        return None

    def listed(self, name):
        """The row of `fcon connections list` for that connection, as a dict by heading; and what was shown."""
        result = self.list_connections()
        rows = self._rows(result, LIST_HEADINGS)
        if not result.ended_well() or rows is None:
            raise AssertionError("the connections could not be listed: %r" % result)
        found = next((row for row in rows if row[0] == name), None)
        return (dict(zip(LIST_HEADINGS, found + [""] * len(LIST_HEADINGS), strict=False)) if found else None), repr(result)

    def rows(self, name):
        """The rows of `fcon connections show <name>`, by setting; and what was shown."""
        result = self.show(name)
        rows = self._rows(result, SHOW_HEADINGS)
        if not result.ended_well() or rows is None:
            raise AssertionError("the connection %s could not be shown: %r" % (name, result))
        return {row[0]: ShownRow(row) for row in rows}, repr(result)

    def row(self, name, setting):
        """The row of that setting (a field's or a secret's name) in `show`, or None; and what was shown."""
        rows, shown = self.rows(name)
        return rows.get(setting), shown

    # -- questions the steps ask ---------------------------------------------

    def lists(self, name, used_by, settings, secrets):
        """Why the list does not show the connection used by that entry, with those counts and no test yet."""
        row, shown = self.listed(name)
        if row is None:
            return "%s is not listed\n%s" % (name, shown)
        expected = {"USED BY": used_by, "SETTINGS": COUNT % settings, "SECRETS": COUNT % secrets,
                    "LAST TEST": NO_TEST_YET}  # fmt: skip
        wrong = {heading: row[heading] for heading, value in expected.items() if row[heading] != value}
        return ("expected %r, got %r\n%s" % (expected, wrong, shown)) if wrong else None

    def lists_secrets(self, name, used_by, secrets):
        """Why the list does not show the connection used by that entry, with that count of secrets set, if not."""
        row, shown = self.listed(name)
        if row is None:
            return "%s is not listed\n%s" % (name, shown)
        expected = {"USED BY": used_by, "SECRETS": COUNT % secrets}
        wrong = {heading: row[heading] for heading, value in expected.items() if row[heading] != value}
        return ("expected %r, got %r\n%s" % (expected, wrong, shown)) if wrong else None

    def shows_from_code(self, name, setting, value):
        """Why the setting does not show that value, from the code, if it does not."""
        row, shown = self.row(name, cp.SETTING_FIELDS[setting])
        if row is None or (row.value, row.source) != (value, FROM_THE_CODE):
            return "expected the %s %r from the code, got %r\n%s" % (setting, value, row, shown)
        return None

    def shows_not_set(self, name, setting):
        row, shown = self.row(name, cp.SETTING_FIELDS[setting])
        if row is None or row.value != NOT_SET:
            return "expected the %s not set, got %r\n%s" % (setting, row, shown)
        return None

    def shows_value(self, name, setting, value):
        """Why the setting does not show that value in force, whatever its source, if it does not."""
        row, shown = self.row(name, cp.SETTING_FIELDS[setting])
        return None if row is not None and row.value == value else "expected the %s %r, got %r\n%s" % (
            setting, value, row, shown)  # fmt: skip

    def _changed_by_operator(self, row, shown, since):
        """Why the row's source is not an operator's change, by someone, at a time from `since` to now."""
        change = row.operator_change() if row is not None else None
        if change is None:
            return "expected a source naming the operator and the time, got %r\n%s" % (row, shown)
        _who, at = change
        if not _minute(since) <= at <= _now():
            return "the change is shown at %s, not between %s and now\n%s" % (at, _minute(since), shown)
        return None

    def shows_side_secret(self, name, side, secret, is_set):
        """Why the side's secret does not show as set (or as not set), if it does not."""
        wanted = SECRET_SET if is_set else SECRET_NOT_SET
        row, shown = self.row(name, self.side_name(side, secret))
        if row is None or row.value != wanted:
            return "expected the %s side's secret %s shown as %r, got %r\n%s" % (side, secret, wanted, row, shown)
        return None

    def side_secret_without_values(self, name, side, secret, values):
        """Why `show` does not print the side's secret as set, or prints one of `values` anywhere, if either."""
        problem = self.shows_side_secret(name, side, secret, is_set=True)
        if problem is not None:
            return problem
        shown = self.result
        if any(value in shown.output + shown.errors for value in values):
            return "the output of `fcon %s` holds a sign-in secret's value" % shown.command  # never the value itself
        return None

    def sign_in_line(self, name, side):
        """The words of the side's Sign-in line in `show`, or None when it prints none or more than one; and what was shown."""
        result = self.show(name)
        if not result.ended_well():
            raise AssertionError("the connection %s could not be shown: %r" % (name, result))
        words = [found["words"] for line in result.lines()
                 if (found := SIGN_IN_LINE.match(line.strip())) and found["side"] == side]  # fmt: skip
        return (words[0] if len(words) == 1 else None), repr(result)

    def shows_side_setting_from_read_side(self, name, side, setting, value):
        """Why `show` does not print the side's setting (`client_id`) with that value, from the read side, if not."""
        row, shown = self.row(name, self.side_name(side, setting))
        if row is None or (row.value, row.source) != (value, pages.READ_SIDE_SOURCE):
            return "expected the %s side's %s %r from the %s, got %r\n%s" % (
                side, setting, value, pages.READ_SIDE_SOURCE, row, shown)  # fmt: skip
        return None

    def shows_side_secret_as(self, name, side, secret, state):
        """Why `show` does not print the side's secret in that state (SECRET_OF_READ_SIDE...), if it does not."""
        row, shown = self.row(name, self.side_name(side, secret))
        if row is None or row.value != state:
            return "expected the %s side's secret %s shown as %r, got %r\n%s" % (side, secret, state, row, shown)
        return None

    def not_signed_in_yet(self, name, side):
        """Why `show` does not print the side's Sign-in line as not signed in yet, if it does not."""
        words, shown = self.sign_in_line(name, side)
        if words is None or not words.startswith(pages.NOT_SIGNED_IN_YET):
            return "expected the %s side %r; its Sign-in line reads %r\n%s" % (side, pages.NOT_SIGNED_IN_YET, words, shown)
        return None

    def sign_in_not_failed(self, name, side):
        """Why `show` prints no Sign-in line for the side, or one saying its sign-in failed or is paused, if it does."""
        words, shown = self.sign_in_line(name, side)
        if words is None or SIGN_IN_FAILED_AT.search(words) or PAUSED_UNTIL in words:
            return "expected the %s side's Sign-in line, not failed or paused; it reads %r\n%s" % (side, words, shown)
        return None

    def lists_secrets_set(self, name, secrets):
        """Why the list does not show the connection with (set, total) of its secrets set, if it does not."""
        row, shown = self.listed(name)
        if row is None:
            return "%s is not listed\n%s" % (name, shown)
        wanted = COUNT % secrets
        return None if row["SECRETS"] == wanted else "expected %r secrets, got %r\n%s" % (wanted, row["SECRETS"], shown)

    def shows_operator_value(self, name, setting, value):
        """Why the setting does not show that value, from the operator, with who and when, if it does not."""
        row, shown = self.row(name, cp.SETTING_FIELDS[setting])
        if row is None or row.value != value:
            return "expected the %s %r, got %r\n%s" % (setting, value, row, shown)
        return self._changed_by_operator(row, shown, self.began)

    def shows_secret_set(self, name, secret, version=None):
        """Why the secret does not show as set, by the operator, with who and when (and at that version)."""
        row, shown = self.row(name, secret)
        if row is None or row.value != SECRET_SET:
            return "expected the secret %s shown as %r, got %r\n%s" % (secret, SECRET_SET, row, shown)
        if version is not None and row.version != str(version):
            return "expected the secret %s at version %d, got %r\n%s" % (secret, version, row, shown)
        return self._changed_by_operator(row, shown, self.last_change_at if version else self.began)

    def shows_secret_set_at_second_change(self, name, secret):
        """The secret's second change: version 2, its time from the latest change's start to now."""
        return self.shows_secret_set(name, secret, version=2)

    def _refused_saying(self, words):
        """Why the latest command was not refused through the error helper, its error line naming `words`."""
        result = self.result
        errors = [line.lower() for line in result.lines() if line.startswith("error:")]
        named = any(all(word in line for word in words) for line in errors)
        if result.timed_out or result.exit_code != REFUSED_EXIT or not named:
            return "expected exit %d and an error line naming %r; %r" % (REFUSED_EXIT, words, result)
        return None

    def refused_as_not_a_whole_number(self):
        return self._refused_saying(NOT_A_WHOLE_NUMBER)

    def refused_for_no_key(self):
        return self._refused_saying(NO_KEY_FOR_SECRETS)

    def refused_for_no_reason(self):
        return self._refused_saying(NEEDS_A_REASON)

    def refused_as_changed_since_read(self, setting):
        return self._refused_saying((*CHANGED_SINCE_READ, cp.SETTING_FIELDS[setting]))

    # -- tests -----------------------------------------------------------------

    def test_said_ok(self):
        result = self.test_result
        said = any(line.strip().lower().startswith(OK) for line in result.lines())
        return None if result.ended_well() and said else "expected the test to say ok; %r" % result

    def test_failed_saying(self, reason):
        result = self.test_result
        said = any(FAILED in line.lower() and reason in line for line in result.lines())
        if result.timed_out or result.exit_code != TEST_FAILED_EXIT or not said:
            return "expected exit %d and a line saying it failed, %r; %r" % (TEST_FAILED_EXIT, reason, result)
        return None

    def check_lines(self):
        """The self-check's lines the latest test printed, by part: (outcome, detail); and its warnings."""
        lines, warnings = {}, []
        for line in self.test_result.lines():
            if found := CHECK_LINE.match(line):
                lines[found["part"]] = (found["outcome"], found["detail"])
            elif found := WARNING_LINE.match(line):
                warnings.append(found["text"])
        return lines, warnings

    @staticmethod
    def side_part(side):
        return SIDE_PART % side

    @staticmethod
    def stream_part(stream):
        return STREAM_PART % stream

    @staticmethod
    def operation_part(operation):
        return OPERATION_PART % operation

    def test_said_ok_with(self, outcomes):
        """Why the latest test did not say OK with those lines (part -> outcome), whatever their details, if it did not."""
        problem = self.test_said_ok()
        if problem is not None:
            return problem
        lines, _warnings = self.check_lines()
        wrong = {part: lines.get(part) for part, outcome in outcomes.items() if (lines.get(part) or (None,))[0] != outcome}
        return None if not wrong else "expected the lines %r, got %r; %r" % (outcomes, wrong, self.test_result)

    def line_says(self, part, outcome, detail):
        """Why the latest test's line for that part does not say that outcome and detail, if it does not."""
        lines, _warnings = self.check_lines()
        if lines.get(part) != (outcome, detail):
            return "expected the line %r: %s, %s; %r" % (part, outcome, detail, self.test_result)
        return None

    def line_outcome(self, part, outcome):
        """Why the latest test's line for that part does not say that outcome, whatever its detail, if it does not."""
        lines, _warnings = self.check_lines()
        if (lines.get(part) or (None,))[0] != outcome:
            return "expected the line %r to say %s; %r" % (part, outcome, self.test_result)
        return None

    def line_failed_saying(self, part, text):
        """Why the latest test's line for that part does not say it failed, its detail holding `text`, if it does not."""
        outcome, detail = self.check_lines()[0].get(part) or (None, None)
        if outcome != FAILED or text not in (detail or ""):
            return "expected the line %r to say it failed, saying %r; %r" % (part, text, self.test_result)
        return None

    def test_not_warned(self, text):
        """Why the latest test printed a warning holding `text`, if it did."""
        _lines, warnings = self.check_lines()
        found = [warning for warning in warnings if text in warning]
        return "expected no warning saying %r; %r" % (text, self.test_result) if found else None

    def test_warned(self, text):
        """Why the latest test did not say OK with a warning holding `text`, if it did not."""
        problem = self.test_said_ok()
        _lines, warnings = self.check_lines()
        if problem is None and not any(text in warning for warning in warnings):
            problem = "expected a warning saying %r; %r" % (text, self.test_result)
        return problem

    def _last_test_time_problem(self, at, shown):
        since = _minute(self.started[self.results.index(self.test_result)])
        return None if since <= at <= _now() else "the last test is shown at %s, not since %s\n%s" % (at, since, shown)

    def shows_last_test_ok(self, name):
        result = self.show(name)
        found = TEST_OK.search(result.output) if result.ended_well() else None
        if found is None:
            return "expected the last test shown as ok, with its time; %r" % result
        return self._last_test_time_problem(_parse_time(found["at"]), repr(result))

    def shows_last_test_failed(self, name, reason):
        result = self.show(name)
        found = TEST_FAILED.search(result.output) if result.ended_well() else None
        if found is None or reason not in found["reason"]:
            return "expected the last test shown as failed, with %r and its time; %r" % (reason, result)
        return self._last_test_time_problem(_parse_time(found["at"]), repr(result))

    # -- the audit log -----------------------------------------------------------

    def audit_change_problems(self, name, setting, value, reason):
        """Why the audit log has no first change of the setting to `value`, from no operator value, with the reason."""
        records = self.audit_log.records()
        field = cp.SETTING_FIELDS[setting]
        for record in records:
            after = record.get("after") if isinstance(record.get("after"), dict) else {}
            before = record.get("before") if isinstance(record.get("before"), dict) else {}
            if (record.get("table_name") == SETTING_TABLE and record.get("action") in CHANGES
                    and name in json.dumps([record.get("row_key"), after]) and after.get("setting") == field
                    and after.get("value") == value and before.get("value") is None
                    and record.get("reason") == reason):  # fmt: skip
                return None
        return "no audit record of %s's %s changed from no operator value to %r with the reason %r\n%s" % (
            name, field, value, reason, self.audit_log._show(records))  # fmt: skip

    def audit_refusal_problems(self):
        """Why the audit log has no refused record of the latest change, naming its connection, if it has none."""
        name, setting, _value = self.last_change
        records = self.audit_log.records()
        for record in records:
            text = json.dumps([record.get(field) for field in ("row_key", "before", "after")])
            if (record.get("table_name") in (SETTING_TABLE, SECRET_TABLE) and record.get("action") == REFUSED
                    and name in text and setting in text and record.get("reason")):  # fmt: skip
                return None
        return "no refused audit record of %s's %s\n%s" % (name, setting, self.audit_log._show(records))

    # -- where a secret's value could show -----------------------------------------

    def _logs(self):
        """Every log of the run's servers and the scenario's workers: (where, text)."""
        found = [(path.name, path.read_text(encoding="utf-8", errors="replace")) for path in stack.LOGS.glob("*.log")]
        if self.workers.log is not None:
            found.append(("the worker", self.workers.output()))
        return found

    def logs_holding(self, value):
        """Every log of the run's servers and the scenario's workers that holds `value`."""
        return ["the log %s" % where for where, text in self._logs() if value in text]

    def places_holding(self, value):
        """Every command output, log and audit record of the scenario that holds `value`."""
        places = ["the output of `fcon %s`" % result.command for result in self.results
                  if value in result.output + result.errors]  # fmt: skip
        places += self.logs_holding(value)
        places += ["the audit record %s %s" % (record.get("table_name"), record.get("action"))
                   for record in self.audit_log.records() if value in json.dumps(record, default=str)]  # fmt: skip
        return places

    def database_places_holding(self, value):
        """Every column of every table of the scenario's database whose text or bytes hold `value`."""
        places = []
        with psycopg.connect(self.world.scenario_database, autocommit=True) as connection:
            for schema, table, column, data_type in connection.execute(_COLUMNS_QUERY).fetchall():
                where = sql.SQL("{}.{}").format(sql.Identifier(schema), sql.Identifier(table))
                if data_type == BYTES_TYPE:
                    test = sql.SQL("position(%(bytes)s::bytea in {}) > 0").format(sql.Identifier(column))
                elif data_type in TEXT_TYPES or data_type == "ARRAY" or data_type == "USER-DEFINED":
                    test = sql.SQL("strpos({}::text, %(text)s) > 0").format(sql.Identifier(column))
                else:
                    continue
                query = sql.SQL("SELECT count(*) FROM {} WHERE {}").format(where, test)
                (count,) = connection.execute(query, {"bytes": value.encode("utf-8"), "text": value}).fetchone()
                if count:
                    places.append("%s.%s.%s (%d rows)" % (schema, table, column, count))
        self.world.screen.note("every table of the database read: %d places hold the value" % len(places))
        return places

    # -- a run's read ------------------------------------------------------------

    def run_the_read(self):
        """A run of the flow that reads the dataset, on a worker for the package's folder, to its end."""
        project = self.project
        run_id = self.workers.run_project_flow(project.folder, cp.PACKAGE, cp.FLOW, cp.VERSION)
        return self.workers.run_succeeded(run_id)

    def read_used(self, base_address, key):
        """Why the read's record does not say it used that base address and that key, if it does not."""
        records = self.workers.engine_work(
            "stored", {"package": cp.PACKAGE, "dataset": cp.DATASET, "state": "sealed"})["records"]  # the run sealed its read
        used = [(r.get(cp.USED_BASE_ADDRESS), r.get(cp.KEY_DIGEST)) for r in records]
        if used == [(base_address, cp.digest(key))]:
            return None
        return "expected the read to use %r and the key's digest %s; its records: %r" % (
            base_address, cp.digest(key), records)  # fmt: skip

    def log_masks(self, key):
        """Why the worker's log does not show the read's sign-in line with the key masked, if it does not."""
        output = self.workers.output()
        lines = [line for line in output.splitlines() if cp.SIGNING_IN in line]
        if key in output:
            return "the worker's log holds the key:\n%s" % output
        if not lines or not all(cp.SIGNING_IN + " " + MASK in line for line in lines):
            return "expected the line %r followed by %r in the worker's log:\n%s" % (cp.SIGNING_IN, MASK, output)
        return None

