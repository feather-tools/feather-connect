"""The server commands `fcon status`, `runs`, `retry`, `holds`, `budgets`, `datasets` and the package commands.

Each reaches the server `--env` names (`fcon_cli.environments`) through its API
(`fcon_cli.api_client`), and answers as the project commands do: a report, as text or `--json`
(`docs/server-commands.md`), exit code 0 when fine and 2 for a problem a person fixes (no address
or token, a server out of reach, a token refused, not allowed, no reason in a protected
environment, an answer not of the API's shape). The rules are the server's; this module asks and prints.
`fcon publish` (package-registry, design decision 3) is in `fcon_cli.publishing`; `fcon install`,
`withdraw` and `uninstall`, and `fcon publish --install` (package-install, design decision 5), in
`fcon_cli.installing`; `fcon switch` and `fcon packages` (package-switch, design decision 7) in
`fcon_cli.switching`; `fcon budgets` (call-budgets, design decision 2) in `fcon_cli.budgets`; `fcon datasets
refresh` (sync-by-id, design decision 6) in `fcon_cli.datasets`; `fcon deliveries` (#209) in
`fcon_cli.server_deliveries`. Server-commands,
design decisions 4 to 6; ADR 0032.
"""

import argparse
import io
import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TextIO, cast
from urllib.parse import quote, urlencode
from uuid import UUID

from fcon_cli import budgets as budget_command
from fcon_cli import datasets as dataset_command
from fcon_cli import server_deliveries
from fcon_cli.api_client import call, unexpected_answer
from fcon_cli.environments import Environment, environment
from fcon_cli.installing import install, install_after_publish, uninstall, withdraw
from fcon_cli.project.findings import Report, UsedWronglyError
from fcon_cli.publishing import publish
from fcon_cli.switching import packages, switch
from fcon_cli.table import print_table

COMMANDS = (
    "status",
    "runs",
    "retry",
    "holds",
    "budgets",
    "publish",
    "install",
    "withdraw",
    "uninstall",
    "switch",
    "packages",
    "datasets",
    "deliveries",
)
JSON_HELP = "answer with one JSON object (docs/server-commands.md)"
ENV_HELP = (
    "the environment's name: its address and token are FCON_ENV_<NAME>_URL and _TOKEN, in the environment or in .env"
)
MOST_RUNS = 100

type Json = dict[str, Any]


def _limit(text: str) -> int:
    """`--limit`: a whole number from 1 to `MOST_RUNS`; argparse refuses anything else."""
    if not text.isdigit() or not 1 <= int(text) <= MOST_RUNS:
        raise argparse.ArgumentTypeError(f"not a number of runs from 1 to {MOST_RUNS}: {text}")
    return int(text)


def _add_package_parsers(commands: Any) -> None:
    """Adds `install`, `withdraw` and `uninstall` (package-install, design decision 5)."""
    installing = commands.add_parser("install", help="install a published package version (an operator's token)")
    installing.add_argument("package", help="the package's name, such as shop-flows")
    installing.add_argument("version", nargs="?", help="its version; the newest not withdrawn when left out")
    installing.add_argument("--trial", action="store_true", help="let a trial version (such as 1.4rc1) be chosen")
    for name, says in (("withdraw", "so no install chooses it"), ("uninstall", "keeping its history")):
        removing = commands.add_parser(name, help=f"{name} a package version, {says} (an operator's token)")
        removing.add_argument("package", help="the package's name, such as shop-flows")
        removing.add_argument("version", help="its version, such as 1.3")
        removing.add_argument("--reason", help="why, for the audit log (needed in a protected environment)")
    switching = commands.add_parser(
        "switch", help="switch a package to an installed version, or cancel or restart its switch (an operator's token)"
    )
    switching.add_argument("package", help="the package's name, such as shop-flows")
    switching.add_argument("version", nargs="?", help="the installed version to switch to, such as 1.3")
    switching.add_argument("--cancel", action="store_true", help="cancel the switch in progress or failed")
    switching.add_argument("--restart", action="store_true", help="start a failed switch again")
    switching.add_argument("--reason", help="why, for the audit log (needed in a protected environment)")
    commands.add_parser("packages", help="each package's switched-on version and checksum, and its switch")


