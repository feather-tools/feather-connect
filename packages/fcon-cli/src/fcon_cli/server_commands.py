"""The server commands `fcon status`, `fcon runs`, `fcon retry`, `fcon holds` and `fcon budgets` (server-commands, design decisions 4 to 6; ADR 0032).

Each reaches the server `--env` names (`fcon_cli.environments`) through its API
(`fcon_cli.api_client`), and answers as the project commands do: a report, as text or `--json`
(`docs/server-commands.md`), exit code 0 when fine and 2 for a problem a person fixes (no address
or token, a server out of reach, a token refused, not allowed, no reason in a protected
environment, an answer not of the API's shape). The rules are the server's; this module asks and prints.
"""

import argparse
import io
import json
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TextIO, cast
from urllib.parse import quote, urlencode
from uuid import UUID

from fcon_cli import budgets as budget_command
from fcon_cli.api_client import call, unexpected_answer
from fcon_cli.environments import Environment, environment
from fcon_cli.project.findings import Report, UsedWronglyError
from fcon_cli.table import print_table

COMMANDS = ("status", "runs", "retry", "holds", "budgets")
JSON_HELP = "answer with one JSON object (docs/server-commands.md)"
ENV_HELP = "the environment's name: its address and token are FCON_ENV_<NAME>_URL and _TOKEN, or in fcon.local.toml"
MOST_RUNS = 100

type Json = dict[str, Any]


def _limit(text: str) -> int:
    """`--limit`: a whole number from 1 to `MOST_RUNS`; argparse refuses anything else."""
    if not text.isdigit() or not 1 <= int(text) <= MOST_RUNS:
        raise argparse.ArgumentTypeError(f"not a number of runs from 1 to {MOST_RUNS}: {text}")
    return int(text)


def add_parsers(commands: Any) -> None:
    """Adds `status`, `runs`, `retry`, `holds` and `budgets` (`fcon_cli.budgets`) to the command line's subcommands."""
    commands.add_parser("status", help="an environment's status: its workers, and each flow's last run")
    runs = commands.add_parser("runs", help="an environment's latest runs, newest first, with their failed tasks")
    runs.add_argument("--flow", help="only the runs of this flow, by its full name")
    runs.add_argument("--limit", type=_limit, default=20, metavar="N", help="how many, 1 to 100 (default 20)")
    retry = commands.add_parser("retry", help="queue a failed task to run again (an operator's token)")
    retry.add_argument("task", type=UUID, help="the task's id, as fcon runs shows it")
    retry.add_argument("--reason", help="why, for the audit log (needed in a protected environment)")
    holds = commands.add_parser("holds", help="list the holds, or approve or reject one (an approver's token)")
    holds.add_argument("decision", nargs="?", choices=("approve", "reject"), help="approve or reject the hold")
    holds.add_argument("hold", nargs="?", type=UUID, help="the hold's id, as fcon holds shows it")
    holds.add_argument("--reason", help="why (needed to decide)")
    budget_command.add_parser(commands)
    for name in COMMANDS:
        commands.choices[name].add_argument("--env", required=True, help=ENV_HELP)
        commands.choices[name].add_argument("--json", action="store_true", help=JSON_HELP)


def _when(text: object) -> str:
    """A time the API gives, in UTC to the minute: "2026-12-05 10:00 UTC"; empty for none."""
    if not isinstance(text, str):
        return ""
    return f"{datetime.fromisoformat(text).astimezone(UTC):%Y-%m-%d %H:%M} UTC"


def _table(rows: list[tuple[str, ...]]) -> list[str]:
    """The rows as the command line prints a table, a line each, the headings first."""
    out = io.StringIO()
    print_table(rows, out)
    return out.getvalue().splitlines()


def status(env: Environment, report: Report) -> None:
    """`fcon status`: the environment's name, protection and live workers, then each flow's last run."""
    answer = call(env, "GET", "/api/v1/status")
    report.data = answer
    protection = "protected" if answer.get("protected") else "not protected"
    workers = answer.get("live_workers")
    report.lines.append(
        f"{answer.get('environment')}, {protection}: {workers} live worker{'' if workers == 1 else 's'}."
    )
    flows = cast(list[Json], answer.get("flows", []))
    rows = [(str(flow["name"]), flow["last_run_state"] or "none", _when(flow["last_run_at"])) for flow in flows]
    report.lines += _table([("FLOW", "LAST RUN", "WHEN"), *rows]) if rows else ["no flows in the code yet."]


