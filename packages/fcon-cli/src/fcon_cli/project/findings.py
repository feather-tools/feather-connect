"""Findings, and the one report every project command gives (#49 point 7; design decision 4; ADR 0027).

A finding is `{level, code, where, message, fix}`: a `FlowCodeError` with its level. A report
holds a command's findings, the lines it says, and its own data for JSON. In text it is printed
through the error helper (`fcon_cli.problems.Problem`, convention 2); with `--json` as one JSON
object whose form `docs/project-commands.md` documents (fields are only ever added; removing or
renaming one raises `SCHEMA`); a command used wrongly says why in its `error` (`what`, `do`), as
every command's JSON answer does (#209 candidate 5). The values in `hidden` (the token `fcon dev` calls with) are printed as
`****` wherever they appear, in text and in JSON. The exit code is 0 when no finding is an error, 1 when one is,
and 2 when the command was used wrongly. A finding never carries a secret's value.
"""

import json
from dataclasses import dataclass, field
from typing import TextIO, cast

from fcon_cli.problems import Level, Problem
from fcon_sdk import FlowCodeError

SCHEMA = 1  # the JSON form's version (docs/project-commands.md)
MASK = "****"
FINE = 0
FAILING = 1
USED_WRONGLY = 2


@dataclass(frozen=True)
class Finding:
    """One thing a command found: how serious, what kind (`code`), where, what is wrong, and how to fix it."""

    level: Level
    code: str
    where: str
    message: str
    fix: str

    @classmethod
    def of(cls, err: FlowCodeError, level: Level = Level.ERROR) -> Finding:
        """The finding a flow library's error is, at `level`."""
        return cls(level, err.code, err.where, err.message, err.fix)

    def problem(self) -> Problem:
        """The finding as the error helper prints it: where, what and its code, then the fix."""
        return Problem(self.level, f"{self.where}: {self.message} [{self.code}].", (self.fix,))

    def error_json(self) -> dict[str, dict[str, str]]:
        """The finding as the `error` of a command it stopped: what is wrong and what to do."""
        return {"error": {"what": self.message, "do": self.fix}}

    def as_json(self) -> dict[str, str]:
        """The finding as the JSON form spells it."""
        return {
            "level": str(self.level),
            "code": self.code,
            "where": self.where,
            "message": self.message,
            "fix": self.fix,
        }


class UsedWronglyError(Exception):
    """A command used wrongly (a bad argument, no project, an unknown flow): it stops with this finding, exit 2."""

    def __init__(self, code: str, where: str, message: str, fix: str) -> None:
        super().__init__(f"{where}: {message}")
        self.finding = Finding(Level.ERROR, code, where, message, fix)


def plural(count: int, word: str) -> str:
    """A count and its word: "1 error", "2 errors"."""
    return f"{count} {word}{'' if count == 1 else 's'}"


def _masked(value: object, hidden: tuple[str, ...]) -> object:
    """`value` with every hidden text in its strings, at any depth, printed as `MASK`."""
    if isinstance(value, str):
        for each in hidden:
            value = value.replace(each, MASK)
        return value
    if isinstance(value, dict):
        return {key: _masked(item, hidden) for key, item in cast(dict[str, object], value).items()}
    if isinstance(value, list):
        return [_masked(item, hidden) for item in cast(list[object], value)]
    return value


@dataclass
class Report:
    """What one command found and did: its findings, the lines it says, its data for JSON, and its closing line."""

    command: str
    findings: list[Finding] = field(default_factory=list[Finding])
    lines: list[str] = field(default_factory=list[str])
    data: dict[str, object] = field(default_factory=dict[str, object])
    closing: str | None = None
    used_wrongly: bool = False
    hidden: tuple[str, ...] = ()
    stopped_by: Finding | None = None  # the finding of the command's being used wrongly

    def add(self, finding: Finding) -> None:
        """Adds a finding."""
        self.findings.append(finding)

    def add_error(self, err: FlowCodeError) -> None:
        """Adds the flow library's error as an error finding."""
        self.add(Finding.of(err))

    def stop(self, err: UsedWronglyError) -> None:
        """Records that the command was used wrongly, with the reason as its finding."""
        self.add(err.finding)
        self.used_wrongly = True
        self.stopped_by = err.finding

    def count(self, level: Level) -> int:
        """How many findings are of `level`."""
        return sum(1 for each in self.findings if each.level is level)

    @property
    def ok(self) -> bool:
        """Whether no finding is an error."""
        return self.count(Level.ERROR) == 0

    @property
    def exit_code(self) -> int:
        """2 when used wrongly, 1 when a finding is an error, else 0 (warnings included)."""
        if self.used_wrongly:
            return USED_WRONGLY
        return FINE if self.ok else FAILING

    def as_json(self) -> dict[str, object]:
        """The report as the JSON form spells it."""
        return {
            "schema": SCHEMA,
            "command": self.command,
            "ok": self.ok,
            "exit_code": self.exit_code,
            "findings": [each.as_json() for each in self.findings],
            **({} if self.stopped_by is None else self.stopped_by.error_json()),
            **self.data,
        }

    def print(self, out: TextIO, *, as_json: bool) -> None:
        """Prints the report on `out`: one JSON object, or its lines, its findings and its closing line."""
        hidden = tuple(each for each in self.hidden if each)
        if as_json:
            print(json.dumps(_masked(self.as_json(), hidden), ensure_ascii=False), file=out)
            return
        texts = [*self.lines, *(finding.problem().text() for finding in self.findings)]
        for text in [*texts, *([self.closing] if self.closing else [])]:
            print(_masked(text, hidden), file=out)