def add_parsers(commands: Any) -> None:
    """Adds the server commands (`COMMANDS`; `budgets` from `fcon_cli.budgets`) to the command line's subcommands."""
    commands.add_parser("status", help="an environment's status: its workers, and each flow's last run")
    runs = commands.add_parser("runs", help="an environment's latest runs, newest first, with their failed tasks")
    runs.add_argument("--flow", help="only the runs of this flow, by its full name")
    runs.add_argument("--limit", type=_limit, default=20, metavar="N", help="how many, 1 to 100 (default 20)")
    retry = commands.add_parser("retry", help="queue a failed task to run again (an operator's token)")
    retry.add_argument("task", type=UUID, help="the task's id, as fcon runs shows it")
    retry.add_argument("--reason", help="why, for the audit log (needed in a protected environment)")
    retry.add_argument(
        "--on-switched-on-version",
        action="store_true",
        help="run a task of a version no longer installed on the package's switched-on version",
    )
    holds = commands.add_parser("holds", help="list the holds, or show, approve or reject one (an approver's token)")
    holds.add_argument("decision", nargs="?", choices=("show", "approve", "reject"), help="what to do with the hold")
    holds.add_argument("hold", nargs="?", type=UUID, help="the hold's id, as fcon holds shows it")
    holds.add_argument("--rule", metavar="NAME", help="decide only what this rule holds, as fcon holds show names it")
    holds.add_argument(
        "--group", metavar="GROUP", help="decide only this group, as fcon holds show --by field names it"
    )
    holds.add_argument(
        "--kind",
        action="append",
        choices=("changes", "deletes"),
        help="decide only the deletes, or only the other changes; given for each, both together",
    )
    holds.add_argument("--by", choices=("reason", "field"), help="show the hold's changes in groups too")
    holds.add_argument("--key", action="append", metavar="KEY", help="decide only this record; may be given again")
    holds.add_argument(
        "--as-shown",
        type=int,
        metavar="VERSION",
        help="decide it only as fcon holds show showed it, at the row version it gave: refused if it changed since",
    )
    holds.add_argument("--reason", help="why (needed to reject, to approve a delete, and in a protected environment)")
    holds.add_argument(
        "--from",
        dest="start",
        metavar="PLACE",
        help="give the page of the holds, or of the hold shown, that starts here",
    )
    budget_command.add_parser(commands)
    dataset_command.add_parser(commands)
    server_deliveries.add_parser(commands)
    publishing = commands.add_parser(
        "publish", help="publish a package file to an environment's registry (an operator's or a publishing token)"
    )
    publishing.add_argument("file", type=Path, help="the package file fcon build wrote: dist/<package>-<version>.fcon")
    publishing.add_argument("--install", action="store_true", help="then install it (an operator's token)")
    _add_package_parsers(commands)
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


def retry(env: Environment, report: Report, task_id: UUID, reason: str | None, *, on_switched_on: bool = False) -> None:
    """`fcon retry`: reads the task's row version, then asks to requeue it at that version, with the reason.

    With `on_switched_on`, a task of a version no longer installed runs on the package's switched-on version.
    """
    path = f"/api/v1/tasks/{quote(str(task_id))}"
    row_version = call(env, "GET", path).get("row_version")
    body: dict[str, object] = {"row_version": row_version, "reason": reason}
    if on_switched_on:
        body["on_switched_on_version"] = True
    task = call(env, "POST", f"{path}/retry", body)
    report.data = {"task": task}
    where = ", on the switched-on version" if on_switched_on else ""
    report.closing = f"the {task.get('kind')} task {task.get('id')} is queued to run again{where}."


def _listed_holds(env: Environment, start: str | None) -> tuple[list[Json], str | None]:
    """A page of the environment's holds from `start` (else the first), and where the next page starts, None on the last."""
    answer = call(env, "GET", "/api/v1/holds" + ("" if start is None else f"?from={quote(start, safe='')}"))
    return cast(list[Json], answer["holds"]), cast(str | None, answer["next"])


@dataclass(frozen=True)
class ShownBy:
    """How `fcon holds show` shows a hold: where its page starts, None for the first, and what groups it gives, None for none."""

    start: str | None = None
    by: str | None = None


