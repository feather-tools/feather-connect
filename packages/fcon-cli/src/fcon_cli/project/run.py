"""`fcon run <flow>`: the flow run once on the developer's machine, in memory (R1.4; #49 point 6; design decision 6).

The flow runs with the connectors its code declares, in a new in-memory engine (so every run is
a first run), with the project's settings and the local file's laid over them, and the secrets
from the environment or `fcon.local.toml`. A connector whose package signs in is
signed in first, in this process, and given only what its calls send (`local_sign_in`). The report gives the counts, and per route what was
received, set aside and held, and each delivery's state. A failed read or delivery is an error;
a record set aside or a hold is a warning. The secrets' values and the access tokens are masked
in all it prints, since a connector's error or traceback may hold one.
"""

from collections.abc import Mapping
from pathlib import Path

from fcon_cli.problems import Level
from fcon_cli.project.declared_checks import connectors, secret_names
from fcon_cli.project.findings import Finding, Report, UsedWronglyError
from fcon_cli.project.layout import Project, importing, load, require_root, run_values, secret_values
from fcon_cli.project.local_sign_in import hidden_texts, sign_in
from fcon_cli.settings import sign_in_allow_http
from fcon_sdk import Declarations, Flow, FlowCodeError, import_declarations
from fcon_sdk.engine import EngineSettings, MemoryEngine, RunResult


def _flow_named(project: Project, declared: Declarations, name: str) -> Flow:
    """The package's flow of that name; raises `UsedWronglyError` naming the flows it has."""
    found = next((flow for flow in declared.flows if flow.name == name), None)
    if found is not None:
        return found
    names = [flow.name for flow in declared.flows]
    raise UsedWronglyError(
        "no-such-flow",
        f"project {project.package}",
        f"the project has no flow {name}",
        f"Name one of its flows: {', '.join(names)}."
        if names
        else "It has none yet; start one with: fcon new flow <name>",
    )


def _route_findings(route: str, result: RunResult) -> list[Finding]:
    """The route's records set aside, its holds, and its failed deliveries, as findings."""
    where = f"route {route}"
    findings = [
        Finding(
            Level.WARNING,
            "set-aside",
            where,
            f"record {each.key} is set aside: {each.reason}",
            "Correct the record at the source, or what refuses it; the next run sends it.",
        )
        for each in result.set_aside(route)
    ]
    findings += [
        Finding(
            Level.WARNING,
            "held",
            where,
            f"the {each.op} of record {each.key} waits for approval: {each.reason}",
            "Nothing is sent until a person approves it, on the server.",
        )
        for each in result.holds(route)
    ]
    findings += [
        Finding(
            Level.ERROR,
            "delivery-failed",
            where,
            f"the delivery failed: {each.reason}",
            "Correct the destination or its settings, then run again.",
        )
        for each in result.deliveries(route)
        if each.state == "failed"
    ]
    return findings


def _say(report: Report, flow: Flow, result: RunResult) -> None:
    """Puts the run's counts, each route's line and findings, and its data into `report`."""
    counts = result.counts
    report.lines.append(
        f"ran the flow {flow.name}: read {counts.read}, added {counts.added}, changed {counts.changed}, "
        f"unchanged {counts.unchanged}, deleted {counts.deleted}, set aside {counts.set_aside}, held {counts.held}."
    )
    if result.read_failure is not None:
        report.add(
            Finding(
                Level.ERROR,
                "read-failed",
                f"dataset {flow.dataset.name}",
                result.read_failure,  # it says itself that the read failed or crashed
                "Correct the source or its settings, then run again.",
            )
        )
    routes: list[dict[str, object]] = []
    for route in (each.local_name for each in flow.routes):
        states = ", ".join(each.state for each in result.deliveries(route)) or "nothing to deliver"
        report.lines.append(
            f"{route}: received {len(result.received(route))}, set aside {len(result.set_aside(route))}, "
            f"held {len(result.holds(route))}; deliveries: {states}."
        )
        for finding in _route_findings(route, result):
            report.add(finding)
        routes.append(
            {
                "name": route,
                "received": len(result.received(route)),
                "set_aside": [{"key": each.key, "reason": each.reason} for each in result.set_aside(route)],
                "holds": [{"key": each.key, "op": each.op, "reason": each.reason} for each in result.holds(route)],
                "deliveries": [{"state": each.state, "reason": each.reason} for each in result.deliveries(route)],
            }
        )
    report.data = {"flow": flow.name, "counts": vars(counts), "routes": routes}


def _engine(project: Project, flow: Flow, declared: Declarations, environ: Mapping[str, str]) -> MemoryEngine:
    """A new in-memory engine with the run's settings values, the secrets the flow's connectors name, and their sign-ins.

    Each connector that signs in is signed in now; raises `FlowCodeError` when one cannot be.
    """
    used = {flow.dataset.name, *(route.local_name for route in flow.routes)}
    found = {name: each for name, each in connectors(declared).items() if name in used}
    names = {secret for each in found.values() for secret in secret_names(each)}
    values, secrets = run_values(project), secret_values(names, project, environ)
    allow_http = sign_in_allow_http(environ)
    sign_ins = {
        name: signed
        for name, each in found.items()
        if (signed := sign_in(each, values.get(name, {}), secrets, allow_http=allow_http)) is not None
    }
    return MemoryEngine(settings=EngineSettings(values=values, secrets=secrets, sign_ins=sign_ins))


def run(start: Path, name: str, environ: Mapping[str, str]) -> Report:
    """`fcon run <name>`: the report of one run of the flow, in the project found from `start`.

    Raises `UsedWronglyError` when there is no project here or no flow of that name.
    """
    report = Report("run")
    project = load(require_root(start), report)
    if not report.ok or not project.package:
        return report
    try:
        with importing(project):
            declared = import_declarations(project.module)
            flow = _flow_named(project, declared, name)
            engine = _engine(project, flow, declared, environ)
            signed_in = (text for each in engine.settings.sign_ins.values() for text in hidden_texts(each))
            report.hidden = (*engine.settings.secrets.values(), *signed_in)
            result = engine.run(flow)
    except FlowCodeError as err:
        report.add_error(err)
        return report
    _say(report, flow, result)
    return report
