"""The check's findings about the project's own files: the contract, literal secrets, the git-ignore entry (design decision 5).

`fcon.toml` is kept in git, so a secret's value there is an error: a `[secrets]` table, or an
address holding a password. A finding names the key, never the value. A value for a field that
is a `Secret` is the settings' own finding (`declared_checks`).
"""

import re
from pathlib import Path

from fcon_cli.problems import Level
from fcon_cli.project.findings import Finding
from fcon_cli.project.layout import PROJECT_FILE, Project, Table
from fcon_cli.settings import ENV_FILE
from fcon_sdk import CONTRACT, FlowCodeError, check_contract

_ADDRESS_WITH_PASSWORD = re.compile(r"://[^/\s:@]+:[^/\s@]+@")
_MOVE_IT = (
    "Never write a secret's value in the project's settings: set it on the hub, on the connection's page "
    "or with fcon connections set-secret, where it is kept encrypted."
)


def contract_findings(project: Project) -> list[Finding]:
    """The contract `fcon.toml` states: missing, not a number, or one this flow library does not support."""
    stated = project.project_file.get("contract")
    if stated is None or isinstance(stated, bool) or not isinstance(stated, int):
        return [
            Finding(
                Level.ERROR,
                "contract-missing",
                PROJECT_FILE,
                f"{PROJECT_FILE} does not say which contract of the flow library the package is written for",
                f"Add contract = {CONTRACT} at the top of {PROJECT_FILE}.",
            )
        ]
    try:
        check_contract(project.package or project.root.name, stated)
    except FlowCodeError as err:
        return [Finding.of(err)]
    return []


def _addresses_with_passwords(table: Table, at: str) -> list[str]:
    """The dotted keys under `at` whose text is an address holding a password, at any depth."""
    found: list[str] = []
    for key, value in table.items():
        where = f"{at}.{key}" if at else key
        if isinstance(value, dict):
            found += _addresses_with_passwords(value, where)  # pyright: ignore[reportUnknownArgumentType]
        elif isinstance(value, str) and _ADDRESS_WITH_PASSWORD.search(value):
            found.append(where)
    return found


def literal_secret_findings(project: Project) -> list[Finding]:
    """Each secret's value written in `fcon.toml`: its `[secrets]` table, and every address with a password."""
    findings: list[Finding] = []
    secrets = project.project_file.get("secrets")
    if isinstance(secrets, dict):
        for name in secrets:  # pyright: ignore[reportUnknownVariableType]
            findings.append(
                Finding(
                    Level.ERROR,
                    "literal-secret",
                    f"{PROJECT_FILE} [secrets]",
                    f"{PROJECT_FILE}, which is kept in git, holds the value of the secret {name}",
                    _MOVE_IT,
                )
            )
    for key in _addresses_with_passwords(project.project_file, ""):
        findings.append(
            Finding(
                Level.ERROR,
                "literal-secret",
                f"{PROJECT_FILE} {key}",
                f"{key} in {PROJECT_FILE}, which is kept in git, is an address with a password in it",
                _MOVE_IT,
            )
        )
    return findings


def _ignored(root: Path) -> bool:
    """Whether the project's `.gitignore` has a line for `.env`."""
    path = root / ".gitignore"
    if not path.is_file():
        return False
    lines = {line.strip() for line in path.read_text(encoding="utf-8", errors="replace").splitlines()}
    return bool(lines & {ENV_FILE, f"/{ENV_FILE}"})


def ignore_findings(project: Project) -> list[Finding]:
    """A warning when `.env` is there and the project's `.gitignore` does not name it."""
    if not (project.root / ENV_FILE).is_file() or _ignored(project.root):
        return []
    return [
        Finding(
            Level.WARNING,
            "env-file-not-ignored",
            ENV_FILE,
            f"{ENV_FILE} may hold your token for a server, and .gitignore does not name it",
            f"Add the line {ENV_FILE} to .gitignore.",
        )
    ]
