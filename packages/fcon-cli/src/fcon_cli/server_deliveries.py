"""The server command `fcon deliveries`: see a route's deliveries and set-aside records, and act on them (#209).

`list <route>` and `set-aside <route>` list a route's deliveries or set-aside records, newest first
(`--state` narrows them); `show <delivery>` shows one delivery, with what may supersede it.
`retry`, `skip`, `supersede --by <later>`, `replay` and `reverse` move a delivery, and `undo-again`
and `give-up-undo` a stuck undo (#202 group 2 D);
`send-again <route> <record>` and `dismiss <route> <record>` move a set-aside record;
`xref <route> <key>` shows a record's id at the destination, and `--set <id>` corrects it. Each
move first reads the row version it acts at, then asks the server to act at it, with `--reason`,
which all but retry and send again always need. It reaches the server `--env` names through its
API with a token, as the other server commands do (`fcon_cli.server_commands`): the audit log keeps
each move under the token's user. No `fcon data` command changes a delivery (#209, builds 3a, 3b).
"""

import argparse
import io
from typing import Any, cast
from urllib.parse import quote, urlencode

from fcon_cli.api_client import call
from fcon_cli.environments import Environment
from fcon_cli.project.findings import Report, UsedWronglyError
from fcon_cli.table import print_table

type Json = dict[str, Any]

MOST_PAGES = 20  # pages of a route's open set-aside records looked through for the one to move

# What each action is given: its ids, by name, and whether it always needs a reason.
ACTIONS: dict[str, tuple[tuple[str, ...], bool]] = {
    "list": (("route",), False),
    "show": (("delivery",), False),
    "retry": (("delivery",), False),
    "skip": (("delivery",), True),
    "supersede": (("delivery",), True),
    "replay": (("delivery",), True),
    "reverse": (("delivery",), True),
    "undo-again": (("delivery",), True),
    "give-up-undo": (("delivery",), True),
    "set-aside": (("route",), False),
    "send-again": (("route", "record"), False),
    "dismiss": (("route", "record"), True),
    "xref": (("route", "key"), False),  # a reason with --set (`check`)
}


def add_parser(commands: Any) -> argparse.ArgumentParser:
    """Adds `deliveries` to the command line's subcommands, and gives its parser."""
    deliveries = commands.add_parser(
        "deliveries",
        help="list a route's deliveries or set-aside records, or retry, skip, supersede, replay, reverse, send again "
        "or dismiss one, or try a stuck undo again or give it up; show or correct a record's id at the destination "
        "(an operator's token)",
    )
    deliveries.add_argument("action", choices=tuple(ACTIONS), help="what to see or do")
    deliveries.add_argument(
        "ids",
        nargs="*",
        metavar="ID",
        help="the route's full name (list, set-aside), the delivery's id (show, retry, skip, supersede, replay, "
        "reverse, undo-again, give-up-undo), the route and the record's id (send-again, dismiss), or the route and the record's key (xref)",
    )
    deliveries.add_argument("--state", help="list only those in this state")
    deliveries.add_argument(
        "--before", metavar="PLACE", help="list the page that starts here, as a list's last line gives it"
    )
    deliveries.add_argument("--by", metavar="DELIVERY", help="supersede: the later delivery that takes its place")
    deliveries.add_argument(
        "--set", dest="dest_id", metavar="ID", help="xref: the record's id at the destination to keep instead"
    )
    deliveries.add_argument(
        "--reason",
        help="why, for the audit log (always for skip, supersede, replay, reverse, undo-again, give-up-undo, dismiss "
        "and xref --set; "
        "else in a protected environment)",
    )
    return cast(argparse.ArgumentParser, deliveries)


def _used_wrongly(args: argparse.Namespace, message: str) -> UsedWronglyError:
    """The finding for an action given the wrong ids or options, with how to run it."""
    names, needs_why = ACTIONS[args.action]
    usage = " ".join(f"<{name}>" for name in names)
    by = {"supersede": " --by <delivery>", "xref": " [--set <id> --reason <why>]"}.get(args.action, "")
    why = " --reason <why>" if needs_why else ""
    return UsedWronglyError(
        "deliveries-used-wrongly",
        f"fcon deliveries {args.action}",
        message,
        f"Run: fcon deliveries {args.action} {usage}{by}{why} --env {args.env}",
    )


