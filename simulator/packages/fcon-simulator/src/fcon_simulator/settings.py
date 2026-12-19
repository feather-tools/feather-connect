"""The simulator's settings, from environment variables only (design decision 8, convention 1).

`FCON_SIMULATOR_HOST`, `_PORT`, `_SYSTEMS` (a comma list; every installed system when unset),
`_SEED`, `_ALLOWED_HOSTS` (a comma list of the host names it answers at besides this machine's
and its own host) and `_DATABASE` (the SQLite file its state is kept in, design decision 3), and
`FCON_ENVIRONMENT`, the product's own setting, for the refusal to run in production (design
decision 7). A setting that cannot be used is a `SettingsError` that says what is wrong
and what to do, the way the product's error helper does, without depending on it.
"""

from collections.abc import Mapping
from dataclasses import dataclass

from fcon_simulator.entries import whole_number
from fcon_simulator.problems import Problem
from fcon_simulator.state import DEFAULT_SEED

DEFAULT_HOST = "127.0.0.1"  # this machine only, unless a test environment says otherwise
DEFAULT_PORT = 8131  # 8000 + the issue's number, clear of the product's 8080 and 8030
DEFAULT_DATABASE = "fcon-simulator.sqlite3"  # the state file, in the folder the simulator starts in
ENVIRONMENT = "FCON_ENVIRONMENT"


class SettingsError(Problem):
    """A setting the simulator cannot start with: what is wrong, and what to do."""


@dataclass(frozen=True)
class Settings:
    """Where the simulator listens, which systems run (None: every installed one), and their seed.

    `allowed_hosts` are the host names it answers at besides this machine's and `host`;
    `database` is the SQLite file the systems' state is kept in (`:memory:` keeps nothing).
    """

    host: str = DEFAULT_HOST
    port: int = DEFAULT_PORT
    systems: tuple[str, ...] | None = None
    seed: int = DEFAULT_SEED
    allowed_hosts: tuple[str, ...] = ()
    database: str = DEFAULT_DATABASE


def read_settings(environ: Mapping[str, str]) -> Settings:
    """The settings `environ` gives; refuses production settings before anything else."""
    if environ.get(ENVIRONMENT, "").strip().lower() == "production":
        raise SettingsError(
            f"The simulator never runs in production ({ENVIRONMENT} is production).",
            f"Run it only in development and test environments: unset {ENVIRONMENT} or set it to development or test.",
        )
    return Settings(
        host=environ.get("FCON_SIMULATOR_HOST", "").strip() or DEFAULT_HOST,
        port=_port(environ.get("FCON_SIMULATOR_PORT", "").strip()),
        systems=_names(environ.get("FCON_SIMULATOR_SYSTEMS", "")),
        seed=_seed(environ.get("FCON_SIMULATOR_SEED", "").strip()),
        allowed_hosts=_names(environ.get("FCON_SIMULATOR_ALLOWED_HOSTS", "").lower()) or (),
        database=environ.get("FCON_SIMULATOR_DATABASE", "").strip() or DEFAULT_DATABASE,
    )


def _port(text: str) -> int:
    """The port FCON_SIMULATOR_PORT names, else the default."""
    if not text:
        return DEFAULT_PORT
    port = whole_number(text)
    if port is None or not 1 <= port <= 65535:
        raise SettingsError(
            f"FCON_SIMULATOR_PORT is {text!r}, not a port number.", "Set it to a port from 1 to 65535, or unset it."
        )
    return port


def _names(text: str) -> tuple[str, ...] | None:
    """The names a comma list such as FCON_SIMULATOR_SYSTEMS gives, or None when it gives none."""
    names = tuple(name.strip() for name in text.split(",") if name.strip())
    return names or None


def _seed(text: str) -> int:
    """The seed FCON_SIMULATOR_SEED gives, else the default."""
    if not text:
        return DEFAULT_SEED
    seed = whole_number(text)
    if seed is None or seed < 0:
        raise SettingsError(
            f"FCON_SIMULATOR_SEED is {text!r}, not a whole number.",
            f"Set it to a whole number such as {DEFAULT_SEED}, or unset it.",
        )
    return seed
