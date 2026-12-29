"""The server command `fcon datasets refresh`: sync records by id, or force push them (sync-by-id, design decision 6).

`fcon datasets refresh <dataset> <id...>` asks the server `--env` names, through its API, to bring
those records over now; `--force` with `--reason`, and `--route` once per route (every route when
none is named), sends them again even when nothing changed. It then waits for the answers
(`wait_for_answers`), a line per id (`answer_line`), and gives the address of the sync's answers
page. The rules are the server's, at the operator role.
"""

import argparse
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any, TypedDict, cast
from urllib.parse import quote

from fcon_cli.api_client import call
from fcon_cli.environments import Environment
from fcon_cli.project.findings import Report, UsedWronglyError


def add_parser(commands: Any) -> argparse.ArgumentParser:
    """Adds `datasets` to the command line's subcommands, and gives its parser."""
    datasets = commands.add_parser(
        "datasets", help="refresh records of a dataset by their ids, or force push them (an operator)"
    )
    datasets.add_argument("action", choices=("refresh",), help="refresh: bring the records over now")
    datasets.add_argument("dataset", help="the dataset's full name, such as shop-orders.orders")
    datasets.add_argument("ids", nargs="+", metavar="id", help="the ids of the records, at most 100")
    datasets.add_argument("--force", action="store_true", help="send them to the routes again, even unchanged")
    datasets.add_argument(
        "--route", action="append", metavar="NAME", help="force push only to this route; may be given again"
    )
    datasets.add_argument("--reason", help="why, for the audit log (needed for a force push)")
    return cast(argparse.ArgumentParser, datasets)


def check(args: argparse.Namespace) -> None:
    """Raises `UsedWronglyError` for a route named without `--force`, before the environment is looked up."""
    if args.route and not args.force:
        routes = " ".join(f"--route {each}" for each in args.route)
        raise UsedWronglyError(
            "route-without-force",
            "fcon datasets refresh",
            "a route is named only for a force push",
            f"Run: fcon datasets refresh {args.dataset} {' '.join(args.ids)} --force {routes} --reason <why> "
            f"--env {args.env}",
        )


ASK_EVERY_S = 1.0
WAIT_AT_MOST_S = 120  # nothing waits forever: then the ids still waiting are named
DELETED = "not found; it was here before, so it's now deleted"


class RouteBody(TypedDict):
    """How far an id got on a route, as the API answers: its name, state, and when a paused route starts again."""

    route: str
    state: str
    until: str | None


class AnswerBody(TypedDict):
    """An id's answer as the API gives it."""

    id: str
    answer: str
    why: str | None
    routes: list[RouteBody]


def _waiting_on(route: RouteBody) -> str:
    """A route the id has not reached: `waiting on crm (paused until <time>)`, or `failed on crm`."""
    name = route["route"]
    if route["state"] == "failed":
        return f"failed on {name}"
    if route["state"] == "left_out":
        return f"not sent to {name} (the route holds it newer, or sent nothing of it)"
    if route["state"] == "held":
        return f"waiting on {name} (waits for approval)"
    if route["until"] is not None:
        until = datetime.fromisoformat(route["until"]).astimezone(UTC)
        return f"waiting on {name} (paused until {until:%Y-%m-%d %H:%M:%S} UTC)"
    return f"waiting on {name}"


def _routes(routes: list[RouteBody], sent_to: str) -> list[str]:
    """Where the id went: `<sent_to> warehouse, crm`, then each route it has not reached yet."""
    sent = [each["route"] for each in routes if each["state"] == "sent"]
    reached = [f"{sent_to} {', '.join(sent)}"] if sent else []
    return reached + [_waiting_on(each) for each in routes if each["state"] != "sent"]


def _with_routes(head: str, joiner: str, routes: list[str]) -> str:
    """The answer's words, then where the id went after `joiner`, if anywhere."""
    return f"{head}{joiner}{', '.join(routes)}" if routes else head


def answer_line(answer: dict[str, object]) -> str:
    """An id's answer as one line: `1001: changed and sent to warehouse, crm`."""
    found = cast(AnswerBody, answer)
    kind = found["answer"]
    if kind == "changed":
        said = _with_routes("changed", " and ", _routes(found["routes"], "sent to"))
    elif kind == "unchanged":
        said = _with_routes("no change", ", ", _routes(found["routes"], "sent again to"))
    elif kind == "set_aside":
        said = f"set aside: {found['why']}"
    else:
        said = {"deleted": DELETED, "not_found": "not found"}.get(kind, kind)
    return f"{found['id']}: {said}"


def _still_waiting(sync: dict[str, object]) -> list[str]:
    """The ids with no answer yet, or on a route that has not taken them yet."""
    answers = cast(list[AnswerBody], sync["answers"])
    return [
        each["id"]
        for each in answers
        if each["answer"] == "waiting" or any(route["state"] == "waiting" for route in each["routes"])
    ]


def wait_for_answers(
    env: Environment,
    dataset: str,
    sync_id: str,
    *,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> list[str]:
    """The lines of the sync's answers, one per id; asking each second, two minutes at most (design decision 6).

    Past the two minutes, a last line names the ids still waiting.
    """
    path = f"/api/v1/datasets/{quote(dataset, safe='')}/syncs/{quote(sync_id, safe='')}"
    deadline = clock() + WAIT_AT_MOST_S
    sync = call(env, "GET", path)
    while _still_waiting(sync) and clock() < deadline:
        sleep(ASK_EVERY_S)
        sync = call(env, "GET", path)
    lines = [answer_line(each) for each in cast(list[dict[str, object]], sync["answers"])]
    waiting = _still_waiting(sync)
    if waiting:
        lines.append(f"Still waiting after {WAIT_AT_MOST_S} s: {', '.join(waiting)}")
    return lines


def refresh(env: Environment, report: Report, args: argparse.Namespace) -> None:
    """`fcon datasets refresh`: starts the sync, says what each id came to, and gives its answers page's address."""
    asked: dict[str, object] = {"ids": args.ids, "force": args.force, "routes": args.route or [], "reason": args.reason}
    started = call(env, "POST", f"/api/v1/datasets/{quote(args.dataset, safe='')}/syncs", asked)
    report.data = {"sync": started}
    report.lines += wait_for_answers(env, args.dataset, str(started["id"]))
    report.closing = f"The answers are at {env.url.rstrip('/')}{started['url']}"
