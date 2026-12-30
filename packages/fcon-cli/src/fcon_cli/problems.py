"""The error helper: every message a person reads, for every command.

Each says what is wrong and what to do, names a database by host, port and name, never its password, and gives the
development hints (docker compose) only when the database is on this machine.
"""

from dataclasses import dataclass
from enum import StrEnum

from fcon_sdk.core.gate_policy import RULE, WHAT_A_RULE_NAME_IS
from fcon_server import database
from fcon_server.catalog.known_settings import Kind, settings_of
from fcon_server.catalog.operator_settings import DeclaresNoComparisonError
from fcon_server.database import ICU_COLLATION, DatabaseAddress, DatabaseCheck
from fcon_server.store.migrate import MigrationStatus
from fcon_server.users import rules
from fcon_server.users.rules import PasswordProblem

THIS_MACHINE = {"127.0.0.1", "localhost", "::1"}
SET_THE_ADDRESS = "Set it to your Postgres 18 address: postgresql://user:password@host:5432/feather"
DEFAULT_PORT = 8080
RUN_UPGRADE = "Run: fcon db upgrade"
ENOUGH_MONTHS_AHEAD = 3  # fewer audit months after this one: a warning (design decision 4)
ENOUGH_DAYS_AHEAD = 30  # fewer record-block days after today: a warning (stored-versions, decision 4)
_NO_STATUS = MigrationStatus(applied=(), waiting=(), newer=(), changed=())


class Level(StrEnum):
    """How serious a problem is; a problem's text starts with it."""

    ERROR = "error"
    WARNING = "warning"
    INFO = "info"  # worth knowing, nothing to do


@dataclass(frozen=True)
class Problem:
    """A message for a person: what is wrong, at a level, and what to do about it."""

    level: Level
    what: str  # what is wrong, one sentence
    todo: tuple[str, ...] = ()  # what to do, a line each

    def text(self) -> str:
        """The message as printed: "level: what", then each thing to do on an indented line of its own."""
        return "\n".join([f"{self.level}: {self.what}", *(f"  {line}" for line in self.todo)])


class ProblemError(Exception):
    """A problem only a person can fix: the command stops and says it."""

    def __init__(self, problem: Problem) -> None:
        super().__init__(problem.text())
        self.problem = problem


def _pick_port(port: int) -> str:
    """How to choose `port`: the setting, or the option for one run."""
    return f"FCON_PORT={port} (or --port {port})"


# -- settings ------------------------------------------------------------


def database_url_missing() -> Problem:
    """The problem when FCON_DATABASE_URL is not set."""
    return Problem(
        Level.ERROR,
        "FCON_DATABASE_URL is not set.",
        (SET_THE_ADDRESS, "For development: copy .env.example to .env, then run: docker compose up -d"),
    )


def database_url_not_postgres(name: str = "FCON_DATABASE_URL") -> Problem:
    """The problem when the setting `name` is not a Postgres address.

    Never repeats the address: it may hold a password.
    """
    return Problem(Level.ERROR, f"{name} is not a Postgres address.", (SET_THE_ADDRESS,))


def port_not_a_number(name: str, text: str) -> Problem:
    """The problem when the setting or option `name` holds `text`, which is not a port from 1 to 65535."""
    return Problem(
        Level.ERROR,
        f"{name} is not a port number: {text}.",
        (f"Use a number from 1 to 65535, for example: {_pick_port(DEFAULT_PORT)}",),
    )


def log_format_unknown(text: str) -> Problem:
    """The problem when FCON_LOG_FORMAT is neither text nor json."""
    return Problem(
        Level.ERROR,
        f"FCON_LOG_FORMAT is not text or json: {text}.",
        ("Set it to text or json, or leave it unset: text on a terminal, json elsewhere.",),
    )


def sign_in_allow_http_unknown(text: str) -> Problem:
    """The problem when FCON_SIGN_IN_ALLOW_HTTP is neither true nor false."""
    return Problem(
        Level.ERROR,
        f"FCON_SIGN_IN_ALLOW_HTTP is not true or false: {text}.",
        ("Use true only for development with simulated systems, or leave it unset for false.",),
    )


def worker_tasks_not_a_number(text: str) -> Problem:
    """The problem when FCON_WORKER_TASKS is not a whole number from 1 up."""
    return Problem(
        Level.ERROR,
        f"FCON_WORKER_TASKS is not a number of tasks: {text}.",
        ("Use a whole number from 1 up, or leave it unset for 4.",),
    )


def host_users_not_a_number(text: str) -> Problem:
    """The problem when FCON_HOST_USERS, which the image sets, is not a whole number from 1 up."""
    return Problem(
        Level.ERROR,
        f"FCON_HOST_USERS is not a number of host users: {text}.",
        ("Leave it as the product's image sets it: the number of host users the image makes.",),
    )


