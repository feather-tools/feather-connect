"""What the in-memory engine hands a connector's call (`ctx`), and `Killed`, the crash a test injects.

`RunContext` is the engine's `fcon_sdk.Context`: the connector's settings in force, a logger named
for the dataset or route, the run's clock, `cancelled` (always false: the engine has no cancel
flag, #49 round 3), `lookup(name)`, which reads the other datasets' records the test gave the
run, as they were when it started (design decision 5), and the shared web client `http`, which
makes signed-in calls when the connector is given a sign-in. A connector bound from a package
that signs in is never given the sign-in's fields but its base address, whatever the
run's values and secrets hold: the command line signs in for it (oauth2-tokens, design decisions
6 and 10). `Killed` stands for a host crash inside one process (design decision 5): a
`BaseException`, so a connector's own `except Exception` cannot swallow it.
"""

import logging
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Self, cast

from fcon_sdk.boundary.signing_in import TaskSignIn
from fcon_sdk.boundary.web import WebClient
from fcon_sdk.changes import Record
from fcon_sdk.connectors import Destination, Lookup, Source
from fcon_sdk.engine.clock import ControlledClock
from fcon_sdk.settings import Secret, Settings


class Killed(BaseException):
    """A crash of the process running a connector: the attempt has no outcome and spends no try."""


type Datasets = Mapping[str, Mapping[str, Record]]  # other datasets' records: dataset name -> key -> record


class MemoryLookup:
    """One dataset's records by key, from the copy the run took when it started."""

    def __init__(self, records: Mapping[str, Record]) -> None:
        self._records = records

    def get(self, key: str) -> Record | None:
        """The record of `key`, or None when the dataset has none."""
        return self._records.get(key)

    def get_many(self, keys: Sequence[str]) -> dict[str, Record | None]:
        """The records of `keys`, None for each the dataset has none of."""
        return {key: self._records.get(key) for key in keys}


class RunContext:
    """The `ctx` of one connector in one run: its settings, its logger, the clock, never cancelled, its lookups, its web client.

    `sign_in`, for a connector whose connection signs in, lets the web client make signed-in calls.
    """

    def __init__(
        self, settings: Settings | None, log: logging.Logger, clock: ControlledClock, sign_in: TaskSignIn | None = None
    ) -> None:
        self.settings = settings
        self.log = log
        self.cancelled = False
        self.http = WebClient(sign_in)
        self._clock = clock
        self._datasets: Datasets = {}

    def clock(self) -> datetime:
        """The run's time now, in UTC."""
        return self._clock.now()

    def looking_up(self, datasets: Datasets) -> Self:
        """This context, set to answer its lookups from `datasets`: the run's copy, taken when it started (`pinned`)."""
        self._datasets = datasets
        return self

    def lookup(self, name: str) -> Lookup:
        """The dataset `name`'s records by key, as they were when the run started.

        Raises `KeyError`, a programming error of the transform, naming a dataset the run was not given.
        """
        if name not in self._datasets:
            raise KeyError(f"no dataset {name} to look up; give its records to the run: lookups={{{name!r}: ...}}")
        return MemoryLookup(self._datasets[name])


def pinned(datasets: Datasets) -> Datasets:
    """A copy of the datasets' records, so a change to what the test gave the run is not seen by its lookups."""
    return {name: {key: dict(record) for key, record in records.items()} for name, records in datasets.items()}


def _worker_only(connector: Source | Destination) -> frozenset[str]:
    """The fields of the connector's connection its package's sign-in keeps from it; none for one that signs in no way."""
    binding = connector.binding
    sign_in = None if binding is None else binding.package.sign_in
    return frozenset() if sign_in is None else sign_in.worker_only()


def settings_for(
    connector: Source | Destination, values: Mapping[str, object], secrets: Mapping[str, str]
) -> Settings | None:
    """The connector's settings in force: its settings class resolved with `values` as the environment's and `secrets`.

    The fields its package's sign-in keeps from it are left out, whatever `values` and `secrets`
    hold. None when the connector declares no settings. Raises `FlowCodeError` from the resolving.
    """
    settings_class = connector.settings
    if settings_class is None:
        return None
    kept = _worker_only(connector)
    kept_secrets = {
        cast(Secret, each.default).name
        for each in settings_class.setting_fields
        if each.name in kept and each.kind == "secret"
    }
    return settings_class.resolve(
        environment={field: value for field, value in values.items() if field not in kept},
        secrets={secret: value for secret, value in secrets.items() if secret not in kept_secrets},
        worker_only=kept,
    ).values


def context_for(  # noqa: PLR0913  # the connector and its name, the clock, the run's values and secrets, its sign-in
    connector: Source | Destination,
    name: str,
    clock: ControlledClock,
    values: Mapping[str, Mapping[str, object]],
    secrets: Mapping[str, str],
    sign_in: TaskSignIn | None = None,
) -> RunContext:
    """The context of a dataset's source or a route's destination, by its name, with its sign-in if it has one.

    Its settings are `settings_for` the connector with `values[name]` and `secrets`. Raises
    `FlowCodeError` from the resolving.
    """
    settings = settings_for(connector, values.get(name, {}), secrets)
    return RunContext(settings, logging.getLogger(f"fcon.flow.{name}"), clock, sign_in)