def check(args: argparse.Namespace) -> None:
    """Raises `UsedWronglyError` for an action given the wrong ids, `--by` or `--set` where it has none, or no reason.

    Checked before the environment is looked up, so a command used wrongly says so first.
    """
    names, needs_why = ACTIONS[args.action]
    if len(args.ids) != len(names):
        raise _used_wrongly(args, f"{args.action} takes {' and '.join(names)}")
    if (args.action == "supersede") != (args.by is not None):
        raise _used_wrongly(args, "--by is given to supersede, and only to it")
    if args.dest_id is not None and args.action != "xref":
        raise _used_wrongly(args, "--set is given to xref, and only to it")
    if needs_why and not (args.reason or "").strip():
        raise _used_wrongly(args, f"{args.action} needs a reason")
    if args.dest_id is not None and not (args.reason or "").strip():
        raise _used_wrongly(args, "xref --set needs a reason")


def _table(rows: list[tuple[str, ...]]) -> list[str]:
    """The rows as the command line prints a table, a line each, the headings first."""
    out = io.StringIO()
    print_table(rows, out)
    return out.getvalue().splitlines()


def _retrying(retrying: Json) -> str:
    """A delivery being tried again, in words: the try it was, of how many, its last error, its next try."""
    said = f"retrying: try {retrying['tries']} of {retrying['of']}, last error: {retrying['error'] or 'none kept'}"
    return said if retrying["next_try_at"] is None else f"{said}, next try at {retrying['next_try_at']}"


def _why(delivery: Json) -> str:
    """Why a listed or shown delivery stands as it does: how far it is retried, a failed one's error, else its reason.

    The error first, since a catch-up or a replay keeps why it was made as its reason.
    """
    if delivery.get("retrying"):
        return _retrying(delivery["retrying"])
    attempts = cast(list[Json], delivery.get("attempts", []))
    last_error = attempts[-1]["error"] if attempts and delivery["state"] == "failed" else None
    failed_with = delivery.get("error") if delivery["state"] == "failed" else None
    return str(failed_with or last_error or delivery.get("reason") or "")


def _route_path(route: str) -> str:
    """The API's path of a route, its name quoted whole."""
    return f"/api/v1/routes/{quote(route, safe='')}"


def _listed(env: Environment, report: Report, path: str, args: argparse.Namespace) -> list[Json]:
    """The page the API lists at `path`, narrowed to `--state`, from `--before`; kept as the report's data.

    When there are older ones, the report closes with the command that lists them.
    """
    asked = {name: value for name, value in (("state", args.state), ("before", args.before)) if value}
    answer = call(env, "GET", path + (f"?{urlencode(asked)}" if asked else ""))
    report.data = answer
    if answer.get("older"):
        again = " ".join(["fcon deliveries", args.action, *args.ids] + (["--state", args.state] if args.state else []))
        report.closing = f"older ones: {again} --before {answer['older']} --env {env.name}"
    return cast(list[Json], answer.get("deliveries", answer.get("records", [])))


def _cell(value: object) -> str:
    """A value as one table cell: on one line, whatever it holds."""
    return " ".join(str(value).split())


def _list(env: Environment, report: Report, args: argparse.Namespace) -> None:
    """`fcon deliveries list <route>`: the route's deliveries, newest first, each followed by why when it has a why."""
    listed = _listed(env, report, f"{_route_path(args.ids[0])}/deliveries", args)
    if not listed:
        report.closing = "no deliveries."
        return
    rows = [
        tuple(_cell(each) for each in (d["made_at"], d["slice"], d["version"] or "", d["state"], d["tries"], d["id"]))
        for d in listed
    ]
    heading, *lines = _table([("MADE", "SLICE", "VERSION", "STATE", "TRIES", "DELIVERY"), *rows])
    report.lines.append(heading)
    for line, delivery in zip(lines, listed, strict=True):
        report.lines.append(line)
        if why := _why(delivery):
            report.lines.append(f"  {_cell(why)}")


def _set_aside(env: Environment, report: Report, args: argparse.Namespace) -> None:
    """`fcon deliveries set-aside <route>`: the records set aside on the route, newest first, with why."""
    listed = _listed(env, report, f"{_route_path(args.ids[0])}/set-aside", args)
    if not listed:
        report.closing = "no records set aside."
        return
    rows = [tuple(_cell(r[name]) for name in ("set_aside_at", "key", "state", "reason", "id")) for r in listed]
    report.lines += _table([("SET ASIDE", "KEY", "STATE", "WHY", "RECORD"), *rows])