def hosts_unisolated_unknown(text: str) -> Problem:
    """The problem when FCON_HOSTS_UNISOLATED is neither on nor off."""
    return Problem(
        Level.ERROR,
        f"FCON_HOSTS_UNISOLATED is neither on nor off: {text}.",
        ("Use on to run package hosts as the worker's own user, on purpose, or leave it unset.",),
    )


def host_limit_not_a_number(name: str, text: str, default: int) -> Problem:
    """The problem when a host's limit (FCON_HOST_MEMORY_MB, FCON_HOST_PROCESSES, FCON_HOST_OPEN_FILES) is not a whole number from 1 up."""
    return Problem(
        Level.ERROR,
        f"{name} is not a number: {text}.",
        (f"Use a whole number from 1 up, or leave it unset for {default}.",),
    )


def not_isolated(step: str, found: str, fix: str) -> Problem:
    """The problem when a worker can't keep its package hosts apart on this machine: the step that failed, and what to do."""
    return Problem(
        Level.ERROR,
        f'Package hosts can\'t run isolated on this machine: the step "{step}" failed: {found}.',
        (
            fix,
            (
                "Or run the worker with FCON_HOSTS_UNISOLATED=on, on purpose: package code can then read the "
                "worker's database password, and every dashboard page says so."
            ),
        ),
    )


def read_time_limit_not_a_number(text: str) -> Problem:
    """The problem when FCON_WORKER_READ_TIME_LIMIT is not a whole number of seconds from 1 up."""
    return Problem(
        Level.ERROR,
        f"FCON_WORKER_READ_TIME_LIMIT is not a number of seconds: {text}.",
        ("Use a whole number from 1 up, or leave it unset for 3600 (an hour).",),
    )


def retry_wait_not_a_number(text: str) -> Problem:
    """The problem when FCON_WORKER_RETRY_WAIT is not a whole number of seconds from 1 up."""
    return Problem(
        Level.ERROR,
        f"FCON_WORKER_RETRY_WAIT is not a number of seconds: {text}.",
        ("Use a whole number from 1 up, or leave it unset for 60 (a minute).",),
    )


def pool_size_not_a_number(text: str) -> Problem:
    """The problem when FCON_DATABASE_POOL_SIZE is not a whole number from 1 up."""
    return Problem(
        Level.ERROR,
        f"FCON_DATABASE_POOL_SIZE is not a number of connections: {text}.",
        ("Use a whole number from 1 up, or leave it unset for 5.",),
    )


def prepare_unknown(text: str) -> Problem:
    """The problem when FCON_DATABASE_PREPARE is neither on nor off."""
    return Problem(
        Level.ERROR,
        f"FCON_DATABASE_PREPARE is not on or off: {text}.",
        ("Set it to off when a connection pooler sits in front of Postgres; leave it unset otherwise.",),
    )


def protected_unknown(text: str) -> Problem:
    """The problem when FCON_PROTECTED is neither on nor off."""
    return Problem(
        Level.ERROR,
        f"FCON_PROTECTED is not on or off: {text}.",
        ("Set it to on where every change of a setting needs a reason; leave it unset otherwise.",),
    )


MAKE_A_KEY = 'python -c "import secrets; print(secrets.token_urlsafe(32))"'


def secret_key_missing() -> Problem:
    """The problem when FCON_SECRET_KEY is not set, with a command that makes one."""
    return Problem(
        Level.ERROR,
        "FCON_SECRET_KEY is not set.",
        ("Every install needs one of at least 32 random characters. Make one with:", MAKE_A_KEY),
    )


def secret_key_too_short(name: str) -> Problem:
    """The problem when the key in the setting `name` is shorter than 32 characters.

    Never repeats the key: it is a secret.
    """
    return Problem(Level.ERROR, f"{name} is shorter than 32 characters.", ("Make a longer one with:", MAKE_A_KEY))


MAKE_A_FERNET_KEY = 'python -c "import base64, os; print(base64.urlsafe_b64encode(os.urandom(32)).decode())"'


def encryption_key_not_fernet(name: str) -> Problem:
    """The problem when the key in the setting `name` is not a Fernet key, with a command that makes one.

    Never repeats the key: it is a secret.
    """
    return Problem(
        Level.ERROR,
        f"{name} is not a Fernet key.",
        ("It must be 32 random bytes in URL-safe base64, 44 characters. Make one with:", MAKE_A_FERNET_KEY),
    )


def first_admin_not_allowed(name: str) -> Problem:
    """The problem when FCON_FIRST_ADMIN is not an allowed user name."""
    return Problem(
        Level.ERROR,
        f"FCON_FIRST_ADMIN is not an allowed user name: {name!r}.",
        ("Use 1 to 64 lowercase letters, digits and . _ - @ +; an email address works.",),
    )


