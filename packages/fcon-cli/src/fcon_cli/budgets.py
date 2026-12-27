"""The server command `fcon budgets`: list the budgets, set or clear their limits (call-budgets, design decision 2).

`fcon budgets` lists every budget the code names, an operator set or a take counted, with its
limits, reserved share and the calls used in each counted window now; `fcon budgets set <name>`
sets the limits given, keeping the others; `fcon budgets clear <name>` clears them all. It reaches
the server `--env` names through its API, as the other server commands do
(`fcon_cli.server_commands`); the rules are the server's, at the operator role for a change.
"""

import argparse
import io
from typing import Any, cast
from urllib.parse import quote

from fcon_cli.api_client import call
from fcon_cli.environments import Environment
from fcon_cli.project.findings import Report, UsedWronglyError
from fcon_cli.table import print_table

type Json = dict[str, Any]

LIMITS = (("per_second", "a second"), ("per_minute", "a minute"), ("per_hour", "an hour"), ("per_day", "a day"))
USED = {"second": "this second", "minute": "this minute", "hour": "this hour", "day": "today"}
MOST_RESERVED = 90


def _calls(text: str) -> int:
    """A limit: a whole number of calls from 1 up; argparse refuses anything else."""
    if not text.isascii() or not text.isdigit() or int(text) < 1:
        raise argparse.ArgumentTypeError(f"not a whole number of calls from 1 up: {text}")
    return int(text)


def _percent(text: str) -> int:
    """The reserved share: a whole percent from 0 to 90; argparse refuses anything else."""
    if not text.isascii() or not text.isdigit() or int(text) > MOST_RESERVED:
        raise argparse.ArgumentTypeError(f"not a whole percent from 0 to {MOST_RESERVED}: {text}")
    return int(text)


def add_parser(commands: Any) -> argparse.ArgumentParser:
    """Adds `budgets` to the command line's subcommands, and gives its parser."""
    budgets = commands.add_parser(
        "budgets", help="list the budgets with their limits and calls used, or set or clear one's limits (an operator)"
    )
    budgets.add_argument("action", nargs="?", choices=("set", "clear"), help="set or clear the budget's limits")
    budgets.add_argument("name", nargs="?", help="the budget's name, as the code names it")
    for option, per in (("--per-second", "a second"), ("--per-minute", "a minute"), ("--per-hour", "an hour")):
        budgets.add_argument(option, type=_calls, metavar="N", help=f"at most N calls {per}")
    budgets.add_argument("--per-day", type=_calls, metavar="N", help="at most N calls a day (UTC)")
    budgets.add_argument(
        "--reserved", type=_percent, metavar="P", help="the percent of each limit kept for high priority, 0 to 90"
    )
    budgets.add_argument("--reason", help="why, for the audit log (needed in a protected environment)")
    return cast(argparse.ArgumentParser, budgets)


def _given(args: argparse.Namespace) -> dict[str, object]:
    """The limits the command gives, by the API's names."""
    given = {column: getattr(args, column) for column, _ in LIMITS} | {"reserved_percent": args.reserved}
    return {column: value for column, value in given.items() if value is not None}


def _limits(budget: Json) -> str:
    """A budget's limits as words: "10 a second, 100 a day", or "none"."""
    said = [f"{budget[column]} {per}" for column, per in LIMITS if budget[column] is not None]
    return ", ".join(said) or "none"


def _used(budget: Json) -> str:
    """The calls used in each counted window now: "3 this second, 40 today"."""
    windows = cast(list[Json], budget["windows"])
    return ", ".join(f"{window['used']} {USED[window['length']]}" for window in windows) or "0 today"


def _said(budget: Json) -> str:
    """A budget after a change, in one line: "budget shop-api: 100 a day, 30% reserved for high priority."."""
    limits = _limits(budget)
    if limits == "none":
        return f"budget {budget['name']}: no limit."
    return f"budget {budget['name']}: {limits}, {budget['reserved_percent']}% reserved for high priority."


def _incomplete(env: str, action: str, message: str) -> UsedWronglyError:
    """The finding for a change missing its name or limits."""
    return UsedWronglyError(
        "budget-change-incomplete",
        f"fcon budgets {action}",
        message,
        f"Run: fcon budgets {action} <name>"
        + (" --per-day <calls>" if action == "set" else "")
        + f" --env {env}"
        + (" (or --per-second, --per-minute, --per-hour, --reserved)" if action == "set" else ""),
    )


def check(args: argparse.Namespace) -> None:
    """Raises `UsedWronglyError` for limits given to anything but a set, or a change missing its name or limits.

    Checked before the environment is looked up, so a command used wrongly says so first.
    """
    env = args.env
    if args.action != "set" and _given(args):
        raise UsedWronglyError(
            "limits-without-set",
            "fcon budgets",
            "limits are given only to a set",
            f"Run: fcon budgets set <name> --per-day <calls> --env {env}",
        )
    if args.action == "set" and (not args.name or not _given(args)):
        raise _incomplete(env, "set", "a set needs the budget's name and at least one limit")
    if args.action == "clear" and not args.name:
        raise _incomplete(env, "clear", "a clear needs the budget's name")


def budgets(env: Environment, report: Report, args: argparse.Namespace) -> None:
    """`fcon budgets`: the budgets as a table; with `set` or `clear`, the budget changed, in one line.

    The arguments are checked already (`check`).
    """
    if args.action is None:
        listed = cast(list[Json], call(env, "GET", "/api/v1/budgets").get("budgets", []))
        report.data = {"budgets": listed}
        rows = [(b["name"], _limits(b), f"{b['reserved_percent']}%", _used(b)) for b in listed]
        out = io.StringIO()
        print_table([("BUDGET", "LIMITS", "RESERVED", "USED"), *rows], out)
        report.lines += out.getvalue().splitlines() if rows else []
        report.closing = None if rows else "no budgets: no code names one, and no operator set one."
        return
    path = f"/api/v1/budgets/{quote(args.name, safe='')}"
    if args.action == "set":
        changed = call(env, "POST", path, {**_given(args), "reason": args.reason})
    else:
        changed = call(env, "POST", f"{path}/clear", {"reason": args.reason})
    report.data = {"budget": changed}
    report.closing = _said(changed)
