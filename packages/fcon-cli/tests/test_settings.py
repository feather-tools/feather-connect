"""Tests of where the commands get their settings.

FCON_* variables, .env in the current directory for what they leave unset, and --host/--port for one run of
`fcon server`.
"""

from datetime import timedelta
from pathlib import Path

import pytest

from fcon_cli import problems
from fcon_cli.settings import (
    DatabaseSettings,
    Settings,
    SettingsError,
    load_database_settings,
    load_encryption_key,
    load_settings,
    load_sign_in_allow_http,
    load_worker_settings,
)
from fcon_sdk.boundary.lockdown import HostLimits
from fcon_server.connections.sealing import EncryptionKey, Place

URL = "postgresql://feather:feather@127.0.0.1:5442/feather"
KEY = "k" * 32
BASE = {"FCON_DATABASE_URL": URL, "FCON_SECRET_KEY": KEY}


def test_it_listens_on_its_own_machine_at_8080_by_default(tmp_path: Path):
    settings = load_settings(BASE, tmp_path)

    assert settings == Settings(host="127.0.0.1", port=8080, database_url=URL, secret_key=KEY)


def test_the_hosts_port_is_used_when_fcon_port_is_not_set(tmp_path: Path):
    settings = load_settings({**BASE, "PORT": "9000"}, tmp_path)

    assert settings.port == 9000


def test_fcon_port_wins_over_the_hosts_port(tmp_path: Path):
    settings = load_settings({**BASE, "PORT": "9000", "FCON_PORT": "9100"}, tmp_path)

    assert settings.port == 9100


def test_fcon_host_sets_where_it_listens(tmp_path: Path):
    settings = load_settings({**BASE, "FCON_HOST": "0.0.0.0"}, tmp_path)  # noqa: S104

    assert settings.host == "0.0.0.0"  # noqa: S104


def test_the_options_win_over_the_variables_for_one_run(tmp_path: Path):
    environ = {**BASE, "FCON_HOST": "0.0.0.0", "FCON_PORT": "9100"}  # noqa: S104

    settings = load_settings(environ, tmp_path, host="127.0.0.2", port=9200)

    assert (settings.host, settings.port) == ("127.0.0.2", 9200)


def test_env_file_fills_in_only_what_the_environment_leaves_unset(tmp_path: Path):
    (tmp_path / ".env").write_text(
        "# the worktree's settings\n\nFCON_PORT=18004\nFCON_DATABASE_URL=postgresql://x@h/from_file\n",
        encoding="utf-8",
    )

    settings = load_settings(BASE, tmp_path)

    assert (settings.port, settings.database_url) == (18004, URL)


def mistake(environ: dict[str, str], directory: Path, port: int | None = None) -> problems.Problem:
    with pytest.raises(SettingsError) as raised:
        load_settings(environ, directory, port=port)
    return raised.value.problem


def test_a_missing_database_address_is_a_settings_mistake(tmp_path: Path):
    assert mistake({}, tmp_path) == problems.database_url_missing()


@pytest.mark.parametrize(
    "url",
    [
        "mysql://feather@db.internal/feather",
        "feather",
        "postgresql://feather:secret@[db.internal/feather",
        "postgresql://feather:secret@db.internal:abc/feather",
    ],
)
def test_an_address_that_is_not_postgres_is_a_settings_mistake(tmp_path: Path, url: str):
    assert mistake({"FCON_DATABASE_URL": url}, tmp_path) == problems.database_url_not_postgres()


@pytest.mark.parametrize(
    "url", ["postgres://feather@db.internal/feather", "host=db.internal dbname=feather sslmode=require"]
)
def test_every_address_psycopg_reads_is_a_postgres_address(tmp_path: Path, url: str):
    assert load_settings({**BASE, "FCON_DATABASE_URL": url}, tmp_path).database_url == url


def test_a_port_that_is_not_a_number_is_a_settings_mistake(tmp_path: Path):
    problem = mistake({"FCON_DATABASE_URL": URL, "FCON_PORT": "eighty"}, tmp_path)

    assert problem == problems.port_not_a_number("FCON_PORT", "eighty")


def test_the_hosts_port_is_named_when_it_is_not_a_number(tmp_path: Path):
    problem = mistake({"FCON_DATABASE_URL": URL, "PORT": "eighty"}, tmp_path)

    assert problem == problems.port_not_a_number("PORT", "eighty")