def first_admin_made(name: str, password: str) -> Problem:
    """The warning that gives the first administrator's one-time password.

    The one place a one-time password is written: the log, once (design point 1).
    """
    return Problem(
        Level.WARNING,
        f'no administrator yet; made "{name}" with a one-time password: {password}',
        ("Sign in at /sign-in and choose your own password. Remove FCON_FIRST_ADMIN afterwards.",),
    )


def usage(message: str, usage_text: str) -> Problem:
    """A mistake on the command line, as argparse words it."""
    return Problem(Level.ERROR, f"{message}.", (usage_text.strip(), "For every option: fcon --help"))


# -- listening -----------------------------------------------------------


def port_taken(host: str, port: int) -> Problem:
    """The problem when the port is already in use, suggesting the next one."""
    return Problem(
        Level.ERROR,
        f"port {port} on {host} is already in use.",
        (f"Stop the program using it, or pick another port: {_pick_port(port + 1)}",),
    )


def port_not_allowed(host: str, port: int) -> Problem:
    """The problem when this machine does not allow listening on the port, suggesting another."""
    other = DEFAULT_PORT if port < 1024 else port + 1
    return Problem(
        Level.ERROR,
        f"this machine does not allow listening on port {port} on {host}.",
        (
            "Ports below 1024 need extra rights, and Windows reserves some ranges for itself.",
            f"Pick another port: {_pick_port(other)}",
        ),
    )


def host_not_here(host: str) -> Problem:
    """The problem when the server cannot listen on `host`: it is not an address of this machine."""
    return Problem(
        Level.ERROR,
        f"cannot listen on {host}: it is not an address of this machine.",
        ("Use 127.0.0.1 for this machine only, or 0.0.0.0 for every network: FCON_HOST=127.0.0.1 (or --host)",),
    )


def listening_beyond_machine(host: str, port: int) -> Problem:
    """The warning that the server listens where other machines can reach it."""
    return Problem(
        Level.WARNING,
        f"listening on {host}:{port} can be reached from other machines.",
        ("Put it behind the host's HTTPS proxy, or keep it on this machine: FCON_HOST=127.0.0.1",),
    )


def trusted_proxies_not_addresses(item: str) -> Problem:
    """The problem when an item of FCON_TRUSTED_PROXIES is not an address or a range."""
    return Problem(
        Level.ERROR,
        f"FCON_TRUSTED_PROXIES is not a list of addresses or ranges: {item!r}.",
        (
            "Name the proxy's addresses or ranges, comma-separated, such as 172.16.0.0/12,10.0.0.5;",
            "or * where only the proxy can reach the server (docs/deploy.md).",
        ),
    )


def untrusted_forwarding() -> Problem:
    """The warning that requests carry X-Forwarded-For but no proxy is trusted.

    Logged once per process (design point 8).
    """
    return Problem(Level.WARNING, "requests carry X-Forwarded-For, but no proxy is trusted; set FCON_TRUSTED_PROXIES.")


def bug() -> Problem:
    """The error for an unexpected failure, a bug in Feather Connect; the traceback follows it."""
    return Problem(Level.ERROR, "this is a bug in Feather Connect; please report it with the lines below.")


# -- the database --------------------------------------------------------


def _where(address: DatabaseAddress) -> str:
    """The database's host and port, as host:port."""
    return f"{address.host}:{address.port}"


def _unusable(check: DatabaseCheck, setting: str) -> tuple[str, tuple[str, ...]]:
    """What is wrong with a database that is not usable, and what to do.

    `setting` names the setting that holds its address.
    """
    address = check.address
    local = address.host in THIS_MACHINE
    match check.problem:
        case database.Problem.DATABASE_MISSING:
            todo = (
                f"Create it: docker compose exec db createdb -U {address.user} {address.dbname}"
                if local
                else f"Create it on that server, or correct its name in {setting}."
            )
            return f"the database {address.dbname} does not exist on {_where(address)}.", (todo,)
        case database.Problem.LOGIN_REFUSED:
            what = f"the database at {_where(address)} refused the login of user {address.user}."
            return what, (f"Check the user and password in {setting}.",)
        case database.Problem.TOO_OLD:
            return f"Postgres {check.version} found at {_where(address)}; Feather Connect needs 18 or later.", ()
        case _:
            reason = f" ({check.reason})" if check.reason else ""
            todo = (
                "Start it: docker compose up -d"
                if local
                else f"Check the host and port in {setting}, and that the database server is running."
            )
            return f"cannot reach the database at {_where(address)}{reason}.", (todo,)


def _upgrades(count: int) -> str:
    """The number of upgrades in words: "1 upgrade", "3 upgrades"."""
    return f"{count} upgrade{'' if count == 1 else 's'}"


