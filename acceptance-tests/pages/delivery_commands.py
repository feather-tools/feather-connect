"""The developer's and the operator's terminal for deliveries: a worker that
delivers, the ledger's read-only `fcon data` commands (`deliveries`, `follow`,
`set-aside`, `waiting`), the operator's `fcon deliveries` (retry, skip,
supersede, replay, reverse, send-again, dismiss, xref), a route's settings with
`fcon settings set|clear`, and the approver's `fcon holds`. The deliveries
scenarios, and the holds scenarios of the server commands.

A delivery step is time passing: every deliver task waiting for its next try is
due now, and `fcon worker --package <project folder>` (pages/workers.py) works
what is due on the scenario's database, then stops. A passing error waits
FCON_WORKER_RETRY_WAIT (5 s here) before the worker tries it again within the
step; one a step leaves being tried again goes at the next delivery step, as
one behind a failed or held delivery waits for a person.

Every `fcon data` command runs against the database of the product the
scenario talks to (its own, made when the project was recorded), with only
that address as its setting. The steps read each listing's JSON (`--json`);
each command's exit code and output are kept, so a refusal is read from them.

`fcon holds` and `fcon deliveries` are server commands: they call an
environment, a server of the scenario's own on the same database
(pages/server_commands.py), with an API token. Which hold a step means is
looked up with a token of this page's own, one that may decide holds
(`hold-checker`), so a token refused the listing still acts on the right hold.
A delivery or a set-aside record is moved with an operator's token of this
page's own (`delivery-operator`), so the audit log names that token's user.

The commands, their flags, the JSON keys, the states and every text the steps
rely on live here; the steps only ask questions.
"""

import json
import shutil
import subprocess
import tempfile
import time
from datetime import UTC, datetime, timedelta

import psycopg

from pages.database_commands import TRACEBACK, Result
from pages.delivery_project import PACKAGE, WAREHOUSE
from pages.workers import Workers
from support import stack

DATA = "data"
DELIVERIES, FOLLOW, SET_ASIDE, WAITING = "deliveries", "follow", "set-aside", "waiting"  # `fcon data <command>`
# `fcon deliveries <action>`
RETRY, SKIP, SUPERSEDE, SEND_AGAIN, DISMISS = "retry", "skip", "supersede", "send-again", "dismiss"
REPLAY, REVERSE, XREF = "replay", "reverse", "xref"
SETTINGS, SET, CLEAR = "settings", "set", "clear"
HOLDS, APPROVE, REJECT = "holds", "approve", "reject"
ROUTE_FLAG = "--route"
REASON_FLAG = "--reason"
BY_FLAG = "--by"
SET_FLAG = "--set"
JSON_FLAG = "--json"
ENV_FLAG = "--env"
DATABASE_SETTING = "FCON_DATABASE_URL"
PIPE_ENCODING = {"PYTHONIOENCODING": "utf-8"}
DELIVERED = 0  # a delivery step whose worker worked what was due and stopped

# Delivering: a worker on the project's folder works the deliver tasks, then stops.
RETRY_WAIT_SETTING = "FCON_WORKER_RETRY_WAIT"
RETRY_WAIT_S = 5  # a passing error is tried again after 5 s, not a minute
DELIVERED_WITHIN_S = 180  # the first worker of a run syncs its package's environment
POLL_S = 0.5
SWEEP_WITHIN_S = 45  # the server's sweeper runs every 30 s
# A delivery step is time passing: what waited for its next try, or behind an earlier delivery, may go now.
_TRY_NOW = """
    UPDATE fcon.task SET not_before = statement_timestamp()
    WHERE kind = 'deliver' AND state = 'queued' AND not_before > statement_timestamp()
"""
# Deliver tasks still to work in this step: claimed; queued and due; or queued shortly, its delivery waiting (behind
# an earlier one being sent). One tried again after a passing error waits for the next step, as one behind a failed
# or held delivery waits for a person, and one of a paused route for the pause's end.
_DELIVER_TASKS_TO_WORK = """
    SELECT count(*) FROM fcon.task AS task
    JOIN fcon.delivery AS delivery ON delivery.tenant_id = task.tenant_id AND delivery.id = task.delivery_id
    WHERE task.kind = 'deliver' AND (
        task.state = 'claimed'
        OR (task.state = 'queued' AND task.not_before <= statement_timestamp())
        OR (task.state = 'queued' AND delivery.state = 'waiting'
            AND task.not_before <= statement_timestamp() + make_interval(secs => %(soon_s)s)))
"""