def test_a_port_beyond_65535_is_a_settings_mistake(tmp_path: Path):
    problem = mistake({"FCON_DATABASE_URL": URL, "FCON_PORT": "70000"}, tmp_path)

    assert problem == problems.port_not_a_number("FCON_PORT", "70000")


def test_a_port_option_of_0_is_a_settings_mistake(tmp_path: Path):
    assert mistake({"FCON_DATABASE_URL": URL}, tmp_path, port=0) == problems.port_not_a_number("--port", "0")


def test_the_log_format_is_read_with_the_settings(tmp_path: Path):
    settings = load_settings({**BASE, "FCON_LOG_FORMAT": "json"}, tmp_path)

    assert settings.log_format == "json"


def test_an_unknown_log_format_is_a_settings_mistake(tmp_path: Path):
    problem = mistake({"FCON_DATABASE_URL": URL, "FCON_LOG_FORMAT": "yaml"}, tmp_path)

    assert problem == problems.log_format_unknown("yaml")


def test_the_pool_has_5_connections_when_its_size_is_unset(tmp_path: Path):
    assert load_settings(BASE, tmp_path).pool_size == 5


def test_the_pool_size_is_read_with_the_settings(tmp_path: Path):
    settings = load_settings({**BASE, "FCON_DATABASE_POOL_SIZE": "12"}, tmp_path)

    assert settings.pool_size == 12


@pytest.mark.parametrize("text", ["0", "five", "-3"], ids=["zero", "a-word", "negative"])
def test_a_pool_size_that_is_not_a_whole_number_from_1_is_a_settings_mistake(tmp_path: Path, text: str):
    problem = mistake({"FCON_DATABASE_URL": URL, "FCON_DATABASE_POOL_SIZE": text}, tmp_path)

    assert problem == problems.pool_size_not_a_number(text)


@pytest.mark.parametrize(("text", "prepare"), [("", True), ("on", True), ("off", False)], ids=["unset", "on", "off"])
def test_prepared_statements_are_turned_off_only_by_off(tmp_path: Path, text: str, prepare: bool):
    environ = BASE | ({"FCON_DATABASE_PREPARE": text} if text else {})

    assert load_settings(environ, tmp_path).prepare is prepare


def test_a_prepare_setting_other_than_on_or_off_is_a_settings_mistake(tmp_path: Path):
    problem = mistake({"FCON_DATABASE_URL": URL, "FCON_DATABASE_PREPARE": "no"}, tmp_path)

    assert problem == problems.prepare_unknown("no")


OWNER_URL = "postgresql://owner:secret@127.0.0.1:5442/feather"


def test_the_database_commands_use_the_app_address_for_upgrades_when_no_owner_address_is_set(tmp_path: Path):
    settings = load_database_settings({"FCON_DATABASE_URL": URL}, tmp_path)

    assert settings == DatabaseSettings(database_url=URL, migration_database_url=URL)


def test_the_owner_address_is_used_for_upgrades_when_it_is_set(tmp_path: Path):
    settings = load_database_settings({"FCON_DATABASE_URL": URL, "FCON_MIGRATION_DATABASE_URL": OWNER_URL}, tmp_path)

    assert settings == DatabaseSettings(database_url=URL, migration_database_url=OWNER_URL)


def test_the_database_commands_read_env_file_for_what_the_environment_leaves_unset(tmp_path: Path):
    (tmp_path / ".env").write_text(
        f"FCON_DATABASE_URL={URL}\nFCON_MIGRATION_DATABASE_URL={OWNER_URL}\n", encoding="utf-8"
    )

    assert load_database_settings({}, tmp_path).migration_database_url == OWNER_URL


def test_the_database_commands_need_the_app_address(tmp_path: Path):
    with pytest.raises(SettingsError) as raised:
        load_database_settings({"FCON_MIGRATION_DATABASE_URL": OWNER_URL}, tmp_path)

    assert raised.value.problem == problems.database_url_missing()


def test_an_owner_address_that_is_not_postgres_is_a_settings_mistake(tmp_path: Path):
    with pytest.raises(SettingsError) as raised:
        load_database_settings({"FCON_DATABASE_URL": URL, "FCON_MIGRATION_DATABASE_URL": "feather"}, tmp_path)

    assert raised.value.problem == problems.database_url_not_postgres("FCON_MIGRATION_DATABASE_URL")