def _show(env: Environment, report: Report, delivery_id: str) -> None:
    """`fcon deliveries show <delivery>`: the delivery's route, slice, state and why, and what may supersede it."""
    delivery = call(env, "GET", f"/api/v1/deliveries/{quote(delivery_id, safe='')}")
    report.data = {"delivery": delivery}
    version = f", version {delivery['version']}" if delivery["version"] is not None else ""
    report.lines.append(f"delivery {delivery['id']} of {delivery['slice']}{version} to {delivery['route']}")
    report.lines.append(f"  {delivery['state']}" + (f": {why}" if (why := _why(delivery)) else ""))
    for later in cast(list[Json], delivery["later"]):
        report.lines.append(f"  may be superseded by {later['id']} ({later['state']})")


def _move(env: Environment, report: Report, args: argparse.Namespace) -> None:
    """Retries, skips, supersedes, replays or reverses the delivery, or moves its stuck undo, at its row version now, with the reason."""
    path = f"/api/v1/deliveries/{quote(args.ids[0], safe='')}"
    body: Json = {"row_version": call(env, "GET", path)["row_version"], "reason": args.reason}
    if args.action == "supersede":
        body["by"] = args.by
    answer = call(env, "POST", f"{path}/{args.action}", body)
    report.data = answer
    delivery = cast(Json, answer.get("delivery", answer))
    if args.action == "replay":
        report.closing = f"replay {answer['replay']} of delivery {delivery['id']} made."
        return
    said = {
        "retry": "is to be tried again",
        "skip": "is skipped",
        "supersede": f"is superseded by {args.by}",
        "reverse": "is to be reversed",
        "undo-again": "is to be undone again",
        "give-up-undo": "is applied again, its undo given up: the destination may be left half undone",
    }
    made = f"; catch-up {answer['catch_up']} made" if answer.get("catch_up") else ""
    report.closing = f"delivery {delivery['id']} {said[args.action]}{made}."


def _open_record(env: Environment, route: str, record: str) -> Json | None:
    """The route's open set-aside record `record`, looked for a page at a time, `MOST_PAGES` at most; None when not found."""
    before: str | None = None
    for _ in range(MOST_PAGES):
        query = urlencode({"state": "open"} | ({"before": before} if before else {}))
        answer = call(env, "GET", f"{_route_path(route)}/set-aside?{query}")
        found = next((each for each in cast(list[Json], answer["records"]) if each["id"] == record), None)
        before = cast(str | None, answer.get("older"))
        if found is not None or before is None:
            return found
    return None


def _record_move(env: Environment, report: Report, args: argparse.Namespace) -> None:
    """Sends the set-aside record again, or dismisses it, at the row version it has now, with the reason given."""
    route, record = args.ids
    found = _open_record(env, route, record)
    if found is None:
        raise _used_wrongly(
            args,
            f"{route} has no open set-aside record {record} among its newest {MOST_PAGES} pages of open records: "
            "if it is older, send it again or dismiss it on the dashboard",
        )
    body: Json = {"row_version": found["row_version"], "reason": args.reason}
    answer = call(env, "POST", f"{_route_path(route)}/set-aside/{quote(record, safe='')}/{args.action}", body)
    report.data = answer
    report.closing = f"set-aside record {record} is {'sent again' if args.action == 'send-again' else 'dismissed'}."


def _xref(env: Environment, report: Report, args: argparse.Namespace) -> None:
    """`fcon deliveries xref <route> <key>`: the record's id at the destination; with `--set`, corrected to it.

    The correction names the cross-reference read (its id and row version), so a row made since is never changed.
    """
    route, key = args.ids
    path = f"{_route_path(route)}/cross-references"
    found = call(env, "GET", f"{path}?{urlencode({'key': key})}")
    if args.dest_id is not None:
        read = {name: found[name] for name in ("key", "id", "row_version")}
        found = call(env, "POST", path, read | {"dest_id": args.dest_id, "reason": args.reason})
        report.closing = f"{key} on {route} now has the id {found['dest_id']}."
    else:
        report.lines.append(f"{found['key']}  {found['dest_id']}  {found['delivery_id']}")
    report.data = found


def deliveries(env: Environment, report: Report, args: argparse.Namespace) -> None:
    """`fcon deliveries <action>`: what the action shows, or the delivery or record it moved, in one line.

    The arguments are checked already (`check`).
    """
    match args.action:
        case "list":
            _list(env, report, args)
        case "set-aside":
            _set_aside(env, report, args)
        case "show":
            _show(env, report, args.ids[0])
        case "send-again" | "dismiss":
            _record_move(env, report, args)
        case "xref":
            _xref(env, report, args)
        case _:
            _move(env, report, args)