# A route's settings, as `fcon settings` names them.
ON = "on"
SWITCHED_ON, SWITCHED_OFF = "on", "off"
PAUSED_UNTIL = "paused-until"
APPROVAL, EVERY_DELIVERY = "approval", "every-delivery"
BATCH_SIZE = "batch-size"
PARENT_WAIT_LIMIT = "parent-wait-limit"
PAUSE_HOURS = 12  # "paused for the night"

# `fcon data deliveries --json`.
ROUTE_STARTS = "starts"
DELIVERY_LIST = "deliveries"
SET_ASIDE_LIST, WAITING_LIST = "set_aside", "waiting"  # the lists of `fcon data set-aside|waiting --json`
# `fcon holds --json`: a page of holds, and where the next one starts (`--from`), none on the last page.
HOLD_LIST, NEXT_PAGE, FROM_FLAG = "holds", "next", "--from"
LIVE, STARTING = "live", "starting"  # a delivery's kind: of a version, or a route's starting point
WAITING_STATE, APPLIED, FAILED, SKIPPED, SUPERSEDED, REVERSED, LOST = (
    "waiting", "applied", "failed", "skipped", "superseded", "reversed", "lost")  # fmt: skip
LOST_ADVICE = "reach this route again only when they change at the source"  # what a lost delivery's reason says (#267)
# A version's stored records removed, as a restore that left them out does: nothing the product can be made to do.
_REMOVE_BLOCKS = """
    DELETE FROM fcon.record_block WHERE version_id = (SELECT version_id FROM fcon.delivery WHERE id = %(delivery_id)s)
"""
ADDED, RESTARTED = "added", "restarted"  # why a route started from the current state
# A delivery's lookup pins (route-transforms decision 4): the state of each dataset its transforms
# looked up, fixed at its first attempt; a list of {"dataset": <full name>, "version": n, "commit": n}.
LOOKUPS = "lookups"
LOOKUP_DATASET, LOOKUP_VERSION = "dataset", "version"
COUNTS = ("applied", "already_current", "refused", "set_aside", "waiting_approval", "waiting_parent", "replaced")

# Set-aside and waiting records.
OPEN, RESOLVED, DISMISSED, REPLACED = "open", "resolved", "dismissed", "replaced"
PARENT_MISSING = "parent missing"
WAITS_FOR_PARENT = "parent"
STILL_WAITING = "waiting"
APPROVED, REJECTED = "approved", "rejected"

# What a refusal says.
ONLY_CHANGES = "version %d holds only changes"
NEWER_VERSION = "version %d"  # a refused replay names the newer version, and its state on the route
NEEDS_THE_RIGHT = "deciding holds needs the right to decide holds"

# The token this page decides which hold a step means with, and the environment for the deliveries scenarios.
ENGINE_WORK = stack.ACCEPTANCE / "support" / "engine_work.py"  # makes holds no command makes
CHECKER = "hold-checker"
OPERATOR = "operator"
APPROVALS_ENVIRONMENT = "staging"
APPROVER = "approver"  # the approver of the deliveries scenarios
REPLAY_REASON = "the CRM was restored from a backup"  # a replay the words give no reason for
MOVER = "delivery-operator"  # the operator's token that retries, skips, supersedes and sends again
SUPERSEDE_REASON = "a complete read holds the slice"  # a supersede the words give no reason for