def _not_ready(check: DatabaseCheck) -> tuple[str, tuple[str, ...]]:
    """What is wrong with a database the server reaches but cannot use yet, and what to do.

    `_unusable` words the ones it cannot reach.
    """
    status = check.migrations or _NO_STATUS
    match check.problem:
        case database.Problem.NOT_UTF8:
            what = (
                f"the database {check.address.dbname} uses the encoding {check.encoding};"
                f" Feather Connect needs {database.ENCODING}."
            )
            todo = (
                "Make a new database in UTF-8 (createdb -E UTF8 -T template0 <name>),"
                " point FCON_DATABASE_URL at it, then run: fcon db upgrade"
            )
            return what, (todo,)
        case database.Problem.BEHIND:
            return f"the database is {_upgrades(len(status.waiting))} behind this version.", (RUN_UPGRADE,)
        case database.Problem.AUDIT_MONTH_MISSING:
            return "the audit log has no partition for this month, so no change can be saved.", (RUN_UPGRADE,)
        case database.Problem.RECORD_DAY_MISSING:
            return "the record blocks have no partition for today, so no read can be stored.", (RUN_UPGRADE,)
        case _:
            return _unusable(check, "FCON_DATABASE_URL")


def _database_problem(check: DatabaseCheck, level: Level, after: str) -> Problem:
    """The problem for a database that is not usable, at `level`, with `after` added to what is wrong.

    An upgrade that has changed since it ran has its own error, whatever the level.
    """
    if check.problem is database.Problem.CHANGED:
        return upgrade_changed((check.migrations or _NO_STATUS).changed[0].name)
    what, todo = _not_ready(check)
    return Problem(level, f"{what}{after}", todo)


def database_problem(check: DatabaseCheck) -> Problem:
    """The server's message for a database that is not usable (check.problem is set)."""
    return _database_problem(check, Level.WARNING, " Not ready.")


def database_notes(check: DatabaseCheck) -> tuple[Problem, ...]:
    """What is worth saying, once, about a database that is usable; nothing for one that is not.

    None of it stops the server being ready.
    """
    if check.problem is not None:
        return ()
    notes: list[Problem] = []
    if newer := (check.migrations or _NO_STATUS).newer:
        what = (
            f"the database has {_upgrades(len(newer))} newer than this version; expand-only upgrades keep it working."
        )
        notes.append(Problem(Level.INFO, what))
    if not check.icu:
        notes.append(
            Problem(
                Level.WARNING, f"the database has no ICU collation ({ICU_COLLATION}), so lists sort by character code."
            )
        )
    if check.months_ahead < ENOUGH_MONTHS_AHEAD:
        months = f"{check.months_ahead} month{'' if check.months_ahead == 1 else 's'}"
        notes.append(
            Problem(Level.WARNING, f"the audit log has partitions for only {months} after this one.", (RUN_UPGRADE,))
        )
    if check.days_ahead < ENOUGH_DAYS_AHEAD:
        notes.append(
            Problem(
                Level.WARNING,
                f"the record blocks have partitions for only {check.days_ahead} days after today.",
                (RUN_UPGRADE,),
            )
        )
    return tuple(notes)


def database_not_ready_for_command(check: DatabaseCheck) -> Problem:
    """A command's error for a database it cannot use (check.problem is set)."""
    return _database_problem(check, Level.ERROR, "")


def database_unusable(check: DatabaseCheck, setting: str) -> Problem:
    """A command's error for a database that is not usable, whose address it read from `setting`."""
    what, todo = _unusable(check, setting)
    return Problem(Level.ERROR, what, todo)


def upgrade_changed(name: str) -> Problem:
    """The problem when the upgrade `name` has changed since it ran."""
    return Problem(
        Level.ERROR, f"upgrade {name} has changed since it ran.", ("Restore it; never edit a migration that ran.",)
    )


def waiting_for_upgrade() -> str:
    """Not a problem: another upgrade holds the database for a moment."""
    return "waiting for another upgrade of the database to finish..."


def database_usable(check: DatabaseCheck, again: bool = False) -> str:
    """Not a problem: the line that says the database is ready."""
    address = check.address
    return f"the database {address.dbname} at {_where(address)} is usable{' again' if again else ''}. Ready."


# -- users ---------------------------------------------------------------

_PASSWORD_TODO = {
    PasswordProblem.TOO_SHORT: f"Use at least {rules.SHORTEST} characters.",
    PasswordProblem.TOO_LONG: f"Use at most {rules.LONGEST} characters.",
    PasswordProblem.TOO_COMMON: "Choose one that is not among the most common passwords.",
    PasswordProblem.OWN_NAME: "Choose one that is not the user name.",
}


def user_name_not_allowed(name: str) -> Problem:
    """The problem when `name` is not an allowed user name."""
    return Problem(
        Level.ERROR,
        f"the user name {name!r} is not allowed.",
        ("Use 1 to 64 lowercase letters, digits and . _ - @ +; an email address works.",),
    )


def user_name_taken(name: str) -> Problem:
    """The problem when another user has the name already."""
    return Problem(Level.ERROR, f"the user name {name} is taken.", ("Pick another name.",))


