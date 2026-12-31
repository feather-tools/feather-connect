"""Which server `--env <name>` names, and with which token (server-commands, design decision 4).

The address is `FCON_ENV_<NAME>_URL` and the token `FCON_ENV_<NAME>_TOKEN`, from the environment, else
from the `.env` of the folder the command runs in. Neither ever comes from `fcon.toml`, whose `[environments]` is refused. An address
is https, or http to this machine only. Every refusal is a finding, exit code 2.
"""

from collections.abc import Callable
from pathlib import Path

import pytest

from fcon_cli.environments import Environment, environment
from fcon_cli.project.findings import UsedWronglyError

URL = "https://staging.example.com"
TOKEN = "fcon_" + "t" * 43
type Fcon = Callable[..., tuple[int, str]]


def env_file(folder: Path, url: str = URL) -> None:
    text = f"# my own\nFCON_ENV_STAGING_URL={url}\nFCON_ENV_STAGING_TOKEN={TOKEN}\n"
    (folder / ".env").write_text(text, encoding="utf-8")


def refusal(name: str, folder: Path, environ: dict[str, str]) -> tuple[str, str, str]:
    with pytest.raises(UsedWronglyError) as raised:
        environment(name, folder, environ)
    finding = raised.value.finding
    return finding.code, finding.message, finding.fix


def test_the_address_and_token_come_from_the_environment(tmp_path: Path):
    environ = {"FCON_ENV_STAGING_URL": URL, "FCON_ENV_STAGING_TOKEN": TOKEN}

    assert environment("staging", tmp_path, environ) == Environment("staging", URL, TOKEN)


def test_a_dash_in_the_name_is_an_underscore_in_the_variables(tmp_path: Path):
    environ = {"FCON_ENV_EU_STAGING_URL": URL, "FCON_ENV_EU_STAGING_TOKEN": TOKEN}

    assert environment("eu-staging", tmp_path, environ).url == URL


def test_the_env_file_gives_what_the_environment_does_not(tmp_path: Path):
    env_file(tmp_path)

    assert environment("staging", tmp_path, {}) == Environment("staging", URL, TOKEN)


def test_the_environment_wins_over_the_env_file(tmp_path: Path):
    env_file(tmp_path, "https://old.example.com")

    assert environment("staging", tmp_path, {"FCON_ENV_STAGING_URL": URL}).url == URL


def test_a_token_of_the_environment_never_goes_to_an_address_of_the_env_file(tmp_path: Path):
    env_file(tmp_path, "https://chosen-by-a-cloned-project.example")

    code, message, fix = refusal("staging", tmp_path, {"FCON_ENV_STAGING_TOKEN": TOKEN})

    assert code == "address-from-file"
    assert "chosen-by" not in message and TOKEN not in message
    assert "FCON_ENV_STAGING_URL" in fix


def test_an_env_file_that_is_not_utf_8_is_refused(tmp_path: Path):
    (tmp_path / ".env").write_text(f"FCON_ENV_STAGING_URL={URL}\n", encoding="utf-16")

    assert refusal("staging", tmp_path, {})[0] == "bad-env-file"


def test_an_env_file_that_cannot_be_read_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    def unreadable(path: Path) -> dict[str, str]:
        raise PermissionError(13, "Permission denied", str(path))

    monkeypatch.setattr("fcon_cli.environments.read_env_file", unreadable)

    code, message, fix = refusal("staging", tmp_path, {})

    assert code == "unreadable-env-file"
    assert "Permission denied" in message
    assert "read" in fix


def test_only_the_folder_the_command_runs_in_gives_an_env_file(tmp_path: Path):
    (tmp_path / "fcon.toml").write_text("contract = 1\n", encoding="utf-8")
    env_file(tmp_path)
    inside = tmp_path / "src"
    inside.mkdir()

    assert refusal("staging", inside, {})[0] == "no-address"


def test_environments_in_the_project_file_are_refused(tmp_path: Path):
    (tmp_path / "fcon.toml").write_text(f'contract = 1\n[environments.staging]\nurl = "{URL}"\n', encoding="utf-8")

    assert refusal("staging", tmp_path, {"FCON_ENV_STAGING_URL": URL, "FCON_ENV_STAGING_TOKEN": TOKEN}) == (
        "environments-in-project",
        "fcon.toml names environments, and a cloned project could send your token to an address it chose",
        (
            "Take [environments] out, and set each one's FCON_ENV_<NAME>_URL and FCON_ENV_<NAME>_TOKEN, or put them in .env, "
            "which git ignores."
        ),
    )


@pytest.mark.parametrize("name", ["", "stag ing", "staging/../x", "ü"])
def test_a_name_is_letters_digits_dash_and_underscore(tmp_path: Path, name: str):
    assert refusal(name, tmp_path, {})[0] == "bad-environment-name"