def runs(env: Environment, report: Report, flow: str | None, limit: int) -> None:
    """`fcon runs`: the latest runs, newest first, each followed by why it was skipped, or its failed tasks and how to retry them.

    Then its tasks waiting for a budget: which, and until when (call-budgets, design decision 8).
    """
    query = urlencode({"limit": limit} | ({"flow": flow} if flow else {}))
    listed = cast(list[Json], call(env, "GET", f"/api/v1/runs?{query}").get("runs", []))
    report.data = {"runs": listed}
    if not listed:
        report.closing = "no runs."
        return
    heading, *lines = _table(
        [("WHEN", "FLOW", "STATE", "RUN"), *((_when(r["created_at"]), r["flow"], r["state"], r["id"]) for r in listed)]
    )
    report.lines.append(heading)
    for line, run in zip(lines, listed, strict=True):
        report.lines.append(line)
        if run.get("skip_reason"):
            report.lines.append(f"  skipped: {run['skip_reason']}")
        for task in cast(list[Json], run["failed_tasks"]):
            report.lines.append(f"  failed {task['kind']} task {task['id']}: fcon retry {task['id']} --env {env.name}")
        for task in cast(list[Json], run.get("waiting_tasks", [])):
            report.lines.append(
                f"  waiting {task['kind']} task {task['id']}: waiting for budget {task['budget']}"
                f" until {_when(task['until'])}"
            )


def retry(env: Environment, report: Report, task_id: UUID, reason: str | None) -> None:
    """`fcon retry`: reads the task's row version, then asks to requeue it at that version, with the reason."""
    path = f"/api/v1/tasks/{quote(str(task_id))}"
    row_version = call(env, "GET", path).get("row_version")
    task = call(env, "POST", f"{path}/retry", {"row_version": row_version, "reason": reason})
    report.data = {"task": task}
    report.closing = f"the {task.get('kind')} task {task.get('id')} is queued to run again."


def holds(env: Environment, report: Report, decision: str | None, hold: UUID | None, reason: str | None) -> None:
    """`fcon holds`: the holds, waiting ones first; or, with a decision, the hold approved or rejected, saying why."""
    if decision is None:
        listed = cast(list[Json], call(env, "GET", "/api/v1/holds").get("holds", []))
        report.data = {"holds": listed}
        rows = [
            (h["id"], h["kind"], h["route"] or "", h["slice"] or "", str(h["version"] or ""), h["state"])
            for h in listed
        ]
        report.lines += _table([("HOLD", "KIND", "ROUTE", "SLICE", "VERSION", "STATE"), *rows]) if rows else []
        report.closing = None if rows else "no holds."
        return
    if hold is None or not reason:
        raise UsedWronglyError(
            "hold-decision-incomplete", f"fcon holds {decision}", "a decision needs the hold's id and a reason",
            f"Run: fcon holds {decision} <hold id> --env {env.name} --reason <why>",
        )  # fmt: skip
    decided = call(env, "POST", f"/api/v1/holds/{quote(str(hold))}/{decision}", {"reason": reason})
    report.data = {"hold": decided}
    report.closing = f"the hold {hold} is {decided.get('state')}."


def run_command(args: argparse.Namespace, *, cwd: Path, environ: Mapping[str, str], out: TextIO) -> int:
    """Runs the server command in `args`, prints its report on `out`, and gives its exit code.

    An answer of another shape than the API's (a key missing, a value of the wrong type) is the
    finding `unexpected-answer`, never a traceback.
    """
    report = Report(args.command)
    try:
        if args.command == "budgets":
            budget_command.check(args)
        env = environment(args.env, cwd, environ)
        try:
            match args.command:
                case "status":
                    status(env, report)
                case "runs":
                    runs(env, report, args.flow, args.limit)
                case "holds":
                    holds(env, report, args.decision, args.hold, args.reason)
                case "budgets":
                    budget_command.budgets(env, report, args)
                case _:
                    retry(env, report, args.task, args.reason)
        except KeyError, TypeError, ValueError:  # an answer of another shape: a key missing, a type or a time wrong
            report = Report(args.command)  # nothing half-printed from it
            raise unexpected_answer(env) from None
    except UsedWronglyError as err:
        report.stop(err)
    if args.command == "holds" and args.json and report.ok and "holds" in report.data:
        print(json.dumps(report.data["holds"], ensure_ascii=False), file=out)  # the list itself, as the contract says
        return report.exit_code
    report.print(out, as_json=args.json)
    return report.exit_code
