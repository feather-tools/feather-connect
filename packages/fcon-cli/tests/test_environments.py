"""Which server `--env <name>` names, and with which token (server-commands, design decision 4).

The address is `FCON_ENV_<NAME>_URL`, else `[environments.<name>] url` in `fcon.local.toml`; the
token likewise. Neither ever comes from `fcon.toml`, whose `[environments]` is refused. An address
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


def local_file(folder: Path, text: str) -> None:
    (folder / "fcon.local.toml").write_text(text, encoding="utf-8")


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


def test_the_local_file_gives_what_the_environment_does_not(tmp_path: Path):
    local_file(tmp_path, f'[environments.staging]\nurl = "{URL}"\ntoken = "{TOKEN}"\n')

    assert environment("staging", tmp_path, {}) == Environment("staging", URL, TOKEN)


def test_the_environment_wins_over_the_local_file(tmp_path: Path):
    local_file(tmp_path, f'[environments.staging]\nurl = "https://old.example.com"\ntoken = "{TOKEN}"\n')

    assert environment("staging", tmp_path, {"FCON_ENV_STAGING_URL": URL}).url == URL


def test_the_projects_local_file_is_found_from_a_folder_inside_it(tmp_path: Path):
    (tmp_path / "fcon.toml").write_text("contract = 1\n", encoding="utf-8")
    local_file(tmp_path, f'[environments.staging]\nurl = "{URL}"\ntoken = "{TOKEN}"\n')
    inside = tmp_path / "src"
    inside.mkdir()

    assert environment("staging", inside, {}).url == URL


def test_environments_in_the_project_file_are_refused(tmp_path: Path):
    (tmp_path / "fcon.toml").write_text(f'contract = 1\n[environments.staging]\nurl = "{URL}"\n', encoding="utf-8")

    assert refusal("staging", tmp_path, {"FCON_ENV_STAGING_URL": URL, "FCON_ENV_STAGING_TOKEN": TOKEN}) == (
        "environments-in-project",
        "fcon.toml names environments, and a cloned project could send your token to an address it chose",
        "Move [environments] to fcon.local.toml, which git ignores.",
    )


@pytest.mark.parametrize("name", ["", "stag ing", "staging/../x", "ü"])
def test_a_name_is_letters_digits_dash_and_underscore(tmp_path: Path, name: str):
    assert refusal(name, tmp_path, {})[0] == "bad-environment-name"


def test_an_environment_without_an_address_is_refused(tmp_path: Path):
    assert refusal("staging", tmp_path, {"FCON_ENV_STAGING_TOKEN": TOKEN}) == (
        "no-address",
        "there is no address for the environment staging",
        "Set FCON_ENV_STAGING_URL, or url under [environments.staging] in fcon.local.toml.",
    )


def test_an_environment_without_a_token_is_refused(tmp_path: Path):
    assert refusal("staging", tmp_path, {"FCON_ENV_STAGING_URL": URL}) == (
        "no-token",
        "there is no token for the environment staging",
        (
            "Ask an administrator of staging for a token, then set FCON_ENV_STAGING_TOKEN, "
            "or token under [environments.staging] in fcon.local.toml."
        ),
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


def test_a_local_file_that_is_not_toml_is_refused(tmp_path: Path):
    local_file(tmp_path, "[environments.staging\n")

    assert refusal("staging", tmp_path, {})[0] == "bad-toml"


def test_a_local_file_saved_with_a_byte_order_mark_is_read(tmp_path: Path):
    text = f'[environments.staging]\nurl = "{URL}"\ntoken = "{TOKEN}"\n'
    (tmp_path / "fcon.local.toml").write_text(text, encoding="utf-8-sig")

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