def holds(  # noqa: PLR0913  # the command's own arguments, as the parser gives them
    env: Environment, report: Report, decision: str | None, hold: UUID | None, asked: Json, shown: ShownBy
) -> None:
    """`fcon holds`: a page of the holds, waiting ones first; or one shown, or approved or rejected, whole or in part.

    `asked` is what a decision says besides: its `rule`, `group`, `keys`, `kinds` and `reason`, and the
    `row_version` the hold was shown at, None to decide what waits now. `shown` is which page the list
    or `show` gives (`--from`), and the groups `show` gives.
    """
    if decision is None:
        listed, following = _listed_holds(env, shown.start)
        report.data = {"holds": listed, "next": following}
        rows = [
            (
                *(h["id"], h["kind"], h["route"] or "", h["slice"] or "", h.get("group") or ""),
                *(str(h["version"] or ""), _hold_state(h)),
            )
            for h in listed
        ]
        report.lines += _table([("HOLD", "KIND", "ROUTE", "SLICE", "GROUP", "VERSION", "STATE"), *rows]) if rows else []
        more = None if following is None else f"more holds: fcon holds --from {following} --env {env.name}"
        report.closing = more if rows else "no holds."
        return
    if decision == "show":
        _show_hold(env, report, hold, shown)
        return
    if hold is None:
        raise UsedWronglyError(
            "hold-decision-incomplete", f"fcon holds {decision}", "a decision needs the hold's id",
            f"Run: fcon holds {decision} <hold id> --env {env.name}",
        )  # fmt: skip
    decided = _decide(env, decision, hold, asked)
    report.data = {"hold": decided}
    left = decided.get("left")
    how_much = _how_much(decided["totals"])
    report.closing = (
        f"part of the hold {hold} is {'approved' if decision == 'approve' else 'rejected'}{how_much}; "
        f"{left} change(s) still wait."
        if left
        else f"the hold {hold} is {decided.get('state')}{how_much}."
    )


def _how_much(totals: Json) -> str:
    """What the totals of a hold or a decision say, after a colon; the server sends them with every page and decision."""
    kinds = f"{totals['new']} new, {totals['updates']} update(s) and {totals['deletes']} delete(s)"
    pages = f", on {totals['pages']} page(s)" if totals.get("pages") else ""
    return f": {totals['changes']} change(s) in all: {kinds}{pages}"


def _decide(env: Environment, decision: str, hold: UUID, asked: Json) -> Json:
    """The server's answer to the decision, made at the row version the hold was shown at, else at the one it has now."""
    as_shown = asked["row_version"] is not None
    if as_shown and decision == "approve" and not asked["kinds"]:
        asked = {**asked, "kinds": ["changes", "deletes"]}  # it was shown with how many deletes it holds
    if not as_shown:
        found = cast(Json, call(env, "GET", f"/api/v1/holds/{quote(str(hold))}")["hold"])
        asked = {**asked, "row_version": found["row_version"]}  # what waits now
    try:
        return call(env, "POST", f"/api/v1/holds/{quote(str(hold))}/{decision}", asked)
    except UsedWronglyError as err:
        if not as_shown or err.finding.code != "changed-by-someone-else":
            raise
        raise UsedWronglyError(
            err.finding.code, err.finding.where, "it changed since it was shown, so nothing was decided",
            f"Look at it again, then decide: fcon holds show {hold} --env {env.name}",
        ) from None  # fmt: skip


def _hold_state(hold: Json) -> str:
    """The hold's state in words: one nobody decided in time is marked, and one decided in parts says how much of each."""
    parts = hold.get("decided")
    if hold["state"] in ("approved", "rejected") and parts and parts["approved"] and parts["rejected"]:
        return f"decided in parts: {parts['approved']} approved, {parts['rejected']} rejected"
    return "waiting too long" if hold["waiting_too_long"] else hold["state"]


def _show_hold(env: Environment, report: Report, hold: UUID | None, by: ShownBy) -> None:
    """`fcon holds show`: a page of what the hold would change, a line for each change still waiting, and its groups when asked.

    Then how much the hold holds, on every page, since a decision covers the whole hold unseen pages
    included (the owner, 24-Dec-2026); where the next page is, if any; and how to decide the hold.
    """
    if hold is None:
        raise UsedWronglyError(
            "hold-not-named", "fcon holds show", "showing a hold needs its id",
            f"Run: fcon holds show <hold id> --env {env.name}",
        )  # fmt: skip
    asked = {name: value for name, value in (("from", by.start), ("by", by.by)) if value is not None}
    page = f"?{urlencode(asked)}" if asked else ""
    shown = cast(Json, call(env, "GET", f"/api/v1/holds/{quote(str(hold))}{page}")["hold"])
    report.data = {"hold": shown}
    rows = [
        (
            change["key"],
            change["op"],
            _as_text(change["current"]),
            _as_text(change["record"]),
            str(change["behind"] or ""),
            change["rule"] or "",
            change["why"] or "",
        )
        for change in shown["changes"]
    ]
    header = ("KEY", "CHANGE", "THERE NOW", "WOULD BE", "BEHIND", "RULE", "WHY IT WAITS")
    report.lines += _table([header, *rows]) if rows else []
    if by.by is not None and shown["state"] == "waiting":
        report.lines += _groups(shown["groups"], by.by)
    behind = f", {shown['behind']} later one(s) behind" if shown["behind"] else ""
    waits = f"{len(rows)} change(s) wait" if rows else "nothing of it waits"
    if shown.get("totals"):
        waits = f"{len(rows)} change(s) shown here{_how_much(shown['totals'])}"
    of_group = f" of {shown['group']}" if shown.get("group") else ""
    state = "waiting" if shown["state"] == "waiting" else _hold_state(shown)
    report.closing = f"the hold {hold}{of_group} is {state}: {waits}{behind}."
    decide = " To decide it as shown here:\n"
    if shown.get("next"):
        report.closing += f"\nThe next page:\n  fcon holds show {hold} --env {env.name} --from {shown['next']}\n"
        decide = "To decide the whole hold, every page of it, as it stands now:\n"
    if shown["state"] == "waiting":
        as_shown = f"{hold} --env {env.name} --as-shown {shown['row_version']}"
        report.closing += decide
        report.closing += f"  fcon holds approve {as_shown}\n  fcon holds reject {as_shown} --reason <why>"