class DeliveryCommands:
    """The scenario's deliveries, seen and acted on from the command line, and its holds."""

    def __init__(self, world, project, data, server):
        self.world = world
        self.project = project  # pages/delivery_project.py
        self.data = data  # pages/data_commands.py: the slice the scenario means
        self.server = server  # pages/server_commands.py: the environment `fcon holds` calls
        self.result = None
        self.results = []
        self.scenario_token = None  # the token the scenario's holds commands send
        self._workers = None  # pages/workers.py: the worker that delivers, made when first needed
        self.parent_wait_s = None  # the order lines' route's wait limit, in seconds

    # -- running a command ------------------------------------------------------

    def _fcon(self, arguments):
        settings = {DATABASE_SETTING: self.world.product_database_url(), **PIPE_ENCODING}
        code, out, err, timed_out = stack.finish_fcon(stack.start_fcon(arguments, settings))
        result = Result(" ".join(arguments), code, out, err, timed_out)
        self.world.screen.command("fcon " + result.command, out + err, code)
        self.results.append(result)
        self.result = result
        return result

    def _data(self, *arguments):
        return self._fcon([DATA, *arguments])

    @staticmethod
    def _json(result):
        if not result.ended_well():
            raise AssertionError("`fcon %s` did not end well; %r" % (result.command, result))
        try:
            return json.loads(result.output)
        except ValueError:
            raise AssertionError("`fcon %s` did not print JSON; %r" % (result.command, result)) from None

    def _route(self, local):
        return self.project.full_name(local)

    # -- a route's settings ---------------------------------------------------------

    def change_setting(self, route, setting, value):
        """`fcon settings set` of the route's setting; what the command answered, a refusal included."""
        return self._fcon([SETTINGS, SET, self._route(route), setting, value])

    def _set(self, route, setting, value):
        result = self.change_setting(route, setting, value)
        if not result.ended_well():
            raise AssertionError("the %s of %s was not set; %r" % (setting, route, result))

    def clear_setting(self, route, setting):
        """`fcon settings clear` of the route's setting; what the command answered."""
        return self._fcon([SETTINGS, CLEAR, self._route(route), setting])

    def _clear(self, route, setting):
        result = self.clear_setting(route, setting)
        if not result.ended_well():
            raise AssertionError("the %s of %s was not cleared; %r" % (setting, route, result))

    def switch_off(self, route):
        self._set(route, ON, SWITCHED_OFF)

    def switch_on(self, route):
        self._set(route, ON, SWITCHED_ON)

    def pause(self, route):
        until = datetime.now(UTC) + timedelta(hours=PAUSE_HOURS)
        self._set(route, PAUSED_UNTIL, until.replace(microsecond=0).isoformat())

    def end_pause(self, route):
        self._clear(route, PAUSED_UNTIL)

    def needs_approval(self, route):
        self._set(route, APPROVAL, EVERY_DELIVERY)

    def in_blocks_of(self, route, size):
        self._set(route, BATCH_SIZE, str(size))

    def wait_limit(self, route, seconds):
        self.parent_wait_s = seconds
        self._set(route, PARENT_WAIT_LIMIT, "%ds" % seconds)

    # -- delivering ---------------------------------------------------------------------

    def _worker(self):
        """The page's workers, set to run the project's version recorded last, from its folder: (workers, version)."""
        if self._workers is None:
            self._workers = Workers(self.world, self.project.catalog, self.project.folder.parent)
            self._workers.settings[RETRY_WAIT_SETTING] = str(RETRY_WAIT_S)
        version = self.project.version_text()
        self._workers.folders[(PACKAGE, version)] = self.project.folder
        return self._workers, version

    def _query(self, query):
        """The first column of the first row of a query on the product's database (none for an update)."""
        with psycopg.connect(self.world.product_database_url(), autocommit=True) as connection:
            cursor = connection.execute(query, {"soon_s": 3 * RETRY_WAIT_S})
            return cursor.fetchone()[0] if cursor.description else None

    def deliver(self, route=WAREHOUSE):
        """Time passes and a worker on the project's folder delivers, then stops: what waited for its next try or behind
        an earlier delivery goes, on the route and the project's other routes. One a passing error stops is tried again
        at the next delivery step. What happened, as a command's result: what the worker said when it ended by itself
        or did not finish within DELIVERED_WITHIN_S."""
        workers, version = self._worker()
        self._query(_TRY_NOW)
        started = time.monotonic()
        workers.start_versions((PACKAGE, version))
        deadline = started + DELIVERED_WITHIN_S
        while self._query(_DELIVER_TASKS_TO_WORK) and workers.is_running() and time.monotonic() < deadline:
            time.sleep(POLL_S)
        worked = time.monotonic()
        ended_by_itself = not workers.is_running()
        timed_out = not ended_by_itself and worked >= deadline
        if not ended_by_itself:
            workers.stop()
        took = "worked %.1f s, stopped in %.1f s" % (worked - started, time.monotonic() - worked)
        command = "worker --package " + str(self.project.folder)
        if ended_by_itself or timed_out:
            result = Result(command, workers.exit_code, "", workers.output(), timed_out)
            self.world.screen.note("the worker did not deliver to %s:\n%s" % (route, result.errors))
        else:
            result = Result(command, DELIVERED, "", "", False)
            self.world.screen.note("a worker delivered what was due, to %s among the routes (%s)" % (route, took))
        self.result = result
        return result

    def deliver_to_warehouse(self):
        """Every route to the warehouse delivered: the worker delivers the orders and their lines alike."""
        return self.deliver(WAREHOUSE)

    def delivered_as_setup(self, route=WAREHOUSE):
        """As setup: delivered, a failed delivery allowed (the warehouse may be down), nothing else."""
        result = self.deliver_to_warehouse() if route == WAREHOUSE else self.deliver(route)
        self.ended_well(result)
        return result

    def killed_part_way(self):
        """As setup: the worker delivering is killed once the warehouse has ended its process part-way, before the
        worker tries the delivery again. The server on the scenario's database runs first: should the kill come
        before the worker recorded the crash, its sweeper takes the task back once its lease ends."""
        self.environment()
        workers, version = self._worker()
        workers.start_versions((PACKAGE, version))
        deadline = time.monotonic() + DELIVERED_WITHIN_S
        while not self.project.killed_itself() and workers.is_running() and time.monotonic() < deadline:
            time.sleep(POLL_S / 5)
        if not workers.is_running() or not self.project.killed_itself():
            raise AssertionError("the warehouse did not end its process part-way:\n%s" % workers.output())
        workers.kill()
        self.world.screen.note("the worker delivering was killed part-way, before it tried again")

    # -- the ledger ----------------------------------------------------------------------

    def ledger(self, route=WAREHOUSE):
        """`fcon data deliveries <route> --json`: the route's starts and deliveries."""
        return self._json(self._data(DELIVERIES, self._route(route), JSON_FLAG))

    def deliveries(self, route=WAREHOUSE):
        return self.ledger(route)[DELIVERY_LIST]

    def _slice(self, name):
        return name or self.data.current_slice()

    def delivery(self, version, slice_name=None, route=WAREHOUSE):
        """(the delivery of that version of the slice on the route, the whole ledger shown)."""
        name = self._slice(slice_name)
        listed = self.deliveries(route)
        found = [each for each in listed
                 if each.get("version") == version and each.get("slice") == name and each.get("kind") == LIVE]  # fmt: skip
        if len(found) != 1:
            raise AssertionError("expected one delivery of version %d of %r on %s, found %d; %s"
                                 % (version, name, route, len(found), json.dumps(listed, indent=1)))  # fmt: skip
        return found[0], json.dumps(listed, indent=1)

    def delivery_id(self, version, slice_name=None, route=WAREHOUSE):
        return self.delivery(version, slice_name, route)[0]["id"]

    def remove_stored_records(self, version, route=WAREHOUSE):
        """As setup: the stored records of that version of the slice removed from the product's database, as a
        restore that left them out would leave it (#267)."""
        delivery_id = self.delivery_id(version, route=route)
        with psycopg.connect(self.world.product_database_url(), autocommit=True) as connection:
            removed = connection.execute(_REMOVE_BLOCKS, {"delivery_id": delivery_id}).rowcount
        assert removed > 0, "version %d had no stored records to remove" % version
        self.world.screen.note("the stored records of version %d removed, as after a database restore" % version)

    # -- the operator's moves ------------------------------------------------------------

    def retry(self, version, route=WAREHOUSE):
        """`fcon deliveries retry <delivery>`: the failed delivery of that version tried again."""
        return self._move(RETRY, self.delivery_id(version, route=route))

    def until_failed(self, version, within_s, route=WAREHOUSE):
        """Waits, within_s, until a worker has failed the delivery of that version."""
        deadline = time.monotonic() + within_s
        while self.delivery(version, route=route)[0].get("state") != FAILED:
            if time.monotonic() > deadline:
                raise AssertionError("the delivery of version %d did not fail within %d s; %s"
                                     % (version, within_s, self.delivery(version, route=route)[1]))  # fmt: skip
            time.sleep(1)

    def retry_once_failed(self, version, within_s, route=WAREHOUSE):
        """Waits, within_s, until a worker has failed the delivery of that version, then sends it again."""
        self.until_failed(version, within_s, route)
        self.ended_well(self.retry(version, route))

    def skip(self, version, reason):
        """`fcon deliveries skip <delivery> --reason <reason>`."""
        return self._move(SKIP, self.delivery_id(version), REASON_FLAG, reason)

    def supersede(self, version, by):
        """`fcon deliveries supersede <delivery> --by <later delivery>`, with this page's reason."""
        return self._move(SUPERSEDE, self.delivery_id(version), BY_FLAG, self.delivery_id(by), REASON_FLAG,
                          SUPERSEDE_REASON)  # fmt: skip

    def replay(self, version, reason, route=WAREHOUSE):
        """`fcon deliveries replay <delivery> --reason <reason>`: that version sent again, as a new delivery."""
        return self._move(REPLAY, self.delivery_id(version, route=route), REASON_FLAG, reason)

    def replays(self, version, route):
        """The replays of that version on the route, as the ledger lists them."""
        return [each for each in self.deliveries(route) if each.get("replay_of") and each.get("version") == version]

    def looked_up(self, version, route, dataset):
        """(the versions of `dataset` the delivery of that version says it looked up, the ledger shown)."""
        delivery, shown = self.delivery(version, route=route)
        pins = delivery.get(LOOKUPS) or []
        return [pin.get(LOOKUP_VERSION) for pin in pins if pin.get(LOOKUP_DATASET) == dataset], shown

    def reverse(self, version, reason):
        """`fcon deliveries reverse <delivery> --reason <reason>`: the applied delivery undone by the next delivery."""
        return self._move(REVERSE, self.delivery_id(version), REASON_FLAG, reason)

    @staticmethod
    def ended_well(result):
        """Fails with what the command said, when it did not end well."""
        if not result.ended_well():
            raise AssertionError("`fcon %s` did not end well; %r" % (result.command, result))

    # -- following a record and its id at the destination ----------------------------------

    def follow(self, key, route=WAREHOUSE):
        """`fcon data follow <key> --route <route> --json`: received, sent and answered."""
        return self._json(self._data(FOLLOW, str(key), ROUTE_FLAG, self._route(route), JSON_FLAG))

    def xref(self, key, route=WAREHOUSE):
        """The destination's id of the record, as `fcon deliveries xref <route> <key> --json` shows it."""
        result = self._move(XREF, self._route(route), str(key), JSON_FLAG)
        if not result.ended_well():
            raise AssertionError("`fcon %s` did not end well; %r" % (result.command, result))
        return json.loads(result.output).get("dest_id")

    def correct_xref(self, key, dest_id, reason, route=WAREHOUSE):
        """`fcon deliveries xref <route> <key> --set <id> --reason <reason>`."""
        return self._move(XREF, self._route(route), str(key), SET_FLAG, dest_id, REASON_FLAG, reason)

    # -- set-aside and waiting records ------------------------------------------------------

    def set_aside(self, route=WAREHOUSE):
        return self._json(self._data(SET_ASIDE, self._route(route), JSON_FLAG))[SET_ASIDE_LIST]

    def set_aside_of(self, key, route=WAREHOUSE):
        """(the set-aside record of that key on the route, all of them shown)."""
        listed = self.set_aside(route)
        found = [each for each in listed if str(each.get("key")) == str(key)]
        if len(found) != 1:
            raise AssertionError("expected one set-aside record of %s on %s; %r" % (key, route, listed))
        return found[0], repr(listed)

    def resend(self, key, route=WAREHOUSE):
        """`fcon deliveries send-again <route> <set-aside record>`: the key's set-aside record sent again."""
        return self._move(SEND_AGAIN, self._route(route), self.set_aside_of(key, route)[0]["id"])

    def set_aside_within_a_sweep(self, key, route=WAREHOUSE):
        """(the set-aside record of that key on the route, all shown), once the sweeper of the server on the scenario's
        database (started now if the scenario has none) has set it aside: it sets aside children past their wait limit
        when it starts, then every 30 s."""
        self.environment()
        deadline = time.monotonic() + SWEEP_WITHIN_S
        while not any(str(each.get("key")) == str(key) for each in self.set_aside(route)):
            if time.monotonic() > deadline:
                break
            time.sleep(2)
        return self.set_aside_of(key, route)

    def dismiss(self, key, reason, route=WAREHOUSE):
        """`fcon deliveries dismiss <route> <set-aside record> --reason <reason>`."""
        return self._move(DISMISS, self._route(route), self.set_aside_of(key, route)[0]["id"], REASON_FLAG, reason)

    def waiting(self, route):
        return self._json(self._data(WAITING, self._route(route), JSON_FLAG))[WAITING_LIST]

    def wait_past_limit(self):
        """The route's wait limit passes (and half a second more)."""
        time.sleep(self.parent_wait_s + 0.5)
        self.world.screen.note("%d second(s) and a half passed" % self.parent_wait_s)

    # -- holds -------------------------------------------------------------------------------

    def environment(self):
        """The environment `fcon holds` calls: the scenario's, or one started now on the scenario's database."""
        if self.server.environment is None:
            self.server.start(APPROVALS_ENVIRONMENT)
        return self.server.environment

    def _checker(self):
        """This page's own token that may decide holds, made once."""
        if CHECKER not in self.server.tokens:
            self.server.add_token(CHECKER, OPERATOR, CHECKER, approver=True, user_is_approver=True)
        return self.server.tokens[CHECKER]

    def make_token(self, token, user, role, approver_user, right, personal_data=False):  # noqa: PLR0913 - a token's parts
        """An administrator makes the token `token` for `user` (an approver, or not), with the right to decide holds or
        not, and to see personal data or not."""
        self.environment()
        self.server.add_token(token, role, user, approver=right, user_is_approver=approver_user,
                              personal_data=personal_data)  # fmt: skip
        self.scenario_token = token

    def holds_command(self, arguments, token):
        """`fcon holds ...` (or another server command) against the environment, sending the token named."""
        environment = self.environment()
        settings = dict(self.server.settings)
        variable = "FCON_ENV_%s_TOKEN" % environment.upper().replace("-", "_")
        settings[variable] = self.server.tokens[token]
        self.world.screen.note("%s set to the token %s" % (variable, token))
        answer = self.server.project.fcon(*arguments, settings=settings)
        self.server.answer = answer
        return answer

    def _mover(self):
        """This page's own operator's token, which moves deliveries and set-aside records, made once."""
        if MOVER not in self.server.tokens:
            self.environment()
            self.server.add_token(MOVER, OPERATOR, MOVER)
        return MOVER

    def _move(self, *arguments):
        """`fcon deliveries <arguments> --env <environment>` with this page's operator's token; kept as the latest
        result, so a refusal is read from it."""
        answer = self.holds_command([DELIVERIES, *arguments, ENV_FLAG, self.environment()], self._mover())
        result = Result(answer.command, answer.exit_code, answer.out, answer.err, answer.timed_out)
        self.results.append(result)
        self.result = result
        return result

    def holds_wait(self, count):
        """`count` holds waiting on the environment, each of a delivery of its own, made one after another by
        support/engine_work.py (`waiting-holds`) on the scenario's database: their ids, oldest first."""
        self.environment()
        asked = {"database_url": self.world.product_database_url(), "count": count}
        command = [shutil.which("uv") or "uv", "run", "--project", str(stack.REPO_ROOT), "python", str(ENGINE_WORK),
                   "waiting-holds"]  # fmt: skip
        done = subprocess.run(  # noqa: S603 - our own uv, our own script
            command, cwd=tempfile.gettempdir(), env=stack.fcon_environment(PIPE_ENCODING), input=json.dumps(asked),
            capture_output=True, text=True, encoding="utf-8", timeout=stack.COMMAND_TIMEOUT_S,
        )  # fmt: skip
        if done.returncode != 0:
            raise AssertionError("engine_work.py waiting-holds failed:\n%s%s" % (done.stdout, done.stderr))
        made = json.loads(done.stdout)[HOLD_LIST]
        self.world.screen.note("%d holds waiting on %s" % (len(made), self.environment()))
        return made

    def holds_page(self, token=None, start=None):
        """`fcon holds --env <environment> --json [--from <start>]`, with the token named (this page's own, when
        none): the page's holds, and where the next page starts (None on the last)."""
        if token is None:
            self._checker()
            token = CHECKER
        arguments = [HOLDS, ENV_FLAG, self.environment(), JSON_FLAG] + ([FROM_FLAG, start] if start else [])
        answer = self.holds_command(arguments, token)
        if answer.exit_code != 0:
            raise AssertionError("the holds could not be listed; %r" % answer)
        page = answer.json()
        return page[HOLD_LIST], page[NEXT_PAGE]

    def holds(self, token=None):
        """The first page of `fcon holds --env <environment> --json`, with the token named (this page's own, when
        none): a scenario's holds fit on one page."""
        return self.holds_page(token)[0]

    def hold(self, version, token=None):
        """(the hold on that version of the scenario's slice on the warehouse, all holds shown)."""
        name = self.data.current_slice()
        listed = self.holds(token)
        found = [each for each in listed if each.get("version") == version and each.get("slice") == name]
        if len(found) != 1:
            raise AssertionError("expected one hold on version %d of %r; %r" % (version, name, listed))
        return found[0], repr(listed)

    def decide(self, decision, version, reason, token=None, listed_with_token=False):
        """`fcon holds approve|reject <hold id> --env <environment> --reason <reason>`, with the token named
        (the scenario's, when none); the hold found with that token's own listing, when asked."""
        token = token or self.scenario_token or self._approver()
        hold_id = self.hold(version, token if listed_with_token else None)[0]["id"]
        return self.holds_command([HOLDS, decision, hold_id, ENV_FLAG, self.environment(), REASON_FLAG, reason],
                                  token)  # fmt: skip

    def _approver(self):
        """The deliveries scenarios' approver: a token that may decide holds, of a user who may."""
        if APPROVER not in self.server.tokens:
            self.environment()
            self.server.add_token(APPROVER, OPERATOR, APPROVER, approver=True, user_is_approver=True)
        return APPROVER

    # -- what came back -----------------------------------------------------------------------

    def refused(self, *phrases):
        """Why the latest command did not fail, saying each phrase, with no stack trace, if it did not."""
        result = self.result
        text = result.output + result.errors
        missing = [phrase for phrase in phrases if phrase not in text]
        if result.timed_out or result.exit_code == 0 or missing or TRACEBACK in text:
            return "expected a refusal saying %r; %r" % (missing, result)
        return None

    def holds_refused(self, *phrases):
        """Why the latest `fcon holds` did not fail, saying each phrase, if it did not."""
        answer = self.server.answer
        missing = [phrase for phrase in phrases if phrase not in answer.output]
        if answer.exit_code == 0 or missing or "Traceback" in answer.output:
            return "expected a refusal saying %r: %r" % (missing, answer)
        return None


def restarted_today(start):
    """Whether a route's start says it restarted, at a time of today (UTC)."""
    try:
        at = datetime.fromisoformat(start.get("at", ""))
    except (TypeError, ValueError):
        return False
    return start.get("reason") == RESTARTED and at.astimezone(UTC).date() == datetime.now(UTC).date()
