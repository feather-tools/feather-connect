"""An environment and the server commands: the server-commands scenarios.

An environment ("staging", "production") is a server of the scenario's own,
started on its own upgraded database with FCON_ENVIRONMENT naming it (and
FCON_PROTECTED=on when the scenario says it is protected), as World starts a
product of the scenario's own. An administrator makes and revokes its tokens
with `fcon tokens add|revoke` on that database, as on the server's machine.
A token belongs to a user and never acts above them: the user is added with
`fcon users add` (pages/user_commands.py), with the token's role, before the
token is made for them, and is demoted or disabled with `fcon users set-role`
and `fcon users disable`. A token the scenario made without naming a user
belongs to a user of its own, "<token>-bot". A publishing token
(`fcon tokens add ... --publish`, package-registry design decision 7) is an
operator's, made for an operator, and may do nothing but publish.
The user's commands (`fcon status`, `runs`, `retry`, `deliveries`, `check --env`) find the
environment through FCON_ENV_<NAME>_URL and FCON_ENV_<NAME>_TOKEN, and run
through the project commands' page object, which keeps each exit code, output
and JSON answer.

The scenarios' data comes through the product's own paths where it has one:
the flow's package is recorded with `fcon catalog record` (pages/
catalog_commands.py), and runs and tasks are added, claimed and ended through
the engine's functions (support/engine_work.py), as the scheduler (#44) and
the workers will. No command takes an operator's value of a connector's
setting yet (`fcon settings set` knows only the product's own settings), so
that value is written through the store's helper.

"A plain http address on another machine" is http://127.0.0.2:<port>, where a
listener of the scenario's own counts every connection: the command line
treats any host but localhost, 127.0.0.1 and ::1 as another machine, and the
listener proves whether anything was sent.

Every command, flag, variable and text the steps rely on lives here.
"""

import json
import re
import secrets
import shutil
import socket
import subprocess
import tempfile
import threading
import time
from pathlib import Path

import psycopg

from pages.database_commands import Result
from support import stack

# The server's settings.
ENVIRONMENT_SETTING = "FCON_ENVIRONMENT"
PROTECTED_SETTING = "FCON_PROTECTED"
PROTECTED_ON = "on"
DATABASE_SETTING = "FCON_DATABASE_URL"

# The commands and their flags.
TOKENS, ADD, REVOKE = "tokens", "add", "revoke"
ROLE_FLAG = "--role"
USER_FLAG = "--user"
APPROVER_FLAG = "--approver"  # `fcon tokens add` and `fcon users add`: may decide holds (delivery-ledger)
EXPIRES_FLAG = "--expires-in-days"
PERSONAL_DATA_FLAG = "--personal-data"  # `fcon tokens add`: it may see personal data (server-commands)
PUBLISH_FLAG = "--publish"  # `fcon tokens add`: a token that may only publish (package-registry)
STATUS, RUNS, RETRY, CHECK = "status", "runs", "retry", "check"
ENV_FLAG = "--env"
FLOW_FLAG = "--flow"
REASON_FLAG = "--reason"
JSON_FLAG = "--json"
TOKEN_PREFIX = "fcon_"

# Exit codes, as the project commands give them.
FINE, FAILING, REFUSED = 0, 1, 2

# The token the user's commands send when the scenario gives them none: an operator's.
USERS_TOKEN = "user"
VIEWER = "viewer"
OPERATOR = "operator"
TOKENS_OWN_USER = "%s-bot"  # the user of a token whose scenario named none
GIVEN_PASSWORD = "given-%s-0001"  # a token's user never signs in: the password `fcon users add` is given

# What the commands say.
STATUS_HEADINGS = ("FLOW", "LAST RUN", "WHEN")
RUNS_HEADINGS = ("WHEN", "FLOW", "STATE", "RUN")
FAILED = "failed"
FAILED_TASK = "  failed %s task %s"  # under its run in `fcon runs`
NOT_VALID = "the token is not valid for %s"
ASK_FOR_A_NEW_TOKEN = "Ask an administrator of %s for a new token"
MUST_BE_HTTPS = "must start with https://"
RETRY_NEEDS = "only an operator or above may retry tasks"
ONLY_PUBLISH = "the token may only publish"
NEEDS_A_REASON = "%s needs a reason for every change"
QUEUED_AGAIN = "the deliver task %s is queued to run again."
DELIVERIES, SKIP, REVERSE = "deliveries", "skip", "reverse"  # `fcon deliveries <action> <delivery> ...` (#209)
SKIPPED = "delivery %s is skipped"
NO_VALUE_ON = "%s has no value on %s"
QUEUED = "queued"

