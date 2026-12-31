"""`fcon dev <flow>`: one try of a flow on the developer's own hub (dev-loop; #271).

It chains what the server already does: the project is checked, copied and stamped with a version of
its own (`project.stamping`), built, published, installed and switched on, a run of the flow is
started, and once nothing of the run moves by itself any more, the report says what each destination
received.

Only on a server of this machine that is not protected (design decision 4): another address is refused
before anything is sent, a protected server before anything is built. The server refuses too, as a
switch and a run there need a reason, and none is ever sent. Each wait ends after `timeout_s` with what
it waited for (convention 19). The server has masked secrets in what it answers; the token is masked here.
"""

import tempfile
import time
from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast
from urllib.parse import quote, urlsplit

from fcon_cli.api_client import call, unexpected_answer
from fcon_cli.environments import THIS_MACHINE, Environment
from fcon_cli.installing import install
from fcon_cli.problems import Level
from fcon_cli.project.build import build
from fcon_cli.project.check import check_into
from fcon_cli.project.findings import Finding, Report, UsedWronglyError, plural
from fcon_cli.project.layout import Project
from fcon_cli.project.stamping import stamped_copy
from fcon_cli.publishing import publish
from fcon_cli.switching import switch
from fcon_sdk import Declarations

DEFAULT_ENVIRONMENT = "dev"
TIMEOUT_S = 300.0  # seconds each wait may take unless told: the install, the switch, the run
POLL_S = 1.0  # seconds between two looks at what is waited for
COUNTS = ("read", "added", "changed", "unchanged", "deleted", "set_aside", "held")

type Json = dict[str, Any]


@dataclass(frozen=True)
class Try:
    """What one try is asked: the flow, how long each wait may take, whether the package file carries its libraries."""

    flow: str
    timeout_s: float = TIMEOUT_S
    bundle: bool = False


@dataclass(frozen=True)
class Clock:
    """The time, as a try waits by it; a test gives its own."""

    now: Callable[[], datetime] = lambda: datetime.now(UTC)
    monotonic: Callable[[], float] = time.monotonic
    sleep: Callable[[float], None] = time.sleep


@dataclass(frozen=True)
class Hears:
    """Who hears each step of a try as it starts, and the clock it waits by."""

    say: Callable[[str], None]
    clock: Clock = field(default_factory=Clock)


@dataclass(frozen=True)
class _Hub:
    """The developer's hub, how long to wait on it, and where to say what is being done."""

    env: Environment
    timeout_s: float
    say: Callable[[str], None]
    clock: Clock

    def until[T](self, look: Callable[[], T | None], waited_for: str, fix: str, why: Callable[[], str] = str) -> T:
        """What `look` finds, asked again until it finds something; `UsedWronglyError` when time runs out, saying `why()`."""
        ends = self.clock.monotonic() + self.timeout_s
        while (found := look()) is None:
            if self.clock.monotonic() >= ends:
                raise UsedWronglyError(
                    "took-too-long",
                    f"environment {self.env.name}",
                    f"{waited_for} did not end within {self.timeout_s:g} seconds{why()}",
                    fix,
                )
            self.clock.sleep(POLL_S)
        return found


def _refuse_another_machine(env: Environment) -> None:
    """Raises `UsedWronglyError` when the environment's address is not this machine's; nothing has been sent."""
    if urlsplit(env.url).hostname not in THIS_MACHINE:
        raise UsedWronglyError(
            "not-this-machine",
            f"environment {env.name}",
            f"a flow is tried only on a server on this machine, and {env.name} is at {env.origin}",
            "Start a hub of your own (docs/project-commands.md, Your own hub), or publish and install the package there.",
        )


def _refuse_unusable(env: Environment) -> None:
    """Raises `UsedWronglyError` when the server says it is protected, or that no worker is running."""
    status = call(env, "GET", "/api/v1/status")
    if status["protected"]:
        raise UsedWronglyError(
            "protected-server",
            f"environment {env.name}",
            f"{env.name} is protected, and a flow is never tried on a protected server",
            "Try it on a hub of your own (docs/project-commands.md, Your own hub).",
        )
    if status["live_workers"] == 0:
        raise UsedWronglyError(
            "no-worker",
            f"environment {env.name}",
            f"no worker is running for {env.name}, so nothing would run",
            "Start one; for the checkout's own hub: docker compose --profile hub up -d",
        )