# -- the secret key and the environment's name ------------------------------


def test_the_secret_key_is_read_with_the_settings(tmp_path: Path):
    assert load_settings(BASE, tmp_path).secret_key == KEY


def test_a_missing_secret_key_is_a_settings_mistake(tmp_path: Path):
    assert mistake({"FCON_DATABASE_URL": URL}, tmp_path) == problems.secret_key_missing()


def test_a_secret_key_under_32_characters_is_a_settings_mistake(tmp_path: Path):
    assert mistake({**BASE, "FCON_SECRET_KEY": "k" * 31}, tmp_path) == problems.secret_key_too_short("FCON_SECRET_KEY")


def test_there_is_no_previous_secret_key_unless_one_is_set(tmp_path: Path):
    assert load_settings(BASE, tmp_path).previous_secret_key is None


def test_the_previous_secret_key_is_read_with_the_settings(tmp_path: Path):
    settings = load_settings({**BASE, "FCON_SECRET_KEY_PREVIOUS": "p" * 32}, tmp_path)

    assert settings.previous_secret_key == "p" * 32


def test_a_previous_secret_key_under_32_characters_is_a_settings_mistake(tmp_path: Path):
    assert mistake({**BASE, "FCON_SECRET_KEY_PREVIOUS": "p" * 31}, tmp_path) == problems.secret_key_too_short(
        "FCON_SECRET_KEY_PREVIOUS"
    )


def test_the_environment_is_development_unless_named(tmp_path: Path):
    assert load_settings(BASE, tmp_path).environment == "development"


def test_the_environments_name_is_read_with_the_settings(tmp_path: Path):
    assert load_settings({**BASE, "FCON_ENVIRONMENT": " staging "}, tmp_path).environment == "staging"


# -- the first administrator --------------------------------------------------


def test_no_first_administrator_is_named_unless_set(tmp_path: Path):
    assert load_settings(BASE, tmp_path).first_admin is None


def test_the_first_administrator_is_read_as_a_user_name_is_stored(tmp_path: Path):
    assert load_settings({**BASE, "FCON_FIRST_ADMIN": " Ann "}, tmp_path).first_admin == "ann"


def test_a_first_administrator_whose_name_breaks_the_rules_is_a_settings_mistake(tmp_path: Path):
    assert mistake({**BASE, "FCON_FIRST_ADMIN": "ann smith"}, tmp_path) == problems.first_admin_not_allowed("ann smith")


# -- the trusted proxies --------------------------------------------------------


def test_no_proxy_is_trusted_unless_set(tmp_path: Path):
    assert load_settings(BASE, tmp_path).trusted_proxies is None


def test_the_trusted_proxies_are_read_with_the_settings(tmp_path: Path):
    trusted = load_settings({**BASE, "FCON_TRUSTED_PROXIES": "172.16.0.0/12"}, tmp_path).trusted_proxies

    assert trusted is not None and trusted.trusts("172.20.0.3")


def test_trusted_proxies_that_are_not_addresses_are_a_settings_mistake(tmp_path: Path):
    assert mistake({**BASE, "FCON_TRUSTED_PROXIES": "caddy"}, tmp_path) == problems.trusted_proxies_not_addresses(
        "caddy"
    )


SECRETS = ("postgresql://app:app-password@db/fcon", "s" * 32, "p" * 32, "postgresql://owner:owner-password@db/fcon")


@pytest.mark.parametrize(
    "settings",
    [
        Settings("127.0.0.1", 8080, SECRETS[0], SECRETS[1], previous_secret_key=SECRETS[2]),
        DatabaseSettings(SECRETS[0], SECRETS[3]),
    ],
    ids=["server", "database"],
)
def test_the_settings_shown_hold_no_secret(settings: Settings | DatabaseSettings):
    """A setting printed while debugging, or in a traceback, gives away no password or key."""
    shown = repr(settings)

    assert [secret for secret in SECRETS if secret in shown] == []


# -- a protected environment (catalog-and-settings, design decision 8) ----------