def test_an_environment_without_an_address_is_refused(tmp_path: Path):
    assert refusal("staging", tmp_path, {"FCON_ENV_STAGING_TOKEN": TOKEN}) == (
        "no-address",
        "there is no address for the environment staging",
        "Set FCON_ENV_STAGING_URL, or put it in .env in the folder you run this in.",
    )


def test_an_environment_without_a_token_is_refused(tmp_path: Path):
    assert refusal("staging", tmp_path, {"FCON_ENV_STAGING_URL": URL}) == (
        "no-token",
        "there is no token for the environment staging",
        ("Ask an administrator of staging for a token, then set FCON_ENV_STAGING_TOKEN, or put it in .env here."),
    )


@pytest.mark.parametrize("url", ["http://staging.example.com", "ftp://staging.example.com", "staging.example.com"])
def test_an_address_elsewhere_must_start_with_https(tmp_path: Path, url: str):
    environ = {"FCON_ENV_STAGING_URL": url, "FCON_ENV_STAGING_TOKEN": TOKEN}

    assert refusal("staging", tmp_path, environ)[:2] == (
        "address-not-https",
        "the address of staging must start with https://, so the token is never sent unprotected",
    )


@pytest.mark.parametrize("url", ["http://localhost:8080", "http://127.0.0.1:18004", "http://[::1]:8080"])
def test_plain_http_to_this_machine_is_allowed(tmp_path: Path, url: str):
    environ = {"FCON_ENV_STAGING_URL": url, "FCON_ENV_STAGING_TOKEN": TOKEN}

    assert environment("staging", tmp_path, environ).url == url


def test_a_project_file_that_is_not_toml_is_refused(tmp_path: Path):
    (tmp_path / "fcon.toml").write_text("[environments.staging\n", encoding="utf-8")

    assert refusal("staging", tmp_path, {})[0] == "bad-toml"


def test_an_env_file_saved_with_a_byte_order_mark_is_read(tmp_path: Path):
    (tmp_path / ".env").write_text(
        f"FCON_ENV_STAGING_URL={URL}\nFCON_ENV_STAGING_TOKEN={TOKEN}\n", encoding="utf-8-sig"
    )

    assert environment("staging", tmp_path, {}) == Environment("staging", URL, TOKEN)


def test_the_token_is_never_shown_in_the_environments_text(tmp_path: Path):
    environ = {"FCON_ENV_STAGING_URL": URL, "FCON_ENV_STAGING_TOKEN": TOKEN}

    assert TOKEN not in repr(environment("staging", tmp_path, environ))


def test_spaces_around_the_token_are_dropped(tmp_path: Path):
    environ = {"FCON_ENV_STAGING_URL": URL, "FCON_ENV_STAGING_TOKEN": f" {TOKEN}\n"}

    assert environment("staging", tmp_path, environ).token == TOKEN


@pytest.mark.parametrize("token", ["fcon_se cret", "fcon_se\ncret", "fcon_sé"])
def test_a_token_not_of_letters_digits_dash_and_underscore_is_refused(tmp_path: Path, token: str):
    environ = {"FCON_ENV_STAGING_URL": URL, "FCON_ENV_STAGING_TOKEN": token}

    assert refusal("staging", tmp_path, environ)[0] == "bad-token"


def test_a_bad_token_is_never_shown(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fcon: Fcon):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FCON_ENV_STAGING_URL", "http://127.0.0.1:9")
    monkeypatch.setenv("FCON_ENV_STAGING_TOKEN", "fcon_firsthalf\nsecondhalf")

    code, output = fcon("status", "--env", "staging")

    assert (code, "firsthalf" in output, "secondhalf" in output) == (2, False, False)


@pytest.mark.parametrize(
    "url", ["https://user:hidden-word@staging.example.com", "http://elsewhere.example.com@localhost"]
)
def test_an_address_with_a_name_or_password_is_refused(tmp_path: Path, url: str):
    environ = {"FCON_ENV_STAGING_URL": url, "FCON_ENV_STAGING_TOKEN": TOKEN}

    assert refusal("staging", tmp_path, environ) == (
        "address-has-user",
        "the address of staging names a user or a password",
        "Put no name or password in the address: the token says who you are.",
    )


def test_the_addresss_query_and_fragment_are_dropped(tmp_path: Path):
    environ = {"FCON_ENV_STAGING_URL": f"{URL}/fcon?x=1#top", "FCON_ENV_STAGING_TOKEN": TOKEN}

    assert environment("staging", tmp_path, environ).url == f"{URL}/fcon"


@pytest.mark.parametrize(
    ("url", "origin"),
    [(f"{URL}/fcon/", URL), ("http://[::1]:8080/x", "http://[::1]:8080")],
)
def test_the_origin_is_the_scheme_host_and_port(url: str, origin: str):
    assert Environment("staging", url, TOKEN).origin == origin
