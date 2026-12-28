"""`fcon check`: every finding about the project, offline, in one report (R1.5; design decision 5).

Reads the project's files, imports its package's declarations (running no flow, connecting
nowhere, reading no secret) and lists every finding: the files' own (`file_checks`) and the
declarations' (`declared_checks`), and a dataset transform changed since the last build without
a new transform version (`transform_versions`). An import that fails is one finding; the file
checks still run. `fcon build` runs the same check first.

With `--env <name>` (server-commands, design decision 6) it then sends the environment the
package's catalog and the names of the settings `fcon.toml` gives values, and adds the server's
findings: names another package declares there, and settings with no value there. A setting
with no value is then the environment's to judge, so the offline warning for it gives way.
"""

from pathlib import Path
from typing import cast

from fcon_cli.api_client import call
from fcon_cli.environments import Environment
from fcon_cli.problems import Level
from fcon_cli.project import declared_checks, file_checks, transform_versions
from fcon_cli.project.findings import Finding, Report, UsedWronglyError, plural
from fcon_cli.project.layout import Project, declarations, load, require_root, settings_tables
from fcon_sdk import Declarations, FlowCodeError, catalog_definitions

WITHOUT_VALUE = "setting-without-value"


def _named(kind: str, names: list[str]) -> str:
    """The names in words: "the flow orders-sync", "the flows a and b", "no flow"."""
    if not names:
        return f"no {kind}"
    if len(names) == 1:
        return f"the {kind} {names[0]}"
    return f"the {kind}s {', '.join(names[:-1])} and {names[-1]}"


def _package_name_findings(project: Project, report: Report) -> bool:
    """Whether the catalog can take the package's name; adds a finding when it cannot."""
    try:
        catalog_definitions(Declarations((), (), ()), package=project.package, version=project.version)
    except FlowCodeError as err:
        report.add_error(err)
        return False
    return True


def _declared(project: Project, report: Report) -> Declarations | None:
    """The package's declarations, or None with the import's or a declaration's error as a finding."""
    try:
        return declarations(project)
    except FlowCodeError as err:
        report.add_error(err)
        return None


def check_into(report: Report, start: Path) -> tuple[Project, Declarations | None]:
    """Checks the project found from `start`, adding every finding to `report`; gives the project and its declarations.

    Raises `UsedWronglyError` when there is no project here.
    """
    project = load(require_root(start), report)
    for findings in (
        file_checks.contract_findings(project),
        file_checks.literal_secret_findings(project),
        file_checks.ignore_findings(project),
    ):
        for finding in findings:
            report.add(finding)
    if not project.package:
        return project, None
    named = _package_name_findings(project, report)
    declared = _declared(project, report)
    if declared is not None:
        for finding in declared_checks.declared_findings(declared, settings_tables(project.project_file)):
            report.add(finding)
        if named:  # else there is no catalog to compare the transforms in
            try:
                for finding in transform_versions.transform_findings(project, declared):
                    report.add(finding)
            except FlowCodeError as err:  # what the catalog refuses, such as two datasets sharing a webhook secret
                report.add_error(err)
    return project, declared


def _closing(report: Report) -> str:
    """The check's last line: whether it passes, and with how many errors or warnings."""
    errors, warnings = report.count(Level.ERROR), report.count(Level.WARNING)
    if errors:
        return f"the check fails with {plural(errors, 'error')}."
    return f"the check passes with {plural(warnings, 'warning')}." if warnings else "the check passes."


def _check_against(report: Report, project: Project, declared: Declarations, environment: Environment) -> None:
    """Adds what `environment` finds wrong with the project to `report`; a call that fails stops the report there.

    Nothing is asked for a package the catalog refuses, which is a finding of the report already.
    """
    try:
        catalog = catalog_definitions(declared, package=project.package, version=project.version)
    except FlowCodeError:
        return
    given = {
        f"{project.package}.{name}": sorted(values) for name, values in settings_tables(project.project_file).items()
    }
    body: dict[str, object] = {
        "catalog": catalog,
        "settings": given,
    }
    try:
        answer = call(environment, "POST", "/api/v1/check", body)
    except UsedWronglyError as err:
        report.stop(err)
        return
    report.findings = [each for each in report.findings if each.code != WITHOUT_VALUE]
    for each in cast(list[dict[str, str]], answer.get("findings", [])):
        report.add(Finding(Level(each["level"]), each["code"], each["where"], each["message"], each["fix"]))
    report.data["environment"] = environment.name


def check(start: Path, against: Environment | None = None) -> Report:
    """`fcon check`: the report of the project found from `start`, with what it declares; `against` an environment too."""
    report = Report("check")
    project, declared = check_into(report, start)
    flows = [flow.name for flow in declared.flows] if declared else []
    report.data = {
        "package": project.package,
        "version": project.version,
        "flows": flows,
        "datasets": [dataset.name for dataset in declared.datasets] if declared else [],
        "routes": [route.local_name for route in declared.routes] if declared else [],
    }
    if declared is not None:
        report.lines.append(f"checked {project.package} {project.version}: {_named('flow', flows)}.")
    if against is not None and declared is not None:
        _check_against(report, project, declared, against)
    report.closing = _closing(report)
    return report