def _groups(groups: list[Json] | None, by: str) -> list[str]:
    """The hold's groups, a line each, named as `--rule` or `--group` takes them; or that it is not grouped so."""
    if groups is None:
        return ["", f"It is not shown by {by}: the route names no group field, or too many changes wait."]
    rows = [
        (each["rule"] or each["group"], each["says"] or "", str(each["changes"]), str(each["deletes"] or ""))
        for each in groups
    ]
    return ["", *_table([("RULE" if by == "reason" else "GROUP", "WHICH IS", "CHANGES", "DELETES"), *rows])]


def _as_text(record: Json | None) -> str:
    """A record in a table's cell: its fields as JSON; empty for none, or for one the token may not see."""
    return "" if record is None else json.dumps(record, ensure_ascii=False)


def _run_package_command(args: argparse.Namespace, env: Environment, report: Report) -> None:
    """Runs `install`, `withdraw`, `uninstall`, `switch` or `packages` against `env`, into `report`."""
    match args.command:
        case "install":
            install(env, report, args.package, args.version, trial=args.trial)
        case "withdraw":
            withdraw(env, report, args.package, args.version, args.reason)
        case "uninstall":
            uninstall(env, report, args.package, args.version, args.reason)
        case "switch":
            switch(
                env, report, args.package, args.version, cancel=args.cancel, restart=args.restart, reason=args.reason
            )
        case _:
            packages(env, report)


def _run(args: argparse.Namespace, env: Environment, report: Report, cwd: Path) -> None:
    """Runs the server command `args` names against `env`, into `report`."""
    match args.command:
        case "status":
            status(env, report)
        case "runs":
            runs(env, report, args.flow, args.limit)
        case "holds":
            asked: Json = {
                "rule": args.rule, "keys": args.key or [], "reason": args.reason, "row_version": args.as_shown,
                "group": args.group, "kinds": args.kind,
            }  # fmt: skip
            holds(env, report, args.decision, args.hold, asked, ShownBy(args.start, args.by))
        case "budgets":
            budget_command.budgets(env, report, args)
        case "datasets":
            dataset_command.refresh(env, report, args)
        case "deliveries":
            server_deliveries.deliveries(env, report, args)
        case "publish":
            package, version = publish(env, report, cwd / args.file, str(args.file))
            if args.install:
                install_after_publish(env, report, package, version)
        case "retry":
            retry(env, report, args.task, args.reason, on_switched_on=args.on_switched_on_version)
        case _:
            _run_package_command(args, env, report)


def run_command(args: argparse.Namespace, *, cwd: Path, environ: Mapping[str, str], out: TextIO) -> int:
    """Runs the server command in `args`, prints its report on `out`, and gives its exit code.

    An answer of another shape than the API's (a key missing, a value of the wrong type) is the
    finding `unexpected-answer`, never a traceback.
    """
    report = Report(args.command)
    try:
        if args.command == "budgets":
            budget_command.check(args)
        if args.command == "datasets":
            dataset_command.check(args)
        if args.command == "deliveries":
            server_deliveries.check(args)
        env = environment(args.env, cwd, environ)
        try:
            _run(args, env, report, cwd)
        except KeyError, TypeError, ValueError:  # an answer of another shape: a key missing, a type or a time wrong
            report = Report(args.command)  # nothing half-printed from it
            raise unexpected_answer(env) from None
    except UsedWronglyError as err:
        report.stop(err)
    report.print(out, as_json=args.json)
    return report.exit_code