@pytest.mark.parametrize(("text", "protected"), [("", False), ("off", False), ("on", True)], ids=["unset", "off", "on"])
def test_an_environment_is_protected_only_by_on(tmp_path: Path, text: str, protected: bool):
    environ = {"FCON_DATABASE_URL": URL} | ({"FCON_PROTECTED": text} if text else {})

    assert load_database_settings(environ, tmp_path).protected is protected


@pytest.mark.parametrize(("text", "protected"), [("", False), ("on", True)], ids=["unset", "on"])
def test_the_server_reads_whether_its_environment_is_protected(tmp_path: Path, text: str, protected: bool):
    """server-commands, design decision 5: a change through the API there needs a reason."""
    assert load_settings(BASE | ({"FCON_PROTECTED": text} if text else {}), tmp_path).protected is protected


def test_the_server_refuses_a_protected_setting_other_than_on_or_off(tmp_path: Path):
    with pytest.raises(SettingsError) as raised:
        load_settings({**BASE, "FCON_PROTECTED": "yes"}, tmp_path)

    assert raised.value.problem == problems.protected_unknown("yes")


def test_a_protected_setting_other_than_on_or_off_is_a_settings_mistake(tmp_path: Path):
    with pytest.raises(SettingsError) as raised:
        load_database_settings({"FCON_DATABASE_URL": URL, "FCON_PROTECTED": "yes"}, tmp_path)

    assert raised.value.problem == problems.protected_unknown("yes")


def test_a_worker_runs_4_tasks_at_once_when_unset(tmp_path: Path):
    assert load_worker_settings({}, tmp_path).tasks_at_once == 4


def test_a_workers_tasks_at_once_are_read_from_fcon_worker_tasks(tmp_path: Path):
    assert load_worker_settings({"FCON_WORKER_TASKS": "2"}, tmp_path).tasks_at_once == 2


@pytest.mark.parametrize("text", ["0", "four"], ids=["zero", "a-word"])
def test_tasks_at_once_that_are_not_a_whole_number_from_1_are_a_settings_mistake(tmp_path: Path, text: str):
    with pytest.raises(SettingsError) as raised:
        load_worker_settings({"FCON_WORKER_TASKS": text}, tmp_path)

    assert raised.value.problem == problems.worker_tasks_not_a_number(text)


