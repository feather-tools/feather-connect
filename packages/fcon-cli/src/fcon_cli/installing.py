"""`fcon install`, `fcon withdraw` and `fcon uninstall` (package-install, design decision 5; spec: package-install).

Server commands (`fcon_cli.server_commands`): each posts to the environment's API
(`fcon_cli.api_client.call`) and says what the server did. `install` asks for the version named,
or the newest (`--trial` lets a trial version be chosen), waits while the server waits for the
outcome, and says: installed, with its checksum and publisher (and that it was chosen when none
was named), already installed, waiting for a worker, or still installing; a refused version is a
finding with the server's check, problem and fix, exit code 2. `withdraw` and `uninstall` send
the reason; withdrawing the switched-on version says it stays on (package-switch). `install_after_publish` is `fcon publish --install`'s second step: a token that may
only publish is told that installing needs an operator, and the command still ends well, since
the publish it was given worked. The rules are the server's.
"""

from typing import cast
from urllib.parse import quote

from fcon_cli.api_client import call
from fcon_cli.environments import Environment
from fcon_cli.project.findings import Report, UsedWronglyError, plural

INSTALL_WAIT_S = 120.0  # seconds a read may take: the server answers within 45 (package-install, decision 5)


def _path(package: str, *rest: str) -> str:
    """The API's path of the package, then `rest`, each part quoted."""
    return "/".join(["/api/v1/packages", quote(package, safe=""), *(quote(each, safe="") for each in rest)])


def _said(env: Environment, answer: dict[str, object]) -> list[str]:
    """What the install's answer says, line by line; raises `UsedWronglyError` for a refused version."""
    named = f"{answer['package']} {answer['version']}"
    checksum, publisher = answer["checksum"], answer["published_by"]
    if answer["state"] == "refused":
        refusal = cast(dict[str, object], answer["refusal"])
        raise UsedWronglyError(f"install-{refusal['check']}", named, str(refusal["problem"]), str(refusal["fix"]))
    if answer["already"]:
        return [f"{named} is already installed, checksum {checksum}"]
    lines: list[str] = []
    if answer["chosen"]:
        lines.append(f"chose {named}, the newest not withdrawn, checksum {checksum}, published by {publisher}")
    if answer["state"] == "installed":
        return [
            *lines,
            f"installed {named}" if lines else f"installed {named}, checksum {checksum}, published by {publisher}",
        ]
    if answer["waiting_for_worker"]:
        return [*lines, f"installing {named}: waiting for a worker"]
    again = f"fcon install {answer['package']} {answer['version']} --env {env.name}"
    return [*lines, f"{named} is still installing: run {again} again to see its state"]


def install(env: Environment, report: Report, package: str, version: str | None, *, trial: bool) -> None:
    """`fcon install`: the version, or the newest, installed on `env`; says where it stands.

    An answer of another shape raises `KeyError` or `TypeError`, which the server commands say is
    an unexpected answer.
    """
    body: dict[str, object] = {"version": version, "trial": trial}
    answer = call(env, "POST", _path(package, "install"), body, timeout_s=INSTALL_WAIT_S)
    report.data = answer
    report.lines += _said(env, answer)


def install_after_publish(env: Environment, report: Report, package: str, version: str) -> None:
    """`fcon publish --install`'s second step: installs what was published, or says who may when the token may not."""
    try:
        install(env, report, package, version, trial=False)
    except UsedWronglyError as err:
        if err.finding.code != "not-allowed":
            raise
        command = f"fcon install {package} {version} --env {env.name}"
        report.lines.append(
            f"installing {package} {version} needs an operator: {err.finding.message}; an operator runs {command}"
        )


def withdraw(env: Environment, report: Report, package: str, version: str, reason: str | None) -> None:
    """`fcon withdraw`: the version withdrawn on `env`, with the reason; says whether its file went."""
    answer = call(env, "POST", _path(package, version, "withdraw"), {"reason": reason})
    report.data = answer
    named = f"{answer['package']} {answer['version']}"
    if answer.get("switched_on"):
        report.lines.append(
            f"withdrew {named}: it stays switched on, running a withdrawn version; switch {answer['package']} to"
            f" another version: fcon switch {answer['package']} <version> --env {env.name}"
        )
    elif answer["already"]:
        report.lines.append(f"{named} is already withdrawn")
    elif answer["file_removed"]:
        libraries = int(cast(int, answer["libraries_removed"]))
        unused = f", and {plural(libraries, 'library wheel')} no kept version uses" if libraries else ""
        report.lines.append(f"withdrew {named}: its file is removed{unused}")
    else:
        report.lines.append(f"withdrew {named}: it stays installed, and no install chooses it")


def uninstall(env: Environment, report: Report, package: str, version: str, reason: str | None) -> None:
    """`fcon uninstall`: the version uninstalled on `env`, with the reason; says what stays."""
    answer = call(env, "POST", _path(package, version, "uninstall"), {"reason": reason})
    report.data = answer
    named = f"{answer['package']} {answer['version']}"
    if answer["file_removed"]:
        report.lines.append(f"uninstalled {named}: it is withdrawn, so its file is removed")
    else:
        report.lines.append(f"uninstalled {named}: its catalog, runs and data stay, and it can be installed again")