def _refuse_unknown(flow: str, project: Project, declared: Declarations) -> None:
    """Raises `UsedWronglyError`, naming the flows there are, when the project has no flow `flow`."""
    names = [each.name for each in declared.flows]
    if flow not in names:
        raise UsedWronglyError(
            "no-such-flow",
            f"project {project.package}",
            f"the project has no flow {flow}",
            f"Name one of its flows: {', '.join(names)}."
            if names
            else "It has none yet; start one with: fcon new flow <name>",
        )


def _built(report: Report, project: Project, asked: Try, scratch: Path, now: datetime) -> Path | None:
    """The package file of the project's stamped copy; None, its findings added to `report`, when it can't be built."""
    copy, _ = stamped_copy(project, scratch, now)
    built = build(copy, bundle=asked.bundle)
    if not built.ok:
        report.findings = built.findings
        report.closing = "nothing was sent: the build fails."
        return None
    return copy / str(built.data["package_file"])


def _installed(hub: _Hub, package: str, version: str) -> None:
    """Installs the version and waits until it is; a refused one raises `UsedWronglyError` with the server's reason."""

    def look() -> bool | None:
        """Whether it is installed; None while it is still being installed."""
        shown = Report("install")
        install(hub.env, shown, package, version, trial=False)
        return True if shown.data["state"] == "installed" else None

    hub.until(look, f"installing {package} {version}", "See the worker's log for what it is doing.")


def _switched_on(hub: _Hub, package: str, version: str) -> None:
    """Switches the package to the version and waits until a worker has started it."""
    switch(hub.env, Report("switch"), package, version, cancel=False, restart=False, reason=None)

    def look() -> bool | None:
        """Whether it is switched on; None while a worker is starting it. A failed switch raises `UsedWronglyError`."""
        listed = cast(list[Json], call(hub.env, "GET", "/api/v1/packages")["packages"])
        shown = next(each for each in listed if each["package"] == package)
        if shown["state"] == "failed" or shown["failed_starts"]:
            raise UsedWronglyError(
                "switch-failed",
                f"{package} {version}",
                f"a worker could not start it: {shown['last_error']}",
                "Correct the code, then try again.",
            )
        return True if shown["live"] == version and shown["state"] == "none" else None

    hub.until(look, f"switching to {package} {version}", f"See its state: fcon packages --env {hub.env.name}")


def _is_done(run: Json) -> bool:
    """Whether the run is over and nothing else on its routes is still being sent, such as an earlier try's delivery.

    The server says it of all of a route's others, the ones past those it lists too.
    """
    return run["is_over"] and not any(route["is_others_moving"] for route in run["routes"])


def _still_going(runs: list[Json]) -> str:
    """What keeps the runs from ending, for the message of a try that ran out of time: each last error, else each state."""
    said = [f"the {work['kind']} is tried again: {work['error']}" for run in runs for work in run["tried_again"]]
    said += [
        f"{route['name']} is {each['state']}{': ' + each['error'] if each['error'] else ''}"
        for run in runs
        for route in run["routes"]
        for each in [*route["deliveries"], *route["others"]]
        if each["is_moving"]
    ]
    return "".join(f"; {each}" for each in dict.fromkeys(said))


def _ran(hub: _Hub, flow: str) -> list[Json]:
    """The flow's run, or one per row of its table of slices, started and waited for until each is over."""
    started = call(hub.env, "POST", f"/api/v1/flows/{quote(flow, safe='')}/runs", {})["runs"]
    paths = [f"/api/v1/runs/{quote(str(each), safe='')}" for each in cast(list[str], started)]

    seen: list[Json] = []

    def look() -> list[Json] | None:
        """Every run, once all are done; None until then."""
        seen[:] = [cast(Json, call(hub.env, "GET", path)) for path in paths]
        return seen if all(_is_done(run) for run in seen) else None

    return hub.until(
        look,
        f"the run of {flow}",
        f"It goes on there: see it on {hub.env.origin}/runs, or with fcon runs --env {hub.env.name}",
        lambda: _still_going(seen),
    )


@contextmanager
def _answers_as_the_api_does(env: Environment) -> Generator[None]:
    """Turns an answer of another shape than the API's (a key missing, a value of another type) into a finding."""
    try:
        yield
    except KeyError, TypeError, ValueError, StopIteration:
        raise unexpected_answer(env) from None