def weak_password(problem: PasswordProblem) -> Problem:
    """The problem when the password breaks a rule, with how to meet it."""
    return Problem(Level.ERROR, f"the password is {problem}.", (_PASSWORD_TODO[problem],))


def no_password() -> Problem:
    """The problem when no password was given."""
    return Problem(Level.ERROR, "no password was given.", ("Type it when asked, or give it as one line on stdin.",))


def passwords_differ() -> Problem:
    """The problem when the password typed again differs from the first."""
    return Problem(Level.ERROR, "the two passwords typed differ.", ("Type the same password twice.",))


def no_such_user(name: str) -> Problem:
    """The problem when no user has the name."""
    return Problem(Level.ERROR, f"no user is named {name}.", ("See who there is: fcon users list",))


def role_retired(reason: str) -> Problem:
    """The problem when the role given is retired; `reason` says so and which to give instead."""
    return Problem(Level.ERROR, f"{reason}.")


def only_administrator(reason: str) -> Problem:
    """The problem when a change would leave no administrator; `reason` says who the only one is."""
    return Problem(
        Level.ERROR, reason, ("Make another user an administrator: fcon users set-role <name> administrator",)
    )


# -- stored data (fcon data) ---------------------------------------------

_JSON_LINES = "Give a JSON-lines file: one JSON object a line, in UTF-8."
_READ_HELP = "For every option: fcon data read --help"


def no_such_dataset(name: str) -> Problem:
    """The problem when the catalog has no dataset of that full name."""
    return Problem(Level.ERROR, f"the catalog has no dataset {name}.", ("Check the dataset's full name.",))


def read_by_a_flow(flow: str, dataset: str) -> Problem:
    """The problem when `fcon data read` is asked for a dataset the flow `flow` reads."""
    return Problem(
        Level.ERROR,
        f"the flow {flow} reads {dataset}: run the flow instead.",
        ("Read a file only into a dataset no flow reads.",),
    )


def no_kept_scheme(name: str) -> Problem:
    """The problem when no slice of the dataset keeps the key and scheme `fcon data read` keeps."""
    return Problem(
        Level.ERROR,
        f"the dataset {name} keeps no key or scheme from fcon data read.",
        ("Read it with fcon data read first: that keeps its --key, --by and --time-zone.",),
    )


def kept_scheme_unreadable(name: str, reason: str) -> Problem:
    """The problem when the scheme kept in the dataset's slices cannot be read; `reason` names the part."""
    return Problem(
        Level.ERROR,
        f"the scheme the dataset {name} keeps cannot be read: {reason}.",
        ("Check the fcon:by and fcon:time_zone labels of its slices.",),
    )


def scheme_differs(name: str, kept: str, given: str) -> Problem:
    """The problem when a read names another key or scheme than the one the dataset's slices keep."""
    return Problem(
        Level.ERROR,
        f"the dataset {name} is read with {kept}, not {given}.",
        ("Read it again with the options it keeps.",),
    )


def file_unreadable(path: str, reason: str) -> Problem:
    """The problem when the records' file cannot be opened or is not UTF-8 text."""
    return Problem(Level.ERROR, f"cannot read {path}: {reason}.", (_JSON_LINES,))


def line_not_an_object(path: str, number: int) -> Problem:
    """The problem when a line of the records' file is not one JSON object."""
    return Problem(Level.ERROR, f"line {number} of {path} is not a JSON object.", (_JSON_LINES,))


def event_not_readable(path: str, number: int, reason: str) -> Problem:
    """The problem when a line of the events' file is not an event, or the inbox refuses its event; `reason` says why."""
    return Problem(
        Level.ERROR,
        f"line {number} of {path} is not an event: {reason}.",
        ('Give one event a line: {"id": "evt-1", "record": {...}} or {"id": "evt-2", "key": "1001"}.',),
    )


def dataset_not_pushed(name: str) -> Problem:
    """The problem when events are pushed to a dataset that is not fed by events."""
    return Problem(
        Level.ERROR,
        f"the dataset {name} is not fed by events, so it takes none.",
        ("Push to a dataset declared with change=Events(), or read this one with fcon data read.",),
    )


def record_not_readable(path: str, number: int, reason: str) -> Problem:
    """The problem when the record on a line lacks its key or a field its slice comes from."""
    return Problem(
        Level.ERROR,
        f"line {number} of {path} cannot be read into the dataset: {reason}.",
        ("Check the record against --key and --by.",),
    )


def option_not_readable(message: str) -> Problem:
    """The problem when `--by`, `--time-zone` or `--slice` cannot be read; `message` names the part."""
    return Problem(Level.ERROR, f"{message}.", (_READ_HELP,))


def complete_needs_slices() -> Problem:
    """The problem when `--complete` names no slice."""
    return Problem(
        Level.ERROR,
        "--complete needs the slices it reads in full.",
        ("Name each with --slice, such as --slice shop=12,day=2026-10-18",),
    )