def test_a_workers_cache_is_the_users_own_when_unset(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("HOME", str(tmp_path))

    assert load_worker_settings({}, tmp_path).cache == tmp_path / ".cache" / "fcon" / "environments"


def test_a_workers_cache_with_a_pool_of_host_users_is_one_every_host_can_read_when_unset(tmp_path: Path):
    assert load_worker_settings({"FCON_HOST_USERS": "8"}, tmp_path).cache == Path("/var/cache/fcon/environments")


def test_a_workers_cache_is_read_from_fcon_worker_cache(tmp_path: Path):
    assert load_worker_settings({"FCON_WORKER_CACHE": "/var/cache/fcon"}, tmp_path).cache == Path("/var/cache/fcon")


def test_a_relative_workers_cache_is_read_from_the_workers_folder(tmp_path: Path):
    """The load check runs in a host's own folder: a relative cache would be looked for there."""
    assert load_worker_settings({"FCON_WORKER_CACHE": "cache"}, tmp_path).cache == tmp_path / "cache"


def test_a_workers_read_time_limit_is_an_hour_when_unset(tmp_path: Path):
    assert load_worker_settings({}, tmp_path).read_time_limit_s == 3600


def test_a_workers_read_time_limit_is_read_from_fcon_worker_read_time_limit_in_seconds(tmp_path: Path):
    assert load_worker_settings({"FCON_WORKER_READ_TIME_LIMIT": "5"}, tmp_path).read_time_limit_s == 5


@pytest.mark.parametrize("text", ["0", "an hour"], ids=["zero", "words"])
def test_a_read_time_limit_that_is_not_a_whole_number_of_seconds_from_1_is_a_settings_mistake(
    tmp_path: Path, text: str
):
    with pytest.raises(SettingsError) as raised:
        load_worker_settings({"FCON_WORKER_READ_TIME_LIMIT": text}, tmp_path)

    assert raised.value.problem == problems.read_time_limit_not_a_number(text)


def test_a_workers_first_retry_wait_is_a_minute_when_unset(tmp_path: Path):
    assert load_worker_settings({}, tmp_path).engine.first_wait == timedelta(minutes=1)


def test_a_workers_first_retry_wait_is_read_from_fcon_worker_retry_wait_in_seconds(tmp_path: Path):
    engine = load_worker_settings({"FCON_WORKER_RETRY_WAIT": "5"}, tmp_path).engine

    assert (engine.first_wait, engine.tries) == (timedelta(seconds=5), 6)


@pytest.mark.parametrize("text", ["0", "a minute"], ids=["zero", "words"])
def test_a_retry_wait_that_is_not_a_whole_number_of_seconds_from_1_is_a_settings_mistake(tmp_path: Path, text: str):
    with pytest.raises(SettingsError) as raised:
        load_worker_settings({"FCON_WORKER_RETRY_WAIT": text}, tmp_path)

    assert raised.value.problem == problems.retry_wait_not_a_number(text)


def test_a_worker_rides_out_database_errors_for_15_minutes_by_default(tmp_path: Path):
    assert load_worker_settings({}, tmp_path).engine.database_retry_for == timedelta(minutes=15)


def test_how_long_database_errors_are_ridden_out_is_read_in_minutes(tmp_path: Path):
    variables = {"FCON_WORKER_DATABASE_RETRY_FOR": "40", "FCON_WORKER_RETRY_WAIT": "5"}

    engine = load_worker_settings(variables, tmp_path).engine

    assert (engine.database_retry_for, engine.first_wait) == (timedelta(minutes=40), timedelta(seconds=5))


@pytest.mark.parametrize("text", ["0", "an hour"], ids=["zero", "words"])
def test_a_database_retry_time_that_is_not_a_whole_number_of_minutes_from_1_is_a_settings_mistake(
    tmp_path: Path, text: str
):
    with pytest.raises(SettingsError) as raised:
        load_worker_settings({"FCON_WORKER_DATABASE_RETRY_FOR": text}, tmp_path)

    assert raised.value.problem == problems.database_retry_for_not_a_number(text)


ENCRYPTION_KEY = "Y2xpLXRlc3Qta2V5LWZvci10aGUtY29ubmVjdGlvbnM="  # a Fernet key
OLD_ENCRYPTION_KEY = "YW5vdGhlci10ZXN0LWtleS1mb3ItdGhlLXNlY3JldHM="  # another Fernet key


def test_there_is_no_key_for_secrets_unless_one_is_set(tmp_path: Path):
    assert load_encryption_key({}, tmp_path) is None


def test_the_key_for_secrets_is_read_from_fcon_encryption_key(tmp_path: Path):
    key = load_encryption_key({"FCON_ENCRYPTION_KEY": ENCRYPTION_KEY}, tmp_path)

    assert key is not None and key.key_id == EncryptionKey(ENCRYPTION_KEY).key_id


@pytest.mark.parametrize("name", ["FCON_ENCRYPTION_KEY", "FCON_ENCRYPTION_KEY_PREVIOUS"])
def test_a_key_for_secrets_that_is_not_a_fernet_key_is_a_settings_mistake_that_never_repeats_it(
    tmp_path: Path, name: str
):
    with pytest.raises(SettingsError) as raised:
        load_encryption_key({"FCON_ENCRYPTION_KEY": ENCRYPTION_KEY, name: "not-a-fernet-key-of-the-trial"}, tmp_path)

    assert raised.value.problem == problems.encryption_key_not_fernet(name)
    assert "not-a-fernet-key-of-the-trial" not in raised.value.problem.text()


def test_the_not_a_fernet_key_problem_shows_how_to_make_one():
    assert problems.MAKE_A_FERNET_KEY in problems.encryption_key_not_fernet("FCON_ENCRYPTION_KEY").text()


def test_the_previous_key_for_secrets_still_opens_what_it_sealed(tmp_path: Path):
    old = EncryptionKey(OLD_ENCRYPTION_KEY)
    place = Place("default", "erp-prices", "erp-api-key")
    sealed = old.seal("k3y-0f-the-trial", place)

    key = load_encryption_key(
        {"FCON_ENCRYPTION_KEY": ENCRYPTION_KEY, "FCON_ENCRYPTION_KEY_PREVIOUS": OLD_ENCRYPTION_KEY}, tmp_path
    )

    assert key is not None and key.open(sealed, old.key_id, place) == "k3y-0f-the-trial"


def test_a_previous_key_for_secrets_without_a_current_one_gives_no_key(tmp_path: Path):
    assert load_encryption_key({"FCON_ENCRYPTION_KEY_PREVIOUS": OLD_ENCRYPTION_KEY}, tmp_path) is None


def test_a_worker_gets_the_key_for_secrets(tmp_path: Path):
    worker = load_worker_settings({"FCON_ENCRYPTION_KEY": ENCRYPTION_KEY}, tmp_path)

    assert worker.encryption_key is not None


def test_the_server_gets_the_key_for_secrets(tmp_path: Path):
    settings = load_settings({**BASE, "FCON_ENCRYPTION_KEY": ENCRYPTION_KEY}, tmp_path)

    assert (
        settings.encryption_key is not None and settings.encryption_key.key_id == EncryptionKey(ENCRYPTION_KEY).key_id
    )


def test_a_worker_signs_in_only_at_https_token_addresses_when_unset(tmp_path: Path):
    assert load_worker_settings({}, tmp_path).sign_in_allow_http is False


@pytest.mark.parametrize(("text", "allowed"), [("true", True), ("false", False)])
def test_a_worker_may_sign_in_at_plain_http_addresses_for_development(tmp_path: Path, text: str, allowed: bool):
    assert load_worker_settings({"FCON_SIGN_IN_ALLOW_HTTP": text}, tmp_path).sign_in_allow_http is allowed


def test_signing_in_over_http_set_to_other_than_true_or_false_is_a_settings_mistake(tmp_path: Path):
    with pytest.raises(SettingsError) as raised:
        load_worker_settings({"FCON_SIGN_IN_ALLOW_HTTP": "yes"}, tmp_path)

    assert raised.value.problem == problems.sign_in_allow_http_unknown("yes")


def test_a_connections_test_may_sign_in_at_plain_http_addresses_as_the_env_file_says(tmp_path: Path):
    (tmp_path / ".env").write_text("FCON_SIGN_IN_ALLOW_HTTP=true\n", encoding="utf-8")

    assert load_sign_in_allow_http({}, tmp_path) is True


# How a worker runs its hosts (host-isolation, decisions 2 and 6).


def test_a_worker_has_no_pool_of_host_users_and_its_hosts_default_limits_when_unset(tmp_path: Path):
    worker = load_worker_settings({}, tmp_path)

    assert (worker.host_users, worker.hosts_unisolated) == (None, False)
    assert worker.host_limits == HostLimits(memory_mb=4096, processes=256, open_files=1024)


def test_a_workers_pool_its_unisolated_switch_and_its_hosts_limits_are_read_from_their_settings(tmp_path: Path):
    worker = load_worker_settings(
        {
            "FCON_HOST_USERS": "8",
            "FCON_HOSTS_UNISOLATED": "on",
            "FCON_HOST_MEMORY_MB": "512",
            "FCON_HOST_PROCESSES": "32",
            "FCON_HOST_OPEN_FILES": "64",
        },
        tmp_path,
    )

    assert (worker.host_users, worker.hosts_unisolated) == (8, True)
    assert worker.host_limits == HostLimits(memory_mb=512, processes=32, open_files=64)


def test_running_hosts_unisolated_is_off_when_said_so(tmp_path: Path):
    assert not load_worker_settings({"FCON_HOSTS_UNISOLATED": "off"}, tmp_path).hosts_unisolated


def test_an_unisolated_switch_that_is_not_on_or_off_is_a_settings_mistake(tmp_path: Path):
    with pytest.raises(SettingsError) as raised:
        load_worker_settings({"FCON_HOSTS_UNISOLATED": "yes"}, tmp_path)

    assert raised.value.problem == problems.hosts_unisolated_unknown("yes")


@pytest.mark.parametrize(
    ("name", "default"), [("FCON_HOST_MEMORY_MB", 4096), ("FCON_HOST_PROCESSES", 256), ("FCON_HOST_OPEN_FILES", 1024)]
)
@pytest.mark.parametrize("text", ["0", "lots"], ids=["zero", "a-word"])
def test_a_hosts_limit_that_is_not_a_whole_number_from_1_is_a_settings_mistake(
    tmp_path: Path, name: str, default: int, text: str
):
    with pytest.raises(SettingsError) as raised:
        load_worker_settings({name: text}, tmp_path)

    assert raised.value.problem == problems.host_limit_not_a_number(name, text, default)