def _put_on(hub: _Hub, file: Path) -> tuple[str, str]:
    """Publishes the package file, installs it and switches it on; gives the package and version."""
    hub.say(f"publishing {file.name} to {hub.env.name}")
    package, version = publish(hub.env, Report("publish"), file, file.name)
    hub.say(f"installing {package} {version}")
    _installed(hub, package, version)
    hub.say(f"switching {package} to {version}")
    _switched_on(hub, package, version)
    return package, version


def try_flow(report: Report, start: Path, env: Environment, asked: Try, hears: Hears) -> None:
    """Tries the flow of the project found from `start` on `env`, into `report`; `hears` is told each step as it starts.

    Raises `UsedWronglyError` for whatever stops the try before the run ends: no project, no such flow, a server not
    the developer's own, one out of reach, a refused publish, install or switch, or a wait that took too long.
    """
    report.hidden = (env.token,)
    _refuse_another_machine(env)
    project, declared = check_into(report, start)
    if not report.ok or declared is None:
        report.closing = "nothing was sent: the check fails."
        return
    _refuse_unknown(asked.flow, project, declared)
    hub = _Hub(env, asked.timeout_s, hears.say, hears.clock)
    with _answers_as_the_api_does(env):
        _refuse_unusable(env)
    with tempfile.TemporaryDirectory(prefix="fcon-dev-") as scratch:
        hub.say(f"building {project.package}")
        file = _built(report, project, asked, Path(scratch), hub.clock.now())
        if file is None:
            return
        with _answers_as_the_api_does(env):
            package, version = _put_on(hub, file)
    hub.say(f"running {asked.flow}")
    with _answers_as_the_api_does(env):
        _say_runs(report, asked.flow, _ran(hub, f"{package}.{asked.flow}"), env.name)
    report.data |= {"environment": env.name, "package": package, "version": version}


# -- the report ----------------------------------------------------------------------------------


def _added_up(runs: list[Json]) -> dict[str, int]:
    """The runs' counts, together."""
    return {name: sum(int(run["counts"][name]) for run in runs) for name in COUNTS}


def _failed_work(run: Json) -> list[Finding]:
    """Why the run failed, a finding for each piece of its work that did; or that it was cancelled."""
    if run["state"] == "succeeded":
        return []
    fix = "Correct the source or its settings, then try again."
    works = cast(list[Json], run["failed"]) or [{"kind": "run", "error": None}]
    return [
        Finding(
            Level.ERROR,
            "read-failed" if work["kind"] == "read" else "run-failed",
            f"run {run['id']}",
            str(work["error"] or f"the run ended {run['state']}"),
            fix,
        )
        for work in works
    ]


def _delivery_findings(where: str, delivery: Json, env: str) -> list[Finding]:
    """What a person has to do about a delivery on `env`: retry a failed one, approve a held one, or clear the one in front."""
    said = str(delivery["error"] or delivery["reason"] or "no reason given")
    if delivery["state"] == "failed":
        fix = (
            "Correct the destination or its settings, then send it again, as a new try reads only what changed: "
            f"fcon deliveries retry {delivery['id']} --env {env}"
        )
        return [Finding(Level.ERROR, "delivery-failed", where, f"the delivery failed: {said}", fix)]
    if delivery["state"] == "held":
        fix = "Approve or reject it on the hub's Holds page."
        return [Finding(Level.WARNING, "held", where, f"the delivery waits for approval: {delivery['reason']}", fix)]
    if delivery["is_stuck"]:
        fix = "Retry, skip or decide the earlier one on the hub, on the route's page."
        says = "the delivery waits behind an earlier one that failed or waits for approval"
        return [Finding(Level.ERROR, "delivery-behind", where, says, fix)]
    return []


def _waits(hold: Json) -> tuple[str, str]:
    """What a change that waits is said to wait for, and what to do."""
    if hold["waits_for"] == "earlier":
        return "waits behind an earlier change of it", "Decide the earlier change on the hub's Holds page."
    if hold["waits_for"] == "parent":
        return "waits for its parent's record", "It is sent once the parent route has sent that record."
    rule = f": {hold['rule']}" if hold["rule"] else ""
    return f"waits for approval{rule}", "Approve or reject it on the hub's Holds page."


def _since(record: Json) -> str:
    """How a finding about the record starts, when it was there before the run."""
    return "" if record["is_of_run"] else "from before this run: "