def slices_need_complete() -> Problem:
    """The problem when `--slice` is given without `--complete`."""
    return Problem(
        Level.ERROR,
        "--slice names a slice read in full, so it needs --complete.",
        ("Add --complete, or leave out --slice for a read of changes only.",),
    )


def slice_read_already(slice_name: str, version_id: object) -> Problem:
    """The problem when another read of the slice is open (stored-versions, decision 5)."""
    return Problem(
        Level.ERROR,
        f'the slice "{slice_name}" is being read already (open version {version_id}); nothing was stored.',
        ("Wait for that read to end, then run this one again.",),
    )


def slice_would_be_emptied(slice_name: str, *, held_elsewhere: bool = False) -> Problem:
    """The problem when a complete read kept nothing for a slice that may not be emptied (R3.9).

    `held_elsewhere`: it read records, and other stores of the dataset's table hold every key (#94).
    """
    if held_elsewhere:
        return Problem(
            Level.ERROR,
            f'the read kept no records for the slice "{slice_name}": every key it read is another store\'s,'
            " which would empty it; nothing was stored.",
            ("Make keys unique per store, e.g. a key field that includes the store.",),
        )
    return Problem(
        Level.ERROR,
        f'the read returned no records for the slice "{slice_name}", which would empty it; nothing was stored.',
        ("If the source really has none, read it again with --allow-empty; else check the source.",),
    )


def no_such_record(dataset: str, key: str) -> Problem:
    """The problem when the dataset never had a record of that key."""
    return Problem(
        Level.ERROR,
        f"the dataset {dataset} has no record {key}.",
        ("Check the key: the value of the dataset's key field, such as 1002.",),
    )


def record_not_kept(key: str, commit: int, reason: str) -> Problem:
    """The problem when a record cannot be shown exactly as of a commit; `reason` names what is not kept."""
    return Problem(
        Level.ERROR,
        f"cannot show record {key} as of commit {commit}: {reason}.",
        ("Pick a commit the dataset has reached and still keeps: fcon data versions <dataset> lists them.",),
    )


# -- the catalog and settings --------------------------------------------


def not_definitions_file(file: str, what: str, expected: str) -> Problem:
    """The problem when `file` is not a package version's definitions: `what` is wrong, `expected` is wanted."""
    return Problem(Level.ERROR, f"{file} is not a definitions file: {what}.", (expected,))


def definitions_file_unreadable(file: str) -> Problem:
    """The problem when `file` cannot be read at all."""
    return not_definitions_file(file, "it cannot be read", "Give the path of a definitions file, JSON in UTF-8.")


def recorded_with_other_definitions(package: str, version: str) -> Problem:
    """The problem when a package version is recorded already with other definitions."""
    return Problem(
        Level.ERROR,
        f"{package} {version} is recorded already, with other definitions.",
        ("A recorded version never changes: give the changed code a new version.",),
    )


def _settings_of(kind: Kind) -> str:
    """Every setting of `kind`, in the list's order, as a line of what to do; a route's rules by what names they may have."""
    named = f"A {kind}'s settings: {', '.join(setting.name for setting in settings_of(kind))}"
    return f"{named}, and {RULE}<name>, its name {WHAT_A_RULE_NAME_IS}" if kind is Kind.ROUTE else named


def decided_by_code(name: str, kind: Kind, setting: str) -> Problem:
    """The problem when `setting` of the entry `name` is the code's to decide."""
    return Problem(
        Level.ERROR, f"the {setting} of {name} is decided by the code, not by a setting.", (_settings_of(kind),)
    )


def no_such_setting(kind: Kind, setting: str) -> Problem:
    """The problem when a `kind` has no setting named `setting`."""
    return Problem(Level.ERROR, f"a {kind} has no setting named {setting}.", (_settings_of(kind),))


def bad_setting_value(value: str, setting: str, expected: str) -> Problem:
    """The problem when `value` is not a value of `setting`; `expected` says what is."""
    article = "an" if setting[0] in "aeiou" else "a"
    return Problem(Level.ERROR, f'"{value}" is not {article} {setting}.', (expected,))


def looser_than_required(reason: str) -> Problem:
    """The problem when an operator's value would hold less than the flow requires; `reason` says what it requires."""
    return Problem(
        Level.ERROR, f"{reason}.", ("Give one at least as strict; asking for less needs a new version of the flow.",)
    )


def kind_changed(reason: str) -> Problem:
    """The problem when a package version declares a known name as another kind; `reason` says which."""
    return Problem(Level.ERROR, f"{reason}.", ("A name keeps its kind: give the new one a name of its own.",))


def shared_webhook_secret(reason: str) -> Problem:
    """The problem (`shared-webhook-secret`) when a dataset's webhook secret is another package's dataset's too."""
    return Problem(
        Level.ERROR,
        f"{reason}.",
        ('Give each dataset its own webhook secret, such as Secret("refunds_webhook").',),
    )


