"""The settings of the commands: FCON_* environment variables only.

In development a git-ignored .env file in the current directory fills in only what the environment leaves unset.
--host and --port win for one run of `fcon server`. A mistake raises SettingsError, with the error helper's words
for it.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import timedelta
from pathlib import Path
from typing import NoReturn

import psycopg
from psycopg import conninfo

from fcon_cli import problems
from fcon_cli.problems import ProblemError
from fcon_sdk.boundary.lockdown import HostLimits
from fcon_server.connections.sealing import EncryptionKey, NotAFernetKeyError
from fcon_server.engine.settings import Settings as EngineSettings
from fcon_server.engine.settings import default_settings
from fcon_server.proxies import NotAProxyError, TrustedProxies, trusted_proxies
from fcon_server.users.rules import normal_name, user_name_problem
from fcon_server.worker.environment_cache import default_cache
from fcon_server.worker.reads import READ_TIME_LIMIT_S
from fcon_server.worker.supervisor import HOST_LIMITS, TASKS_AT_ONCE, WorkerSettings

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8080
ENV_FILE = ".env"
LOG_FORMATS = ("text", "json")  # unset: text on a terminal, json elsewhere
DEFAULT_POOL_SIZE = 5
PREPARE = {"on": True, "off": False}  # off: for a connection pooler in front of Postgres
PROTECTED = {"on": True, "off": False}  # on: every change needs a reason (settings design 8, server-commands 5)
SIGN_IN_ALLOW_HTTP = {"true": True, "false": False}  # true: sign in at plain http token addresses, for simulators (#88)
SHORTEST_SECRET_KEY = 32  # characters
DEFAULT_ENVIRONMENT = "development"


class SettingsError(ProblemError):
    """A settings mistake only a person can fix: the command stops."""


@dataclass(frozen=True)
class Settings:
    """What `fcon server` runs with, read from the environment and checked."""

    host: str
    port: int
    database_url: str = field(repr=False)  # may hold a password
    secret_key: str = field(repr=False)
    log_format: str = ""
    pool_size: int = DEFAULT_POOL_SIZE
    prepare: bool = True
    previous_secret_key: str | None = field(default=None, repr=False)
    environment: str = DEFAULT_ENVIRONMENT
    protected: bool = False
    first_admin: str | None = None
    trusted_proxies: TrustedProxies | None = None
    encryption_key: EncryptionKey | None = field(default=None, repr=False)  # seals the secrets the pages set
    sign_in_allow_http: bool = False  # lets the pages take a plain http address for a side that signs in


@dataclass(frozen=True)
class DatabaseSettings:
    """What the commands that reach the database run with: `fcon db`, `fcon users`, `fcon catalog` and `fcon settings`.

    The app's address, the owner's for upgrades (FCON_MIGRATION_DATABASE_URL, else the app's), and whether the
    environment is protected (FCON_PROTECTED).
    """

    database_url: str = field(repr=False)  # may hold a password
    migration_database_url: str = field(repr=False)
    protected: bool = False


def read_env_file(path: Path) -> dict[str, str]:
    """The NAME=value lines of the file at `path`, or none when there is no file.

    It is UTF-8, with or without the byte-order mark some Windows editors write. Lines without `=`,
    blank lines among them, and # comments are skipped.
    """
    if not path.is_file():
        return {}
    values: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        name, equals, value = line.strip().partition("=")
        if equals and not name.startswith("#"):
            values[name.strip()] = value.strip()
    return values


def _checked_port(name: str, text: str) -> int:
    """The port `text` names, from 1 to 65535; raises SettingsError naming `name` for anything else."""
    port = int(text) if text.isdigit() else 0
    if not 1 <= port <= 65535:
        raise SettingsError(problems.port_not_a_number(name, text))
    return port


def _port(variables: Mapping[str, str], option: int | None) -> int:
    """The port to listen on: the --port option, else FCON_PORT, else PORT, else DEFAULT_PORT."""
    if option is not None:
        return _checked_port("--port", str(option))
    name = "FCON_PORT" if "FCON_PORT" in variables else "PORT"
    return _checked_port(name, variables.get(name, str(DEFAULT_PORT)))


def _checked_database_url(name: str, url: str) -> str:
    """The address `url`, once it is one psycopg reads; raises SettingsError naming `name` otherwise.

    psycopg takes a postgresql:// or postgres:// URL, or libpq's key=value form. Never repeated: it may hold a password.
    """
    try:
        port = str(conninfo.conninfo_to_dict(url).get("port") or "5432")
    except psycopg.ProgrammingError:
        port = ""
    if not port.isdigit():
        raise SettingsError(problems.database_url_not_postgres(name))
    return url


def _database_url(variables: Mapping[str, str]) -> str:
    """The app's address from FCON_DATABASE_URL; raises SettingsError when it is unset or not Postgres."""
    url = variables.get("FCON_DATABASE_URL", "")
    if not url:
        raise SettingsError(problems.database_url_missing())
    return _checked_database_url("FCON_DATABASE_URL", url)


def _log_format(variables: Mapping[str, str]) -> str:
    """FCON_LOG_FORMAT: text, json, or "" when unset; raises SettingsError for anything else."""
    chosen = variables.get("FCON_LOG_FORMAT", "")
    if chosen and chosen not in LOG_FORMATS:
        raise SettingsError(problems.log_format_unknown(chosen))
    return chosen


def _pool_size(variables: Mapping[str, str]) -> int:
    """FCON_DATABASE_POOL_SIZE, a whole number from 1 up, or DEFAULT_POOL_SIZE when unset."""
    text = variables.get("FCON_DATABASE_POOL_SIZE", "")
    if not text:
        return DEFAULT_POOL_SIZE
    if not text.isdigit() or int(text) < 1:
        raise SettingsError(problems.pool_size_not_a_number(text))
    return int(text)


def _prepare(variables: Mapping[str, str]) -> bool:
    """Whether to prepare statements: FCON_DATABASE_PREPARE on (the default) or off."""
    text = variables.get("FCON_DATABASE_PREPARE", "") or "on"
    if text not in PREPARE:
        raise SettingsError(problems.prepare_unknown(text))
    return PREPARE[text]


def _protected(variables: Mapping[str, str]) -> bool:
    """Whether the environment is protected: FCON_PROTECTED on, or off (the default)."""
    text = variables.get("FCON_PROTECTED", "") or "off"
    if text not in PROTECTED:
        raise SettingsError(problems.protected_unknown(text))
    return PROTECTED[text]


def _secret_key(variables: Mapping[str, str], name: str) -> str | None:
    """The secret key in the setting `name`, or None when it is unset.

    Raises SettingsError when it has fewer than SHORTEST_SECRET_KEY characters. Never repeated: it is a secret.
    """
    key = variables.get(name, "")
    if key and len(key) < SHORTEST_SECRET_KEY:
        raise SettingsError(problems.secret_key_too_short(name))
    return key or None


def _first_admin(variables: Mapping[str, str]) -> str | None:
    """The user name, as it is stored, of the administrator to make on a start with no users."""
    typed = variables.get("FCON_FIRST_ADMIN", "")
    if not typed.strip():
        return None
    if user_name_problem(name := normal_name(typed)) is not None:
        raise SettingsError(problems.first_admin_not_allowed(typed.strip()))
    return name


def _trusted_proxies(variables: Mapping[str, str]) -> TrustedProxies | None:
    """The proxies FCON_TRUSTED_PROXIES trusts, or None when it is unset.

    Raises SettingsError for an item that is not an address or a range.
    """
    try:
        return trusted_proxies(variables.get("FCON_TRUSTED_PROXIES", ""))
    except NotAProxyError as err:
        raise SettingsError(problems.trusted_proxies_not_addresses(err.item)) from None


def _no_secret_key() -> NoReturn:
    """Stop because FCON_SECRET_KEY is not set."""
    raise SettingsError(problems.secret_key_missing())


def load_settings(
    environ: Mapping[str, str], directory: Path, host: str | None = None, port: int | None = None
) -> Settings:
    """The settings of `fcon server`: `environ` over the .env file in `directory`, and `host` and `port` over both.

    Raises SettingsError for a setting that is missing or wrong.
    """
    variables = {**read_env_file(directory / ENV_FILE), **environ}
    return Settings(
        database_url=_database_url(variables),
        host=host or variables.get("FCON_HOST", DEFAULT_HOST),
        port=_port(variables, port),
        log_format=_log_format(variables),
        pool_size=_pool_size(variables),
        prepare=_prepare(variables),
        secret_key=_secret_key(variables, "FCON_SECRET_KEY") or _no_secret_key(),
        previous_secret_key=_secret_key(variables, "FCON_SECRET_KEY_PREVIOUS"),
        environment=variables.get("FCON_ENVIRONMENT", "").strip() or DEFAULT_ENVIRONMENT,
        protected=_protected(variables),
        first_admin=_first_admin(variables),
        trusted_proxies=_trusted_proxies(variables),
        encryption_key=_encryption_key(variables),
        sign_in_allow_http=sign_in_allow_http(variables),
    )


def load_database_settings(environ: Mapping[str, str], directory: Path) -> DatabaseSettings:
    """The database addresses: `environ` over the .env file in `directory`.

    Raises SettingsError when FCON_DATABASE_URL is unset, when an address is not a Postgres one, or when
    FCON_PROTECTED is not on or off.
    """
    variables = {**read_env_file(directory / ENV_FILE), **environ}
    database_url = _database_url(variables)
    owner_url = variables.get("FCON_MIGRATION_DATABASE_URL", "")
    return DatabaseSettings(
        database_url=database_url,
        migration_database_url=_checked_database_url("FCON_MIGRATION_DATABASE_URL", owner_url)
        if owner_url
        else database_url,
        protected=_protected(variables),
    )


def _fernet_key(variables: Mapping[str, str], name: str) -> str | None:
    """The Fernet key in the setting `name`, or None when it is unset.

    Raises SettingsError when it is not a Fernet key. Never repeated: it is a secret.
    """
    text = variables.get(name, "").strip()
    if text:
        try:
            EncryptionKey(text)
        except NotAFernetKeyError:
            raise SettingsError(problems.encryption_key_not_fernet(name)) from None
    return text or None


def _encryption_key(variables: Mapping[str, str]) -> EncryptionKey | None:
    """The key for connections' secrets in FCON_ENCRYPTION_KEY, with FCON_ENCRYPTION_KEY_PREVIOUS if set; None when unset.

    The previous key only opens what it sealed, so it is ignored without a current key. Raises
    SettingsError when either is not a Fernet key.
    """
    text = _fernet_key(variables, "FCON_ENCRYPTION_KEY")
    previous = _fernet_key(variables, "FCON_ENCRYPTION_KEY_PREVIOUS")
    return None if text is None else EncryptionKey(text, previous)


def load_encryption_key(environ: Mapping[str, str], directory: Path) -> EncryptionKey | None:
    """The key that seals and opens connections' secrets (FCON_ENCRYPTION_KEY): `environ` over the .env file in `directory`.

    None when it is unset; raises SettingsError when it, or FCON_ENCRYPTION_KEY_PREVIOUS, is not a Fernet key.
    """
    return _encryption_key({**read_env_file(directory / ENV_FILE), **environ})


def _worker_tasks(variables: Mapping[str, str]) -> int:
    """FCON_WORKER_TASKS, a whole number from 1 up, or TASKS_AT_ONCE when unset."""
    text = variables.get("FCON_WORKER_TASKS", "")
    if not text:
        return TASKS_AT_ONCE
    if not text.isdigit() or int(text) < 1:
        raise SettingsError(problems.worker_tasks_not_a_number(text))
    return int(text)


def _read_time_limit(variables: Mapping[str, str]) -> float:
    """FCON_WORKER_READ_TIME_LIMIT, whole seconds from 1 up, or READ_TIME_LIMIT_S when unset."""
    text = variables.get("FCON_WORKER_READ_TIME_LIMIT", "")
    if not text:
        return READ_TIME_LIMIT_S
    if not text.isdigit() or int(text) < 1:
        raise SettingsError(problems.read_time_limit_not_a_number(text))
    return float(text)


def _engine(variables: Mapping[str, str]) -> EngineSettings:
    """The engine's numbers: the first wait before a passing error is tried again, and how long database errors are ridden out.

    FCON_WORKER_RETRY_WAIT is whole seconds from 1 up; unset, the default's minute. The later waits
    double from it, up to the longest wait. FCON_WORKER_DATABASE_RETRY_FOR is whole minutes from 1 up;
    unset, the default's 15 (#202 group 1 D). Raises SettingsError for anything else.
    """
    engine = default_settings()
    wait = variables.get("FCON_WORKER_RETRY_WAIT", "")
    if wait:
        if not wait.isdigit() or int(wait) < 1:
            raise SettingsError(problems.retry_wait_not_a_number(wait))
        engine = replace(engine, first_wait=timedelta(seconds=int(wait)))
    retry_for = variables.get("FCON_WORKER_DATABASE_RETRY_FOR", "")
    if retry_for:
        if not retry_for.isdigit() or int(retry_for) < 1:
            raise SettingsError(problems.database_retry_for_not_a_number(retry_for))
        engine = replace(engine, database_retry_for=timedelta(minutes=int(retry_for)))
    return engine


def _host_users(variables: Mapping[str, str]) -> int | None:
    """FCON_HOST_USERS, the image's pool of host users: a whole number from 1 up, or None when unset (a developer's machine)."""
    text = variables.get("FCON_HOST_USERS", "")
    if not text:
        return None
    if not text.isdigit() or int(text) < 1:
        raise SettingsError(problems.host_users_not_a_number(text))
    return int(text)


def _hosts_unisolated(variables: Mapping[str, str]) -> bool:
    """FCON_HOSTS_UNISOLATED: on runs a production worker's hosts as itself, on purpose; off or unset, isolated or refused."""
    text = variables.get("FCON_HOSTS_UNISOLATED", "") or "off"
    if text not in PROTECTED:  # the same two words
        raise SettingsError(problems.hosts_unisolated_unknown(text))
    return PROTECTED[text]


def _host_limit(variables: Mapping[str, str], name: str, default: int) -> int:
    """A host's limit `name`, a whole number from 1 up, or `default` when unset."""
    text = variables.get(name, "")
    if not text:
        return default
    if not text.isdigit() or int(text) < 1:
        raise SettingsError(problems.host_limit_not_a_number(name, text, default))
    return int(text)


def _host_limits(variables: Mapping[str, str]) -> HostLimits:
    """FCON_HOST_MEMORY_MB, FCON_HOST_PROCESSES and FCON_HOST_OPEN_FILES, each defaulting to HOST_LIMITS'."""
    return HostLimits(
        memory_mb=_host_limit(variables, "FCON_HOST_MEMORY_MB", HOST_LIMITS.memory_mb or 0),
        processes=_host_limit(variables, "FCON_HOST_PROCESSES", HOST_LIMITS.processes or 0),
        open_files=_host_limit(variables, "FCON_HOST_OPEN_FILES", HOST_LIMITS.open_files or 0),
    )


def sign_in_allow_http(variables: Mapping[str, str]) -> bool:
    """Whether a connection's side may sign in over plain http: FCON_SIGN_IN_ALLOW_HTTP true, or false (the default).

    Read by the server and the worker. Raises SettingsError for any other value.
    """
    text = variables.get("FCON_SIGN_IN_ALLOW_HTTP", "") or "false"
    if text not in SIGN_IN_ALLOW_HTTP:
        raise SettingsError(problems.sign_in_allow_http_unknown(text))
    return SIGN_IN_ALLOW_HTTP[text]


def load_sign_in_allow_http(environ: Mapping[str, str], directory: Path) -> bool:
    """Whether a connection's side may sign in over plain http (FCON_SIGN_IN_ALLOW_HTTP): `environ` over the .env file.

    For `fcon connections set`, `clear` and `test`, and `fcon connectors check`, which signs in as a worker does. Raises
    SettingsError for a value other than true or false.
    """
    return sign_in_allow_http({**read_env_file(directory / ENV_FILE), **environ})


def _from(directory: Path, path: Path) -> Path:
    """`path` as given when it starts at a root, else read from `directory`."""
    return path if path.root else directory / path


def load_worker_settings(environ: Mapping[str, str], directory: Path) -> WorkerSettings:
    """How `fcon worker` runs: `environ` over the .env file in `directory`, with its key for secrets, if any.

    Its cache of environments is FCON_WORKER_CACHE, read from `directory` when relative (the load
    check runs in a host's own folder), else the user's own (package-install, decision 8), or, with
    a pool of host users, one every host can read (host-isolation).
    Raises SettingsError for FCON_WORKER_TASKS, FCON_WORKER_READ_TIME_LIMIT, FCON_WORKER_RETRY_WAIT, FCON_HOST_USERS or a
    host's limit that is not a whole number from 1 up, FCON_HOSTS_UNISOLATED neither on nor off, for
    an FCON_ENCRYPTION_KEY or FCON_ENCRYPTION_KEY_PREVIOUS that is not a Fernet key, and for an
    FCON_SIGN_IN_ALLOW_HTTP other than true or false.
    """
    variables = {**read_env_file(directory / ENV_FILE), **environ}
    cache = variables.get("FCON_WORKER_CACHE", "")
    host_users = _host_users(variables)
    return WorkerSettings(
        tasks_at_once=_worker_tasks(variables),
        read_time_limit_s=_read_time_limit(variables),
        engine=_engine(variables),
        encryption_key=_encryption_key(variables),
        cache=_from(directory, Path(cache)) if cache else default_cache(pooled=host_users is not None),
        host_users=host_users,
        hosts_unisolated=_hosts_unisolated(variables),
        host_limits=_host_limits(variables),
        sign_in_allow_http=sign_in_allow_http(variables),
    )
