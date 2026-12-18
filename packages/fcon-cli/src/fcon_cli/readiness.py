"""The `fcon readiness` commands (events-and-readiness, design decision 8): a flow's periods, and closing one (R8.4).

`fcon readiness <flow> [--json]` prints the newest periods of a flow that waits for its data, with
their state and what each waits for; `fcon readiness close <flow> <period start> [--split <value>]
--reason <why>` closes one, so its data counts as read through. Both act as `system:cli` in the
request's tenant through `fcon_server.events.periods`; the close's audit record carries the reason.
Every refusal is a problem through the error helper.
"""

import json
from collections.abc import Generator
from contextlib import contextmanager
from typing import TextIO

from fcon_cli import problems
from fcon_cli.problems import ProblemError
from fcon_cli.services import cli_caller, open_store
from fcon_cli.settings import DatabaseSettings
from fcon_cli.table import print_table
from fcon_server.events.periods import (
    NoSuchFlowError,
    NotAPeriodStartError,
    NotWaitingError,
    PeriodShown,
    close_period,
    flow_periods,
)

HEADINGS = ("PERIOD", "SPLIT", "STATE", "CLOSED", "FIRING", "WAITING FOR")


@contextmanager
def _refusals(name: str) -> Generator[None]:
    """Turn the periods service's refusals for the flow `name` into problems."""
    try:
        yield
    except NoSuchFlowError:
        raise ProblemError(problems.no_such_entry(name)) from None
    except NotWaitingError:
        raise ProblemError(problems.flow_not_waiting(name)) from None
    except NotAPeriodStartError as err:
        raise ProblemError(problems.not_a_period(str(err))) from None


def _as_json(period: PeriodShown) -> dict[str, object]:
    """A period as `--json` prints it."""
    return {
        "starts_at": period.starts_at.isoformat(),
        "split": period.split_value,
        "state": period.state,
        "closed": period.is_closed,
        "waiting_for": period.waiting_for,
        "firing": period.firing,
    }


def show(settings: DatabaseSettings, name: str, out: TextIO, *, as_json: bool) -> None:
    """Print on `out` the newest periods of the flow `name`, as a table or JSON."""
    with _refusals(name):
        periods = flow_periods(open_store(settings), cli_caller().context, name)
    if as_json:
        print(json.dumps({"periods": [_as_json(period) for period in periods]}), file=out)
        return
    if not periods:
        print(f"no periods of {name} yet.", file=out)
        return
    rows = [
        (
            period.starts_at.isoformat(),
            period.split_value,
            period.state,
            "yes" if period.is_closed else "no",
            str(period.firing),
            ", ".join(period.waiting_for),
        )
        for period in periods
    ]
    print_table([HEADINGS, *rows], out)


def close(settings: DatabaseSettings, period: tuple[str, str, str | None], reason: str | None, out: TextIO) -> None:
    """Close the period `period` (the flow's name, its start, its split value or None), saying why; say so on `out`."""
    name, starts, split = period
    if not reason:
        raise ProblemError(problems.needs_a_reason("closing a period needs a reason"))
    with _refusals(name):
        closed = close_period(open_store(settings), cli_caller(reason).context, name, starts, split)
    named = f"the period {starts} of {name}" + ("" if split is None else f" for split value {split}")
    print(f"closed {named}." if closed else f"{named} is closed already.", file=out)