def fetch_taken_away(reason: str, fix: str) -> Problem:
    """The problem when a version's source for a pushed dataset can't fetch by key, as its last version could; `fix` is the catalog's."""
    return Problem(Level.ERROR, f"{reason}.", (fix,))


def bad_sign_in(reason: str, fix: str) -> Problem:
    """The problem when a connector's sign-in breaks a rule of the kit; `fix` is the kit's."""
    return Problem(Level.ERROR, f"{reason}.", (fix,))


def sign_in_differs(reason: str) -> Problem:
    """The problem (`sign-in-differs`) when a connection signs in another way in another package, or in the version."""
    return Problem(
        Level.ERROR,
        f"{reason}.",
        ("Declare the same sign-in in each package that uses the connection, or give this one another connection.",),
    )


def rename_across_kinds(reason: str) -> Problem:
    """The problem when a package version renames an entry of one kind to a name of another."""
    return Problem(
        Level.ERROR,
        f"{reason}.",
        ("A rename keeps the kind: give the new one a name of its own, without renamed_from.",),
    )


def flagged_value(name: str, setting: str) -> Problem:
    """The warning for an operator's value of `name`, which the code no longer has."""
    return Problem(
        Level.WARNING,
        f"the operator's {setting} of {name} is for a name the code no longer has.",
        (f"Clear it with: fcon settings clear {name} {setting}",),
    )


def no_such_entry(name: str) -> Problem:
    """The problem when no flow, dataset or route has the name."""
    return Problem(Level.ERROR, f"no flow, dataset or route is named {name}.", ("fcon catalog list shows the names.",))


def flow_not_waiting(name: str) -> Problem:
    """The problem when `fcon readiness` names a flow that runs on a schedule or by hand, so has no periods."""
    return Problem(
        Level.ERROR,
        f"the flow {name} does not wait for its data.",
        ("Only a flow declared with when_ready=fc.Ready([...]) has periods.",),
    )


def not_a_period(reason: str) -> Problem:
    """The problem when `fcon readiness close` names no period of the flow; `reason` says why."""
    return Problem(Level.ERROR, f"{reason}.", ("fcon readiness <flow> lists its periods and their starts.",))


def readiness_usage() -> Problem:
    """The problem when `fcon readiness` is given neither a flow nor `close <flow> <period start>`."""
    return Problem(
        Level.ERROR,
        "give a flow, or close <flow> <period start>.",
        ("fcon readiness shop-flows.report, or fcon readiness close shop-flows.report 2026-10-18 --reason <why>",),
    )


def not_in_code(reason: str) -> Problem:
    """The problem when a value is set on an entry the code no longer has; `reason` names it."""
    return Problem(Level.ERROR, f"{reason}.")


def waits_for_off_flows(reason: str) -> Problem:
    """The problem when a flow switched on waits for another package's flow that is off (R2.20); `reason` names both."""
    return Problem(Level.ERROR, f"{reason}.", ("Switch on the flow it waits for first, or leave this flow off.",))


def declares_no_comparison(reason: str) -> Problem:
    """The problem when a full comparison's schedule is set on a dataset that declares no comparison; `reason` says why."""
    return Problem(Level.ERROR, f"{reason}.", (DeclaresNoComparisonError.fix,))


def needs_a_reason(reason: str) -> Problem:
    """The problem when a protected environment refuses a change without a reason; `reason` says which."""
    return Problem(Level.ERROR, f"{reason}.", ("Say why with --reason.",))


# -- connections (fcon connections) ----------------------------------------------


def connection_refused(reason: str) -> Problem:
    """The problem when a change to, or a test of, a connection is refused; `reason` says why and what to do."""
    return Problem(Level.ERROR, f"{reason}.")


def resealing_stopped() -> Problem:
    """The problem when Ctrl+C or the database stopped `fcon secrets reseal` before its end: nothing is lost, and it is run again."""
    return Problem(
        Level.ERROR,
        "stopped before every secret was sealed again.",
        (
            "Those sealed already stay so, and the others still open with FCON_ENCRYPTION_KEY_PREVIOUS.",
            "If you did not stop it, check the database: fcon db status",
            "Run it again for the rest: fcon secrets reseal --by <your user name>",
        ),
    )


def no_secret_value() -> Problem:
    """The problem when set-secret was given no value."""
    return Problem(
        Level.ERROR,
        "no value of the secret was given.",
        ('Type it when asked, or give it as one line on stdin: printf %s "$KEY" | fcon connections set-secret ...',),
    )


# -- workers (fcon worker) ---------------------------------------------------


def code_differs(package: str, version: str) -> Problem:
    """The problem when a package folder's code is not what the catalog recorded as that version."""
    return Problem(
        Level.ERROR,
        f"the code of {package} differs from version {version} in the catalog.",
        (
            f"Record it first: fcon build, then fcon catalog record dist/{package}-{version}.catalog.json",
            "A recorded version never changes: changed code needs a new version.",
        ),
    )


