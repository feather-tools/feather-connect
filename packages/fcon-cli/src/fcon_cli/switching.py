"""`fcon switch` and `fcon packages` (package-switch, design decision 7; spec: package-switch).

Server commands (`fcon_cli.server_commands`): `switch` posts to the environment's API
(`fcon_cli.api_client.call`) a version to switch the package to, or `--cancel` or `--restart`
for its switch, with the reason, and says where the package stands: switching (the version on
serves until a worker has started the new one, or waiting for a worker), already on, cancelled.
`packages` lists each package's switched-on version and checksum, its switch in progress or
failed, and a switched-on version that was withdrawn. The rules are the server's.
"""

import io
from typing import Any, cast
from urllib.parse import quote

from fcon_cli.api_client import call
from fcon_cli.environments import Environment
from fcon_cli.project.findings import Report, UsedWronglyError
from fcon_cli.table import print_table

HEADINGS = ("PACKAGE", "SWITCHED ON", "CHECKSUM", "STATE")

type Json = dict[str, Any]


def _asked(version: str | None, *, cancel: bool, restart: bool) -> dict[str, object]:
    """The switch's body without its reason; raises `UsedWronglyError` unless exactly one of the three is given."""
    if [version is not None, cancel, restart].count(True) != 1:
        raise UsedWronglyError(
            "switch-asked-wrongly",
            "fcon switch",
            "give the version to switch to, or --cancel, or --restart",
            "Run: fcon switch <package> <version> --env <name>, or fcon switch <package> --cancel --env <name>.",
        )
    if version is not None:
        return {"version": version}
    return {"cancel": True} if cancel else {"restart": True}


def _said(env: Environment, answer: Json) -> str:
    """What the switch's answer says of the package."""
    package, live, target = answer["package"], answer["live"], answer["target"]
    if answer["already"]:
        return f"{package} {live} is already switched on"
    if answer["state"] == "none":
        stays = f"{live} stays switched on" if live else "no version is switched on"
        return f"cancelled the switch of {package}: {stays}"
    moving = f"switching {package} from {live} to {target}" if live else f"switching {package} to {target}"
    if answer["waiting_for_worker"]:
        return f"{moving}: waiting for a worker"
    serving = f"{live} serves" if live else "nothing serves"
    return f"{moving}: {serving} until a worker has started {target}; fcon packages --env {env.name} shows it"


def switch(  # noqa: PLR0913  # where, what to say, the package, and one of a version, cancel or restart, with why
    env: Environment,
    report: Report,
    package: str,
    version: str | None,
    *,
    cancel: bool,
    restart: bool,
    reason: str | None,
) -> None:
    """`fcon switch`: the package switched to `version`, or its switch cancelled or restarted, on `env`; says where it stands.

    An answer of another shape raises `KeyError` or `TypeError`, which the server commands say is
    an unexpected answer.
    """
    body = _asked(version, cancel=cancel, restart=restart) | {"reason": reason}
    answer = call(env, "POST", f"/api/v1/packages/{quote(package, safe='')}/switch", body)
    report.data = answer
    report.lines.append(_said(env, answer))


def _state(listed: Json) -> str:
    """A package's state in words: running a withdrawn version, its switch in progress, or its failed switch."""
    said: list[str] = ["running a withdrawn version"] if listed["live_withdrawn"] else []
    if listed["state"] == "switching":
        said.append(f"switching to {listed['target']}")
    elif listed["state"] == "failed":
        said.append(f"failed to switch to {listed['target']}: {listed['last_error']}")
    return "; ".join(said)


def packages(env: Environment, report: Report) -> None:
    """`fcon packages`: each package of `env`, its switched-on version and checksum, and its switch."""
    listed = cast(list[Json], call(env, "GET", "/api/v1/packages")["packages"])
    report.data = {"packages": listed}
    if not listed:
        report.closing = "no packages published."
        return
    rows = [(each["package"], each["live"] or "none", each["checksum"] or "", _state(each)) for each in listed]
    report.lines += _table([HEADINGS, *rows])


def _table(rows: list[tuple[str, ...]]) -> list[str]:
    """The rows as the command line prints a table, a line each, the headings first."""
    out = io.StringIO()
    print_table(rows, out)
    return out.getvalue().splitlines()
