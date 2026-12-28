"""The server command `fcon datasets refresh`: sync records by id, or force push them (sync-by-id, design decision 6).

`fcon datasets refresh <dataset> <id...>` asks the server `--env` names, through its API, to bring
those records over now; `--force` with `--reason`, and `--route` once per route (every route when
none is named), sends them again even when nothing changed. It then waits for the answers
(`wait_for_answers`) and gives the address of the sync's answers page. The rules are the server's,
at the operator role.
"""

import argparse
from typing import Any, cast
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


def wait_for_answers(env: Environment, dataset: str, sync_id: str) -> list[str]:
    """The lines of the sync's answers, one per id; asking each second, two minutes at most (design decision 6).

    None yet: the answers' API comes with `fcon_server.syncing.answers`, and this asks it then.
    """
    del env, dataset, sync_id
    return []


def refresh(env: Environment, report: Report, args: argparse.Namespace) -> None:
    """`fcon datasets refresh`: starts the sync, says what each id came to, and gives its answers page's address."""
    asked: dict[str, object] = {"ids": args.ids, "force": args.force, "routes": args.route or [], "reason": args.reason}
    started = call(env, "POST", f"/api/v1/datasets/{quote(args.dataset, safe='')}/syncs", asked)
    report.data = {"sync": started}
    report.lines += wait_for_answers(env, args.dataset, str(started["id"]))
    report.closing = f"The answers are at {env.url.rstrip('/')}{started['url']}"