# The scenarios' package: its version on the environment, and an earlier one of the developer's project.
VERSION = "1.0"
EARLIER_VERSION = "0.0.1"
READ_ERROR = "the shop's server refused the read"
DELIVERY_ERROR = "crm answered 400: the record is not valid"

# Another machine, to the command line: any host but localhost, 127.0.0.1 and ::1.
ANOTHER_MACHINE = "127.0.0.2"
LISTENER_SETTLES_S = 2

ENGINE_WORK = stack.ACCEPTANCE / "support" / "engine_work.py"

_CATALOG_SCRIPT = """
import sys
import fcon_sdk as fc

fc.write_catalog(sys.argv[1], fc.import_declarations(sys.argv[2]), package=sys.argv[3], version=sys.argv[4])
"""

_EXPIRES_EARLIER = """
    UPDATE fcon.api_token
    SET created_at = created_at - make_interval(days => %(days)s), expires_at = expires_at - make_interval(days => %(days)s)
    WHERE name = %(name)s RETURNING id
"""
# The user's right to see personal data, which no command grants yet: `fcon users` has no flag for it.
_USER_SEES_PERSONAL_DATA = "UPDATE fcon.user SET is_personal_data_reader = true WHERE name = %(name)s RETURNING id"
_TASK_STATE = "SELECT state FROM fcon.task WHERE id = %(id)s"
_TASKS_DELIVERY = "SELECT delivery_id FROM fcon.task WHERE id = %(id)s"
# The audit records of a delivery's changes: who made each, and why (#209).
_DELIVERY_CHANGES = """
    SELECT created_by, reason FROM fcon.audit
    WHERE table_name = 'fcon.delivery' AND row_key = %(id)s AND action = 'update' ORDER BY created_at, id
"""
_TOKENS_USER = "SELECT 'token:' || id::text FROM fcon.api_token WHERE name = %(name)s"


def _variable(environment, what):
    """FCON_ENV_<NAME>_URL or _TOKEN, as the command line reads them."""
    return "FCON_ENV_%s_%s" % (environment.upper().replace("-", "_"), what)


def package_of(flow):
    """"shop-flows.orders-sync" -> "shop-flows"."""
    return flow.split(".", 1)[0]


class Listener:
    """A port of the scenario's own on "another machine", counting every connection made to it."""

    def __init__(self):
        self._socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._socket.bind((ANOTHER_MACHINE, 0))
        self._socket.listen()
        self._socket.settimeout(0.2)
        self.port = self._socket.getsockname()[1]
        self.connections = 0
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._accept, name="acceptance-listener", daemon=True)
        self._thread.start()

    def _accept(self):
        while not self._stop.is_set():
            try:
                connection, _ = self._socket.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            self.connections += 1
            connection.close()

    @property
    def url(self):
        return "http://%s:%d" % (ANOTHER_MACHINE, self.port)

    def answers(self):
        """Whether a connection of the test's own reaches it: that it would have counted the command's."""
        before = self.connections
        with socket.create_connection((ANOTHER_MACHINE, self.port), timeout=5):
            pass
        deadline = time.monotonic() + LISTENER_SETTLES_S
        while self.connections == before and time.monotonic() < deadline:
            time.sleep(0.05)
        return self.connections > before

    def close(self):
        self._stop.set()
        self._socket.close()
        self._thread.join(timeout=5)


