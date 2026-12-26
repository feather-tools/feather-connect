"""The environments a server command reaches: names, addresses and tokens, all local (server-commands, design decision 4).

`--env <name>` names one: the address is `FCON_ENV_<NAME>_URL`, else `url` under
`[environments.<name>]` in `fcon.local.toml`; the token is `FCON_ENV_<NAME>_TOKEN`, else `token`
there (the name upper-cased, `-` as `_`). Neither ever comes from `fcon.toml`: a checked-in address
paired with a developer's own token could send that token to a host a cloned project names, so
an `[environments]` table there is refused. An address must be https, except to this machine,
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
from fcon_cli.project.layout import LOCAL_FILE, PROJECT_FILE, Table, as_table, find_root, load_toml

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


def _toml(path: Path) -> Table:
    """The TOML file at `path` as a table, {} when there is none; raises `UsedWronglyError` when it is not TOML."""
    if not path.is_file():
        return {}
    try:
        return load_toml(path)
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as err:
        raise UsedWronglyError(
            "bad-toml", path.name, f"{path.name} cannot be read as TOML: {err}", "Correct it: TOML in UTF-8 (toml.io)."
        ) from None


def _local_table(name: str, start: Path) -> Table:
    """`[environments.<name>]` of the local file, the project's when `start` is in one; refuses one in `fcon.toml`."""
    root = find_root(start)
    if root is not None and "environments" in _toml(root / PROJECT_FILE):
        raise UsedWronglyError(
            "environments-in-project",
            PROJECT_FILE,
            f"{PROJECT_FILE} names environments, and a cloned project could send your token to an address it chose",
            f"Move [environments] to {LOCAL_FILE}, which git ignores.",
        )
    local = _toml((root or start) / LOCAL_FILE)
    return as_table(as_table(local.get("environments")).get(name))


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


def environment(name: str, start: Path, environ: Mapping[str, str]) -> Environment:
    """The environment `name`, from `environ` over the local file of the project found from `start`.

    Raises `UsedWronglyError` for a name not of letters, digits, `-` and `_`, `[environments]` in
    `fcon.toml`, a local file that is not TOML, no address or no token, a token (spaces around it
    dropped) not of letters, digits, `-` and `_`, and an address that is not https, or http to
    this machine.
    """
    if not NAME.fullmatch(name) or not name.isascii():
        raise UsedWronglyError(
            "bad-environment-name",
            f"--env {name}",
            f"{name!r} cannot name an environment",
            "Name it with letters, digits, - and _, such as staging.",
        )
    local = _local_table(name, start)
    where = f"under [environments.{name}] in {LOCAL_FILE}"
    url = environ.get(_variable(name, "URL")) or str(local.get("url", ""))
    if not url:
        raise UsedWronglyError(
            "no-address",
            f"environment {name}",
            f"there is no address for the environment {name}",
            f"Set {_variable(name, 'URL')}, or url {where}.",
        )
    token = (environ.get(_variable(name, "TOKEN")) or str(local.get("token", ""))).strip()
    if not token:
        raise UsedWronglyError(
            "no-token",
            f"environment {name}",
            f"there is no token for the environment {name}",
            f"Ask an administrator of {name} for a token, then set {_variable(name, 'TOKEN')}, or token {where}.",
        )
    if not TOKEN.fullmatch(token) or not token.isascii():
        raise UsedWronglyError(  # never with the token itself: it is a secret, however mangled
            "bad-token",
            f"environment {name}",
            f"the token for the environment {name} is not a token: it has a character other than letters, digits, - and _",
            f"Copy the token again, whole and alone, into {_variable(name, 'TOKEN')}, or token {where}.",
        )
    return Environment(name, _checked_url(name, url), token)
