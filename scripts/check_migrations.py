r"""Check the migrations against the base branch (design decision 6).

    uv run scripts/check_migrations.py            # against origin/main
    uv run scripts/check_migrations.py <base>     # against another ref

A migration on the base is never edited, renamed or removed, but for the ones
the starting schema replaced, once (ADR 0068); no two files
share a timestamp; each name is <UTC time>_<words>.sql. Files are compared
with their line endings made `\n`, as the runner's checksum does, so a
Windows checkout agrees. Exit 1 with a line per mistake, else 0. CI runs it
in the checks job, with main fetched.
"""

import argparse
import re
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FOLDER = "packages/fcon-server/src/fcon_server/store/migrations"
NAME = re.compile(r"^\d{8}T\d{4}Z_[a-z0-9_]+\.sql$")
EXAMPLE = "20261228T1201Z_starting_schema.sql"
STARTING_SCHEMA = "20261228T1201Z_starting_schema.sql"
REPLACED_AT = "333f31f0f0100091908e57a44576c59f8bea3b4e"  # main's last commit with the migrations it replaced


class GitError(Exception):
    """A git command failed, for example because the base ref is not there to read."""


def _git(root: Path, *args: str) -> bytes:
    """Runs git in `root` with `args` and gives back what it printed; raises GitError when git fails."""
    done = subprocess.run(["git", "-C", str(root), *args], capture_output=True, check=False)  # noqa: S603, S607
    if done.returncode != 0:
        raise GitError
    return done.stdout


def _normal(text: bytes) -> bytes:
    """The text with each CRLF line ending made LF, as the runner's checksum reads it."""
    return text.replace(b"\r\n", b"\n")


def base_files(root: Path, base: str) -> dict[str, bytes]:
    """The migrations on `base`, by name, with their text; none when the base has no migrations folder yet.

    Raises GitError when `base` is not a commit git can read.
    """
    _git(root, "rev-parse", "--verify", "--quiet", f"{base}^{{commit}}")
    listed = _git(root, "ls-tree", "--name-only", base, "--", f"{FOLDER}/").decode().splitlines()
    return {path.rsplit("/", 1)[1]: _git(root, "show", f"{base}:{path}") for path in listed}


def not_replaced(root: Path, files: dict[str, bytes], on_base: dict[str, bytes]) -> dict[str, bytes]:
    """The base's migrations without those the starting schema replaced, when `files` holds it and the base doesn't yet.

    Only the ones it was written from, as they were at `REPLACED_AT`: a migration merged since is in no
    starting schema, so removing it stays a mistake. Raises GitError when that commit is not there to read.
    """
    if STARTING_SCHEMA not in files or STARTING_SCHEMA in on_base:
        return on_base
    replaced = base_files(root, REPLACED_AT)
    return {name: text for name, text in on_base.items() if replaced.get(name) != text}


def mistakes(files: dict[str, bytes], on_base: dict[str, bytes], base: str) -> list[str]:
    """A line for each mistake in the migration `files` compared with those `on_base`; empty when there are none.

    A mistake is a base migration removed, renamed or edited, a name not of the pattern, or a
    timestamp two files share.
    """
    found: list[str] = []
    for name, text in sorted(on_base.items()):
        if name not in files:
            found.append(f"{name} is on {base} and was removed or renamed. Restore it under its name.")
        elif _normal(files[name]) != _normal(text):
            found.append(
                f"{name} is on {base} and was edited. Restore it; never edit a migration that ran: add a new one."
            )
    stamps: dict[str, str] = {}
    for name in sorted(files):
        if not NAME.match(name):
            found.append(f"{name} is not named <UTC time>_<words>.sql, like {EXAMPLE}.")
            continue
        stamp = name.split("_", 1)[0]
        if stamp in stamps:
            found.append(f"{name} has the timestamp of {stamps[stamp]}. Give it the UTC time it was written.")
        stamps.setdefault(stamp, name)
    return found


def main(argv: Sequence[str], root: Path = ROOT) -> int:
    """Checks the migrations under `root` against the base the arguments name; 1 when there is a mistake, else 0."""
    parser = argparse.ArgumentParser(prog="check_migrations.py", description="Check the migrations against a base.")
    parser.add_argument("base", nargs="?", default="origin/main", help="the ref to compare with (origin/main)")
    base = parser.parse_args(argv).base
    files = {path.name: path.read_bytes() for path in (root / FOLDER).iterdir() if path.name != "__init__.py"}
    try:
        on_base = not_replaced(root, files, base_files(root, base))
    except GitError:
        print(f"error: cannot read {base} from git. Fetch it first: git fetch origin main", file=sys.stderr)
        return 1
    found = mistakes(files, on_base, base)
    for line in found:
        print(f"error: {line}", file=sys.stderr)
    if found:
        return 1
    print(f"the migrations are fine: {len(files)} files, none on {base} changed.")
    return 0


if __name__ == "__main__":  # pragma: no cover - the command CI runs; main() is tested
    sys.exit(main(sys.argv[1:]))