def code_not_read(package: str, version: str, reason: str) -> Problem:
    """The problem when a package folder's code cannot be imported, or declares something wrong; `reason` says what."""
    return Problem(
        Level.ERROR,
        f"the code of {package} {version} cannot be read: {reason}",
        ("Run fcon check in the package's folder, correct what it finds, then start the worker again.",),
    )


# -- API tokens (fcon tokens) --------------------------------------------------


def token_refused(reason: str) -> Problem:
    """The problem when a token cannot be made as asked: its name, or how long it lasts; `reason` says which."""
    return Problem(
        Level.ERROR, f"{reason}.", ("A name is 1 to 64 of a-z, 0-9, . _ and -; a token lasts 1 to 365 days.",)
    )


def token_name_taken(name: str) -> Problem:
    """The problem when another token of the tenant has the name, revoked or not."""
    return Problem(
        Level.ERROR,
        f"a token is named {name} already.",
        (f"Choose another name, or revoke it: fcon tokens revoke {name}",),
    )


def token_user_disabled(name: str) -> Problem:
    """The problem when the user a token would belong to is disabled: its token would never work."""
    return Problem(
        Level.ERROR,
        f"the user {name} is disabled.",
        (f"Enable them first, fcon users enable {name}, or name another user.",),
    )


def publishing_needs_an_operator(reason: str) -> Problem:
    """The problem when a token that may only publish would be below an operator; `reason` says whose role is."""
    fix = "Give the token --role operator, for a user who is an operator or above"
    return Problem(Level.ERROR, f"{reason}.", (f"{fix} (fcon users set-role <name> operator).",))


def no_such_token(name: str) -> Problem:
    """The problem when no token has the name."""
    return Problem(Level.ERROR, f"no token is named {name}.", ("See the tokens: fcon tokens list",))


# -- the package registry (fcon registry) --------------------------------------------


def index_address_not_allowed(reason: str) -> Problem:
    """The problem when a package index's address is refused; `reason` says why."""
    fix = "Give the address of the index's simple API, over https, such as https://pypi.org/simple/;"
    return Problem(Level.ERROR, f"{reason}.", (f"{fix} its username and password with --username and --password.",))


def index_listed_already(url: str) -> Problem:
    """The problem when the package index is listed already."""
    fix = "See the list: fcon registry indexes list. To change its username or password, remove it,"
    return Problem(Level.ERROR, f"the package index {url} is listed already.", (f"{fix} then add it again.",))


def index_password_needs_key(reason: str) -> Problem:
    """The problem when an index's password can't be sealed: FCON_ENCRYPTION_KEY is not set; `reason` names the index."""
    return Problem(
        Level.ERROR, f"{reason}.", ("Set FCON_ENCRYPTION_KEY as the server has it, then add the index again.",)
    )


def no_such_index(url: str) -> Problem:
    """The problem when no package index of the address is listed."""
    return Problem(Level.ERROR, f"no package index {url} is listed.", ("See the list: fcon registry indexes list",))


# -- the delivery ledger -----------------------------------------------------


def no_such_route(name: str) -> Problem:
    """The problem when the catalog has no route of the name."""
    return Problem(Level.ERROR, f"no route is named {name}.", ("fcon catalog list shows the names.",))


def route_not_in_project(name: str, folder: str) -> Problem:
    """The problem when the project in `folder` declares no route of the name."""
    return Problem(
        Level.ERROR,
        f"the project in {folder} declares no route {name}.",
        ("Give the route's full name, <package>.<route>, and the project's folder with --project.",),
    )


def project_not_loaded(folder: str, reason: str) -> Problem:
    """The problem when the project in `folder` cannot be loaded; `reason` says why."""
    return Problem(Level.ERROR, f"the project in {folder} cannot be loaded: {reason}.", ("fcon check says more.",))


_SET_SIGN_IN_LOCALLY = (
    "Set the sign-in's settings in fcon.local.toml's [settings.<route>] and its secrets in its [secrets] "
    "(or as FCON_SECRET_<NAME>), then deliver again."
)


def destination_not_signed_in(route: str, reason: str) -> Problem:
    """The problem when a route's destination cannot sign in for a local delivery; `reason` says why."""
    return Problem(
        Level.ERROR,
        f"the destination of {route} cannot sign in: {reason}.",
        (_SET_SIGN_IN_LOCALLY,),
    )


def not_found(what: str) -> Problem:
    """The problem when a delivery, set-aside record or cross-reference is not there; `what` names it."""
    return Problem(Level.ERROR, f"{what}.", ("fcon data deliveries <route> lists the deliveries and their ids.",))


def move_refused(reason: str) -> Problem:
    """The problem when the ledger refuses an operator's move; `reason` says why."""
    return Problem(Level.ERROR, f"{reason}.", ("fcon data deliveries <route> shows where each delivery stands.",))
