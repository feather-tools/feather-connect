"""The project commands' parser and dispatch: `fcon new`, `check`, `run`, `dev`, `test` and `build`, each with `--json`.

`fcon_cli.main` adds these parsers and hands a parsed project command here; each command gives
a report, printed as text or JSON, whose exit code the command ends with. A command used wrongly
becomes a report with its one finding and exit code 2, in JSON too.
"""

import argparse
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, TextIO

from fcon_cli import dev_loop
from fcon_cli.environments import environment
from fcon_cli.project.build import build
from fcon_cli.project.check import check
from fcon_cli.project.findings import Report, UsedWronglyError
from fcon_cli.project.from_template import from_template, installed_templates
from fcon_cli.project.new import new
from fcon_cli.project.run import run
from fcon_cli.project.tests_command import run_tests

COMMANDS = ("new", "check", "run", "dev", "test", "build")
LONGEST_WAIT_S = 3600  # what `fcon dev --timeout` takes at most
JSON_HELP = "answer with one JSON object (docs/project-commands.md)"


def _seconds(text: str) -> float:
    """`--timeout`: a whole number of seconds from 1 to `LONGEST_WAIT_S`; argparse refuses anything else."""
    if not (text.isascii() and text.isdigit()) or not 1 <= int(text) <= LONGEST_WAIT_S:
        raise argparse.ArgumentTypeError(f"not a number of seconds from 1 to {LONGEST_WAIT_S}: {text}")
    return float(text)


def _add_dev_parser(commands: Any) -> None:
    """Adds `dev` (dev-loop, design decision 1)."""
    dev_parser = commands.add_parser(
        "dev", help="try a flow on your own hub: build, publish, install, switch, run, and show what arrived"
    )
    dev_parser.add_argument("flow", help="the flow's name, such as orders-sync")
    dev_parser.add_argument(
        "--env",
        default=dev_loop.DEFAULT_ENVIRONMENT,
        help="your hub's name, a server on this machine (default: %(default)s; docs/project-commands.md)",
    )
    dev_parser.add_argument(
        "--timeout",
        type=_seconds,
        default=dev_loop.TIMEOUT_S,
        metavar="SECONDS",
        help="the longest wait for each of the install, the switch and the run (default: 300)",
    )
    dev_parser.add_argument(
        "--bundle", action="store_true", help="carry every library's wheels, for a hub that reaches no package index"
    )


def add_parsers(commands: Any) -> None:
    """Adds `new`, `check`, `run`, `dev`, `test` and `build` to the command line's subcommands."""
    new_parser = commands.add_parser(
        "new", help="start a new flow or connector, and the project when there is none; or a project from a template"
    )
    new_parser.add_argument("kind", nargs="?", choices=["flow", "connector"], help="what to start")
    new_parser.add_argument("name", nargs="?", help="its name: a letter, then up to 63 of a-z, 0-9, - and _")
    new_parser.add_argument(
        "--template",
        help="start the project from this template instead, such as erp-materials-to-pos (no kind or name)",
    )
    new_parser.add_argument("--package", help="the new project's package name (default: the folder's name)")
    check_parser = commands.add_parser(
        "check", help="check the project without running it: every finding, with how to fix it"
    )
    check_parser.add_argument("--env", help="check it against this environment too (docs/server-commands.md)")
    run_parser = commands.add_parser("run", help="run a flow once on this machine, in memory, with fcon.local.toml")
    run_parser.add_argument("flow", help="the flow's name, such as orders-sync")
    _add_dev_parser(commands)
    commands.add_parser("test", help="run the project's tests with pytest; other arguments go to pytest")
    build_parser = commands.add_parser(
        "build", help="check the project, then build its package file, wheel and catalog file into dist/"
    )
    build_parser.add_argument(
        "--bundle",
        action="store_true",
        help="carry every library's wheels in the package file, for a server that reaches no package index",
    )
    for name in COMMANDS:
        commands.choices[name].add_argument("--json", action="store_true", help=JSON_HELP)


def _new(args: argparse.Namespace, cwd: Path) -> Report:
    """`fcon new flow|connector <name>`, or `fcon new --template <name>`; `UsedWronglyError` for anything between."""
    if args.template is not None and args.kind is None:
        return from_template(cwd, args.template, args.package, installed_templates())
    if args.template is None and args.name is not None:
        return new(cwd, args.kind, args.name, args.package)
    raise UsedWronglyError(
        "usage",
        "fcon new",
        "fcon new takes what to start and its name, or --template alone",
        "Give either: fcon new flow|connector <name>, or: fcon new --template <name>.",
    )


def _dev(args: argparse.Namespace, cwd: Path, environ: Mapping[str, str]) -> Report:
    """`fcon dev <flow>`: one try on the developer's own hub, each step said on stderr as it starts, but in JSON."""

    def say(step: str) -> None:
        """Says the step, so a wait of minutes is not silent."""
        if not args.json:
            print(f"{step} ...", file=sys.stderr, flush=True)

    report = Report("dev")
    asked = dev_loop.Try(args.flow, args.timeout, args.bundle)
    try:
        dev_loop.try_flow(report, cwd, environment(args.env, cwd, environ), asked, dev_loop.Hears(say))
    except UsedWronglyError as err:
        report.stop(err)
    return report


def _report(args: argparse.Namespace, pytest_args: Sequence[str], cwd: Path, environ: Mapping[str, str]) -> Report:
    """The report of the project command in `args`, run from `cwd`."""
    match args.command:
        case "new":
            return _new(args, cwd)
        case "check":
            return check(cwd, environment(args.env, cwd, environ) if args.env else None)
        case "run":
            return run(cwd, args.flow, environ)
        case "dev":
            return _dev(args, cwd, environ)
        case "test":
            return run_tests(cwd, pytest_args, as_json=args.json)
        case _:
            return build(cwd, bundle=args.bundle)


def run_command(
    args: argparse.Namespace, pytest_args: Sequence[str], *, cwd: Path, environ: Mapping[str, str], out: TextIO
) -> int:
    """Runs the project command in `args`, prints its report on `out`, and gives its exit code."""
    try:
        report = _report(args, pytest_args, cwd, environ)
    except UsedWronglyError as err:
        report = Report(args.command)
        report.stop(err)
    report.print(out, as_json=args.json)
    return report.exit_code


def usage_report(command: str, message: str, out: TextIO) -> int:
    """Prints, as JSON, the report of a command line argparse refused; gives exit code 2."""
    report = Report(command)
    report.stop(UsedWronglyError("usage", f"fcon {command}".strip(), message, "For every option: fcon --help"))
    report.print(out, as_json=True)
    return report.exit_code
