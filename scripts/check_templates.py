"""Copy each template into a fresh folder, then check and test the copy, as a developer would (#125).

    uv run scripts/check_templates.py <folder>    # the copies go in <folder>/copy-<template>

The templates are the `fcon.templates` entry points of the packages under packages/templates/.
Each is copied with `fcon new --template <name>` into a new empty folder, then `fcon check` and
`fcon test` run there, every command with this checkout's `fcon` (`uv run --project <checkout>`).
CI runs it in the full run; it stops at the first step that fails.
"""

import argparse
import subprocess
import sys
import tomllib
from collections.abc import Callable, Sequence
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

type Runner = Callable[..., object]


def template_names(root: Path) -> list[str]:
    """The names of the templates the packages under packages/templates/ declare, sorted."""
    names: list[str] = []
    for file in (root / "packages" / "templates").glob("*/pyproject.toml"):
        project = tomllib.loads(file.read_text(encoding="utf-8"))["project"]
        names.extend(project.get("entry-points", {}).get("fcon.templates", {}))
    return sorted(names)


def check_template(root: Path, name: str, copies: Path, run: Runner) -> None:
    """Copies template `name` into the new folder `copies`/copy-<name>, then checks and tests the copy there.

    Raises FileExistsError when that folder is already there, and subprocess.CalledProcessError
    when a step fails.
    """
    folder = copies / f"copy-{name}"
    folder.mkdir(parents=True)
    fcon = ["uv", "run", "--project", str(root), "fcon"]
    for step in (["new", "--template", name], ["check"], ["test"]):
        run([*fcon, *step], cwd=folder, check=True)


def main(argv: Sequence[str], root: Path = ROOT, run: Runner = subprocess.run) -> int:
    """Checks every template; 0 when all pass, 1 when a step fails, 2 when there is nothing to check.

    `run` runs a command in a folder; the tests pass their own.
    """
    parser = argparse.ArgumentParser(prog="check_templates.py", description="Copy, check and test each template.")
    parser.add_argument("folder", type=Path, help="where the copies go, one new folder per template")
    args = parser.parse_args(argv)
    names = template_names(root)
    if not names:
        print("check_templates.py: no template found under packages/templates/.", file=sys.stderr)
        return 2
    for name in names:
        try:
            check_template(root, name, args.folder, run)
        except FileExistsError as err:
            print(f"check_templates.py: {err.filename} already exists; give a folder without it.", file=sys.stderr)
            return 2
        except subprocess.CalledProcessError as err:
            print(
                f"check_templates.py: template {name}: fcon {err.cmd[5]} failed; its output is above.", file=sys.stderr
            )
            return 1
    print(f"{len(names)} templates copied, checked and tested.")
    return 0


if __name__ == "__main__":  # pragma: no cover - the command CI runs; main() is tested
    sys.exit(main(sys.argv[1:]))