def _record_findings(where: str, aside: list[Json], holds: list[Json]) -> list[Finding]:
    """Each record set aside, and each change that waits, as a warning."""
    fix = "Correct the record at the source; or correct what refuses it, then send it again on the hub's page of the route."
    found = [
        Finding(
            Level.WARNING, "set-aside", where, f"{_since(each)}record {each['key']} is set aside: {each['reason']}", fix
        )
        for each in aside
    ]
    waiting = [(f"{_since(each)}the {each['op']} of record {each['key']}", *_waits(each)) for each in holds]
    return found + [Finding(Level.WARNING, "held", where, f"{what} {says}", do) for what, says, do in waiting]


def _other_findings(where: str, others: list[Json], env: str) -> list[Finding]:
    """What a person has to do about the route's deliveries of earlier runs, so a destination not up to date is never called fine.

    One that only waits behind another is not said: the one in front is.
    """
    return [
        replace(found, message=f"from before this run: {found.message}")
        for each in others
        if not each["is_stuck"]
        for found in _delivery_findings(where, each, env)
    ]


def _route_line(name: str, parts: list[Json]) -> str:
    """What the route did in the runs, in a line."""
    received = sum(int(each["received"]) for each in parts)
    aside, held = (max(int(each[key]) for each in parts) for key in ("set_aside_count", "hold_count"))
    states = [str(each["state"]) for part in parts for each in part["deliveries"]]
    more = sum(int(part["delivery_count"]) for part in parts) - len(states)
    said = ", ".join(states) + (f" and {more} more" if more > 0 else "")
    return f"{name}: received {received}, set aside {aside}, held {held}; deliveries: {said or 'nothing to deliver'}."


def _once(parts: list[Json], name: str) -> list[Json]:
    """What the runs' lists `name` hold, each once: a run's own before the same one seen by another run."""
    found = [cast(Json, each) for part in parts for each in part[name]]
    return list({each["id"]: each for each in sorted(found, key=lambda each: each.get("is_of_run", False))}.values())


def _say_route(report: Report, name: str, parts: list[Json], env: str) -> Json:
    """Puts the route's line and findings into `report`; gives it as the JSON answer has it."""
    where = f"route {name}"
    report.lines.append(_route_line(name, parts))
    whole_state = max(int(part["first_received"]) for part in parts)
    if whole_state:
        report.lines.append(f"{name}: new in this version, so it was first sent every record: received {whole_state}.")
    deliveries = [cast(Json, each) for part in parts for each in part["deliveries"]]
    mine = {each["id"] for each in deliveries}  # another of the runs' is not from before
    others = [each for each in _once(parts, "others") if each["id"] not in mine]
    aside, holds = _once(parts, "set_aside"), _once(parts, "holds")
    for finding in [found for each in deliveries for found in _delivery_findings(where, each, env)]:
        report.add(finding)
    for finding in _other_findings(where, others, env):
        report.add(finding)
    for finding in _record_findings(where, aside, holds):
        report.add(finding)
    return {
        "name": name,
        "received": sum(int(part["received"]) for part in parts) + whole_state,
        "set_aside": [{"key": each["key"], "reason": each["reason"]} for each in aside],
        "holds": [{"key": each["key"], "op": each["op"], "reason": each["rule"] or _waits(each)[0]} for each in holds],
        "deliveries": [{"state": each["state"], "reason": each["error"] or each["reason"]} for each in deliveries],
    }


def _say_runs(report: Report, flow: str, runs: list[Json], env: str) -> None:
    """Puts what the flow's runs did into `report`: their counts, each route's line, and what a person has to do."""
    counts = _added_up(runs)
    at_read = _once(runs, "set_aside_at_read")  # each run over a slice names those of the whole dataset
    counts["set_aside"] -= sum(len(run["set_aside_at_read"]) for run in runs) - len(at_read)
    of_runs = "" if len(runs) == 1 else f" in {plural(len(runs), 'run')}"
    report.lines.append(
        f"ran the flow {flow}{of_runs}: read {counts['read']}, added {counts['added']}, changed {counts['changed']}, "
        f"unchanged {counts['unchanged']}, deleted {counts['deleted']}, set aside {counts['set_aside']}, "
        f"held {counts['held']}."
    )
    for run in runs:
        for finding in _failed_work(run):
            report.add(finding)
    for finding in _record_findings(f"flow {flow}", at_read, []):
        report.add(finding)
    parts: dict[str, list[Json]] = {}
    for route in (cast(Json, each) for run in runs for each in run["routes"]):
        parts.setdefault(str(route["name"]).split(".", 1)[1], []).append(route)
    routes = [_say_route(report, name, found, env) for name, found in parts.items()]
    report.data = {"flow": flow, "counts": counts, "routes": routes, "runs": [run["id"] for run in runs]}
