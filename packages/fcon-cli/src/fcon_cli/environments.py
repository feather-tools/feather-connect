"""The environments a server command reaches: names, addresses and tokens, all local (server-commands, design decision 4; ADR 0065).

`--env <name>` names one: the address is `FCON_ENV_<NAME>_URL` and the token `FCON_ENV_<NAME>_TOKEN`
(the name upper-cased, `-` as `_`), each from the environment, else from the `.env` file of the
folder the command runs in, which git ignores. A token of the environment never goes to an address of the
file: a cloned project may carry a `.env` of its own. Neither ever comes from `fcon.toml`: a checked-in
address paired with a developer's own token could send that token to a host a cloned project names,
so an `[environments]` table there is refused. An address must be https, except to this machine,
and name no user or password; its query and fragment are dropped, and messages say only its
origin. Every refusal is a `UsedWronglyError`, before anything is sent.
"""

import re
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from fcon_cli.project.findings import UsedWronglyError
from fcon_cli.project.layout import PROJECT_FILE, find_root, load_toml
from fcon_cli.settings import ENV_FILE, read_env_file

NAME = re.compile(r"[A-Za-z0-9_-]+")
TOKEN = re.compile(r"[A-Za-z0-9_-]+")  # a token's characters (fcon_server.users.tokens), so none breaks a header
THIS_MACHINE = frozenset({"localhost", "127.0.0.1", "::1"})  # the only hosts plain http may reach


@dataclass(frozen=True)
class Environment:
    """A server the command line reaches: the name the user gives it, its address, and the token it sends."""

    name: str
    url: str
    token: str = field(repr=False)

    @property
    def origin(self) -> str:
        """The address as messages say it: scheme://host[:port], never a path."""
        parts = urlsplit(self.url)
        return f"{parts.scheme}://{parts.netloc}"


def _variable(name: str, what: str) -> str:
    """The environment variable of an environment's address or token: FCON_ENV_EU_STAGING_URL."""
    return f"FCON_ENV_{name.upper().replace('-', '_')}_{what}"


def _refuse_checked_in(start: Path) -> None:
    """Raises `UsedWronglyError` when the `fcon.toml` of the project found from `start` names environments, or is not TOML."""
    root = find_root(start)
    if root is None:
        return
    try:
        project_file = load_toml(root / PROJECT_FILE)
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as err:
        raise UsedWronglyError(
            "bad-toml",
            PROJECT_FILE,
            f"{PROJECT_FILE} cannot be read as TOML: {err}",
            "Correct it: TOML in UTF-8 (toml.io).",
        ) from None
    if "environments" in project_file:
        raise UsedWronglyError(
            "environments-in-project",
            PROJECT_FILE,
            f"{PROJECT_FILE} names environments, and a cloned project could send your token to an address it chose",
            f"Take [environments] out, and set each one's FCON_ENV_<NAME>_URL and FCON_ENV_<NAME>_TOKEN, or put them in "
            f"{ENV_FILE}, which git ignores.",
        )


def _checked_url(name: str, url: str) -> str:
    """The address without its query or fragment, once it is https, or http to this machine, with no user in it.

    Raises `UsedWronglyError` otherwise, never saying the address: a password in it is a secret.
    """
    parts = urlsplit(url)
    if parts.username is not None or parts.password is not None:
        raise UsedWronglyError(
            "address-has-user",
            f"environment {name}",
            f"the address of {name} names a user or a password",
            "Put no name or password in the address: the token says who you are.",
        )
    if (parts.scheme == "https" and parts.hostname) or (parts.scheme == "http" and parts.hostname in THIS_MACHINE):
        return parts._replace(query="", fragment="").geturl()
    raise UsedWronglyError(
        "address-not-https",
        f"environment {name}",
        f"the address of {name} must start with https://, so the token is never sent unprotected",
        "Give its https:// address; plain http works only to this machine (localhost, 127.0.0.1, ::1).",
    )


def _env_file(path: Path) -> dict[str, str]:
    """The lines of the `.env` file at `path`; raises `UsedWronglyError` when it is not UTF-8 or can't be read."""
    try:
        return read_env_file(path)
    except UnicodeDecodeError:
        raise UsedWronglyError(
            "bad-env-file",
            ENV_FILE,
            f"{ENV_FILE} is not UTF-8 text",
            "Save it again as UTF-8: Windows PowerShell's > writes another form.",
        ) from None
    except OSError as err:
        raise UsedWronglyError(
            "unreadable-env-file",
            ENV_FILE,
            f"{ENV_FILE} could not be read: {err.strerror or err}",
            f"Let your user read {path}, or close what holds it open.",
        ) from None


def environment(name: str, start: Path, environ: Mapping[str, str]) -> Environment:
    """The environment `name`, from `environ` over the `.env` file of the folder `start`.

    Raises `UsedWronglyError` for a name not of letters, digits, `-` and `_`, `[environments]` in
    the project's `fcon.toml`, a `.env` that is not UTF-8 or can't be read, no address or no token, a token of the
    environment for an address of the file, a token (spaces around it dropped) not of letters, digits, `-` and `_`, and an address that is not https, or http to
    this machine.
    """
    if not NAME.fullmatch(name) or not name.isascii():
        raise UsedWronglyError(
            "bad-environment-name",
            f"--env {name}",
            f"{name!r} cannot name an environment",
            "Name it with letters, digits, - and _, such as staging.",
        )
    _refuse_checked_in(start)
    url_variable, token_variable = _variable(name, "URL"), _variable(name, "TOKEN")
    own = _env_file(start / ENV_FILE)
    url = environ.get(url_variable) or own.get(url_variable, "")
    if not url:
        raise UsedWronglyError(
            "no-address",
            f"environment {name}",
            f"there is no address for the environment {name}",
            f"Set {url_variable}, or put it in {ENV_FILE} in the folder you run this in.",
        )
    token = (environ.get(token_variable) or own.get(token_variable, "")).strip()
    if not token:
        raise UsedWronglyError(
            "no-token",
            f"environment {name}",
            f"there is no token for the environment {name}",
            f"Ask an administrator of {name} for a token, then set {token_variable}, or put it in {ENV_FILE} here.",
        )
    if environ.get(token_variable) and not environ.get(url_variable):
        raise UsedWronglyError(
            "address-from-file",
            f"environment {name}",
            f"the address of {name} is from {ENV_FILE} here, but the token is not, and a cloned project could send your "
            "token to an address it chose",
            f"Set {url_variable} too, or put both in {ENV_FILE}.",
        )
    if not TOKEN.fullmatch(token) or not token.isascii():
        raise UsedWronglyError(  # never with the token itself: it is a secret, however mangled
            "bad-token",
            f"environment {name}",
            f"the token for the environment {name} is not a token: it has a character other than letters, digits, - and _",
            f"Copy the token again, whole, alone and without quotes, into {token_variable}.",
        )
    return Environment(name, _checked_url(name, url), token)