class ServerCommands:
    """The scenario's environment, its tokens and data, and the user's server commands."""

    def __init__(self, world, catalog, project, users):
        self.world = world
        self.catalog = catalog
        self.project = project
        self.users = users  # pages/user_commands.py, on the environment's database once it is started
        self.environment = None  # the name of the environment started
        self.protected = False
        self.tokens = {}  # name -> the token `fcon tokens add` printed
        self.settings = {}  # FCON_ENV_* for the user's commands
        self.listener = None
        self.recorded = set()  # the flows whose package is in the environment's catalog
        self.failed_run = None  # (run id, read task id) of the flow's last run, which failed
        self.failed_delivery = None  # the failed deliver task's id
        self.answer = None  # the latest server command's answer
        self.as_json = False
        self._folder = None

    # -- the environment and its tokens ------------------------------------------

    def _scratch(self):
        """A folder of the scenario's own, for scripts and definitions files."""
        if self._folder is None:
            self._folder = Path(tempfile.mkdtemp(prefix="fcon-server-commands-"))
        return self._folder

    def start(self, environment, protected=False):
        """The environment's server, started once in the scenario, on its own database."""
        if self.environment is not None:
            assert self.environment == environment, "the scenario has %s already" % self.environment
            return
        self.world.name_in_settings(ENVIRONMENT_SETTING, environment)
        if protected:
            self.world.name_in_settings(PROTECTED_SETTING, PROTECTED_ON)
        self.world.start_own_product()
        self.environment, self.protected = environment, protected
        self.settings[_variable(environment, "URL")] = self.world.base_url

    def _admin(self, arguments):
        """`fcon <arguments>` on the server's machine: on the environment's database."""
        code, out, err, timed_out = stack.finish_fcon(
            stack.start_fcon(arguments, {DATABASE_SETTING: self.world.scenario_database})
        )
        result = Result(" ".join(arguments), code, out, err, timed_out)
        shown = "\n".join(line for line in (out + err).splitlines() if TOKEN_PREFIX not in line)  # never a token
        self.world.screen.command("fcon " + result.command, shown, code)
        if not result.ended_well():
            raise AssertionError(
                "an administrator's command failed: fcon %s, exit %s, timed out %s:\n%s"
                % (result.command, code, timed_out, shown)
            )
        return out

    def _user(self, name, role, approver=False):
        """The user `name` with `role` (and the approver grant, when asked), added by `fcon users add`
        unless the scenario has them already."""
        if name not in self.users.given_passwords:
            extra = [APPROVER_FLAG] if approver else []
            self.users.add_with_given_password(name, role, GIVEN_PASSWORD % name, extra=extra)

    def may_see_personal_data(self, name):
        """The user `name` may see personal data, written to the environment's database."""
        with psycopg.connect(self.world.scenario_database, autocommit=True) as connection:
            given = connection.execute(_USER_SEES_PERSONAL_DATA, {"name": name}).fetchall()
        assert len(given) == 1, "no user %s to give the right to" % name
        self.world.screen.note("%s may see personal data (the right given in the database)" % name)

    def add_token(self, name, role, user, expires_in_days=None, approver=False, user_is_approver=False,
                  publish=False, personal_data=False):  # fmt: skip
        """`fcon tokens add <name> --user <user> --role <role> [--approver] [--publish] [--personal-data]`, the user
        added first (an approver, when asked): the token it printed, kept. A token never sees more than its user, so
        one that may see personal data has its user given that right too."""
        self._user(user, role, approver=user_is_approver)
        if personal_data:
            self.may_see_personal_data(user)
        arguments = [TOKENS, ADD, name, USER_FLAG, user, ROLE_FLAG, role]
        if expires_in_days is not None:
            arguments += [EXPIRES_FLAG, str(expires_in_days)]
        if approver:
            arguments.append(APPROVER_FLAG)
        if publish:
            arguments.append(PUBLISH_FLAG)
        if personal_data:
            arguments.append(PERSONAL_DATA_FLAG)
        printed = [line for line in self._admin(arguments).splitlines() if line.startswith(TOKEN_PREFIX)]
        assert len(printed) == 1, "`fcon tokens add` printed %d tokens" % len(printed)
        self.tokens[name] = printed[0]
        return printed[0]

    def revoke(self, name):
        self._admin([TOKENS, REVOKE, name])

    def _user_changed(self, result):
        if not result.ended_well():
            raise AssertionError("an administrator's command failed: %r" % result)

    def make_viewer(self, user):
        """`fcon users set-role <user> viewer`."""
        self._user_changed(self.users.set_role(user, VIEWER))

    def disable(self, user):
        """`fcon users disable <user>`."""
        self._user_changed(self.users.disable(user))

    def made_days_ago(self, name, days):
        """The token's times moved back `days` days, as if it had been made then."""
        with psycopg.connect(self.world.scenario_database, autocommit=True) as connection:
            moved = connection.execute(_EXPIRES_EARLIER, {"name": name, "days": days}).fetchall()
        assert len(moved) == 1, "no token %s to move back" % name
        self.world.screen.note("the token %s made %d days ago (its times moved back)" % (name, days))

    def use_token(self, name):
        """The user's commands send the token `name` to the environment."""
        self.settings[_variable(self.environment, "TOKEN")] = self.tokens[name]
        self.token_name = name
        self.world.screen.note("%s set to the token %s" % (_variable(self.environment, "TOKEN"), name))

    def own_token(self, name, role, user=None):
        """A token `name` with `role`, belonging to `user` or a user of its own, made and used."""
        self.add_token(name, role, user or TOKENS_OWN_USER % name)
        self.use_token(name)

    def own_publishing_token(self, name, user=None):
        """A publishing token `name`, an operator's, for `user` or an operator of its own, made and used."""
        self.add_token(name, OPERATOR, user or TOKENS_OWN_USER % name, publish=True)
        self.use_token(name)

    def has_token(self):
        """Whether the user's commands send a token to the environment started."""
        return _variable(self.environment, "TOKEN") in self.settings

    def token_in_use(self):
        """The token the user's commands send to the environment started."""
        return self.settings[_variable(self.environment, "TOKEN")]

    def on_another_machine(self, environment):
        """The environment's address is plain http on another machine, where a listener of the scenario's own waits."""
        self.listener = Listener()
        self.environment = environment
        self.settings[_variable(environment, "URL")] = self.listener.url
        self.settings[_variable(environment, "TOKEN")] = TOKEN_PREFIX + secrets.token_urlsafe(32)
        self.world.screen.note("%s=%s, a listener of the test's own there" % (_variable(environment, "URL"),
                                                                               self.listener.url))  # fmt: skip

    def _ready_to_call(self, environment):
        """The environment started, and a token for the user when the scenario gave none."""
        self.start(environment)
        if _variable(environment, "TOKEN") not in self.settings:
            self.own_token(USERS_TOKEN, OPERATOR)

    # -- the scenarios' data ---------------------------------------------------------

    def _workspace_python(self, script, arguments, extra=None, stdin_text=""):
        """The workspace's Python running `script`: its finished process."""
        command = [shutil.which("uv") or "uv", "run", "--project", str(stack.REPO_ROOT), "python", str(script),
                   *arguments]  # fmt: skip
        return subprocess.run(  # noqa: S603 - our own uv, our own script
            command, cwd=str(self._scratch()), env=stack.fcon_environment({"PYTHONIOENCODING": "utf-8", **(extra or {})}),
            input=stdin_text, capture_output=True, text=True, encoding="utf-8", timeout=stack.COMMAND_TIMEOUT_S)  # fmt: skip

    def _engine_work(self, what, asked):
        """support/engine_work.py on the environment's database: what it answered."""
        asked = {"database_url": self.world.scenario_database, **asked}
        done = self._workspace_python(ENGINE_WORK, [what], stdin_text=json.dumps(asked))
        if done.returncode != 0:
            raise AssertionError("engine_work.py %s failed:\n%s%s" % (what, done.stdout, done.stderr))
        return json.loads(done.stdout)

    def engine(self, what, asked):
        """support/engine_work.py's `what` on the environment's database, for another page object: its answer."""
        return self._engine_work(what, asked)

    def _record(self, declared):
        result = self.catalog.record(declared)
        assert result.ended_well(), "%s %s was not recorded: %r" % (declared["package"], declared["version"], result)

    def flow_recorded(self, flow):
        """The flow's package, declaring the flow, recorded in the environment's catalog."""
        if flow in self.recorded:
            return
        package = package_of(flow)
        self._record({"package": package, "version": VERSION, "flows": [{"name": flow}], "datasets": [], "routes": []})
        self.recorded.add(flow)

    def last_run_failed(self, environment, flow, protected=False):
        """On the environment, a run of the flow that succeeded, then its last run, failed in its read task."""
        self.start(environment, protected)
        self.flow_recorded(flow)
        self._engine_work("ended-read", {"flow": flow, "version": VERSION, "outcome": "done"})
        failed = self._engine_work("ended-read", {"flow": flow, "version": VERSION, "outcome": READ_ERROR})
        self.failed_run = (failed["run_id"], failed["task_id"])
        self.world.screen.note("%s: a run that succeeded, then run %s, its read task %s failed" % (
            flow, failed["run_id"], failed["task_id"]))  # fmt: skip

    def delivery_failed(self, environment, flow, protected=False):
        """On the environment, a deliver task of the flow that failed."""
        self.start(environment, protected)
        self.flow_recorded(flow)
        self.failed_delivery = self._engine_work("failed-delivery", {"flow": flow, "version": VERSION,
                                                                      "error": DELIVERY_ERROR})["task_id"]  # fmt: skip
        self.world.screen.note("%s: its deliver task %s failed" % (flow, self.failed_delivery))

    def earlier_version_with_value(self, environment, setting, value):
        """An earlier version of the developer's project recorded on the environment, and an
        operator's value of `setting` on the entry whose connector needs it."""
        self.start(environment)
        folder = self.project.folder
        package = folder.name
        module = package.replace("-", "_")
        path = self._scratch() / ("%s-%s.definitions.json" % (package, EARLIER_VERSION))
        script = self._scratch() / "write_definitions.py"
        script.write_text(_CATALOG_SCRIPT, encoding="utf-8")
        done = self._workspace_python(script, [str(path), module, package, EARLIER_VERSION],
                                      {"PYTHONPATH": str(folder / "src")})  # fmt: skip
        assert done.returncode == 0, "the definitions were not written:\n%s%s" % (done.stdout, done.stderr)
        declared = json.loads(path.read_text(encoding="utf-8"))
        self._record(declared)
        needing = [item["name"] for item in declared["datasets"] + declared["routes"]
                   if setting in _required(item)]  # fmt: skip
        assert len(needing) == 1, "expected one connector needing %s: %r" % (setting, needing)
        self._engine_work("operator-value", {"name": needing[0], "setting": setting, "value": value})
        self.world.screen.note("an operator's %s=%s on %s, on %s" % (setting, value, needing[0], environment))

    def task_state(self, task_id):
        with psycopg.connect(self.world.scenario_database, autocommit=True) as connection:
            return connection.execute(_TASK_STATE, {"id": task_id}).fetchone()[0]

    # -- the user's commands ---------------------------------------------------------

    def _run(self, *arguments, as_json=False):
        self.as_json = as_json
        self.answer = self.project.fcon(*arguments, *([JSON_FLAG] if as_json else []), settings=dict(self.settings))
        return self.answer

    def status(self, environment, as_json=False):
        if self.listener is None:
            self._ready_to_call(environment)
        return self._run(STATUS, ENV_FLAG, environment, as_json=as_json)

    def runs(self, environment, flow, as_json=False):
        self._ready_to_call(environment)
        return self._run(RUNS, ENV_FLAG, environment, FLOW_FLAG, flow, as_json=as_json)

    def retry_failed_delivery(self, reason=None):
        arguments = [RETRY, self.failed_delivery, ENV_FLAG, self.environment]
        if reason is not None:
            arguments += [REASON_FLAG, reason]
        return self._run(*arguments)

    def reverse_delivery(self, environment, delivery_id, reason):
        """`fcon deliveries reverse <delivery> --reason <why> --env <environment>`, with an operator's token: the
        environment started on the scenario's database first, when it is not."""
        self._ready_to_call(environment)
        return self._run(DELIVERIES, REVERSE, delivery_id, REASON_FLAG, reason, ENV_FLAG, environment)

    def skip_failed_delivery(self, reason):
        """`fcon deliveries skip <delivery> --reason <why> --env <environment>`, of the failed task's delivery."""
        with psycopg.connect(self.world.scenario_database, autocommit=True) as connection:
            self.skipped = str(connection.execute(_TASKS_DELIVERY, {"id": self.failed_delivery}).fetchone()[0])
        return self._run(DELIVERIES, SKIP, self.skipped, REASON_FLAG, reason, ENV_FLAG, self.environment)

    def latest_runs(self, environment):
        """`fcon runs --env <environment>`: its latest runs, of every flow."""
        self._ready_to_call(environment)
        return self._run(RUNS, ENV_FLAG, environment)

    def check(self, environment):
        self._ready_to_call(environment)
        return self._run(CHECK, ENV_FLAG, environment)

    def close(self):
        if self.listener is not None:
            self.listener.close()
        if self._folder is not None:
            shutil.rmtree(self._folder, ignore_errors=True)

    # -- what came back ----------------------------------------------------------------

    def _ended(self, code, *phrases):
        """Why the latest command did not exit with `code`, saying each phrase, if it did not."""
        answer = self.answer
        missing = [phrase for phrase in phrases if phrase not in answer.output]
        if answer.exit_code != code or missing or "Traceback" in answer.output:
            return "expected exit %d saying %r: %r" % (code, missing, answer)
        return None

    def names_environment(self, environment):
        """Why the answer does not name the environment, if it does not: its JSON's field, or its first line."""
        why = self._ended(FINE)
        if why:
            return why
        if self.as_json:
            named = self.answer.json().get("environment")
        else:
            first = self.answer.out.splitlines()[0] if self.answer.out else ""
            named = first.split(",", 1)[0]
        return None if named == environment else "the answer names %r, not %r: %r" % (named, environment, self.answer)

    def _rows(self, headings):
        """The lines under the table's headings, each with its columns, the columns apart by two spaces or more."""
        lines = self.answer.out.splitlines()
        for index, line in enumerate(lines):
            if tuple(_columns(line)) == headings:
                return lines[index + 1 :]
        raise AssertionError("no table headed %r: %r" % (headings, self.answer))

    def shows_last_run(self, flow, state):
        why = self._ended(FINE)
        if why:
            return why
        rows = [_columns(line) for line in self._rows(STATUS_HEADINGS)]
        shown = [row[1] for row in rows if row and row[0] == flow]
        return None if shown == [state] else "the status shows %s's last run as %r: %r" % (flow, shown, self.answer)

    def failed_run_first(self, kind):
        """Why the runs do not show the failed run first, with its failed task of that kind, if they do not."""
        why = self._ended(FINE)
        if why:
            return why
        run_id, task_id = self.failed_run
        lines = self._rows(RUNS_HEADINGS)
        first = _columns(lines[0]) if lines else []
        if first[-2:] != [FAILED, run_id]:
            return "the first run listed is %r, not the failed run %s: %r" % (first, run_id, self.answer)
        under = lines[1] if len(lines) > 1 else ""
        return None if under.startswith(FAILED_TASK % (kind, task_id)) else "under it: %r: %r" % (under, self.answer)

    def token_not_valid(self):
        return self._ended(REFUSED, NOT_VALID % self.environment)

    def says_ask_for_new_token(self):
        return self._ended(REFUSED, ASK_FOR_A_NEW_TOKEN % self.environment)

    def address_refused(self):
        return self._ended(REFUSED, MUST_BE_HTTPS)

    def nothing_sent(self):
        """Why the listener was sent something, or could not have counted it, if so."""
        if self.listener.connections:
            return "the listener at %s got %d connection(s)" % (self.listener.url, self.listener.connections)
        return None if self.listener.answers() else "the listener at %s does not answer" % self.listener.url

    def skipped_it(self):
        return self._ended(FINE, SKIPPED % self.skipped)

    def skip_audited_problem(self, reason):
        """Why the delivery's skip is not audited under the token in use, saying `reason`, if it is not."""
        with psycopg.connect(self.world.scenario_database, autocommit=True) as connection:
            changes = connection.execute(_DELIVERY_CHANGES, {"id": self.skipped}).fetchall()
            [token] = connection.execute(_TOKENS_USER, {"name": self.token_name}).fetchone() or [None]
        if changes and changes[-1] == (token, reason):
            return None
        return "expected the skip audited as %r, saying %r; the delivery's changes: %r" % (token, reason, changes)

    def queued_again(self):
        why = self._ended(FINE, QUEUED_AGAIN % self.failed_delivery)
        if why:
            return why
        state = self.task_state(self.failed_delivery)
        return None if state == QUEUED else "the deliver task is %s, not %s" % (state, QUEUED)

    def _still_failed(self):
        """Why the failed delivery is no longer failed, if it is not: a refused retry changes nothing."""
        state = self.task_state(self.failed_delivery)
        return None if state == FAILED else "the deliver task is %s after a refused retry, not %s" % (state, FAILED)

    def refused_for_only_publishing(self):
        return self._ended(REFUSED, ONLY_PUBLISH)

    def retry_refused_for_role(self):
        return self._ended(REFUSED, RETRY_NEEDS) or self._still_failed()

    def refused_for_no_reason(self, environment):
        return self._ended(REFUSED, NEEDS_A_REASON % environment) or self._still_failed()

    def check_fails_without_value(self, setting, environment):
        return self._ended(FAILING, NO_VALUE_ON % (setting, environment))


def _columns(line):
    """A table's line, its columns apart by two spaces or more."""
    return [column for column in re.split(r"\s{2,}", line.strip()) if column]


def _required(item):
    """The settings a dataset's source or a route's destination requires, as its schema says."""
    connector = item.get("source") or item.get("destination") or {}
    schema = connector.get("settings_schema") or {}
    return schema.get("required") or []
