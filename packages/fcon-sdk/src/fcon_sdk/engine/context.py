"""What the in-memory engine hands a connector's call (`ctx`), and `Killed`, the crash a test injects.

`RunContext` is the engine's `fcon_sdk.Context`: the connector's settings in force, a logger named
for the dataset or route, the run's clock, `cancelled` (always false: the engine has no cancel
flag, #49 round 3), and `lookup(name)`, which reads the other datasets' records the test gave the
run, as they were when it started (design decision 5). `Killed` stands for a host crash inside one process (design decision 5): a
`BaseException`, so a connector's own `except Exception` cannot swallow it.
"""

import logging
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Self

from fcon_sdk.changes import Record
from fcon_sdk.connectors import Destination, Lookup, Source
from fcon_sdk.engine.clock import ControlledClock
from fcon_sdk.settings import Settings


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
    """The `ctx` of one connector in one run: its settings, its logger, the clock, never cancelled, and its lookups."""

    def __init__(self, settings: Settings | None, log: logging.Logger, clock: ControlledClock) -> None:
        self.settings = settings
        self.log = log
        self.cancelled = False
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


def context_for(
    connector: Source | Destination,
    name: str,
    clock: ControlledClock,
    values: Mapping[str, Mapping[str, object]],
    secrets: Mapping[str, str],
) -> RunContext:
    """The context of a dataset's source or a route's destination, by its name.

    Its settings are the connector's settings class resolved with `values[name]` as the project's
    layer and `secrets`; None when the connector declares no settings. Raises `FlowCodeError` from
    the resolving.
    """
    settings = None
    if connector.settings is not None:
        settings = connector.settings.resolve(project=values.get(name, {}), secrets=secrets).values
    return RunContext(settings, logging.getLogger(f"fcon.flow.{name}"), clock)
