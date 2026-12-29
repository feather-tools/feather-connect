"""What a release needs from the code: its version, notes, setup file and package index (issue 235, ADR 0062).

`.github/workflows/publish.yml` calls these commands when the owner tags a version, and
`pages.yml` calls `index`. Nothing here talks to GitHub: what is already released comes in as a
file or a folder, so every step runs, and is tested, on a laptop.

    uv run scripts/release.py set-version 0.2.0            # every released package, and how they name each other
    uv run scripts/release.py check v0.2.0 --published published.txt
    uv run scripts/release.py build --output wheels
    uv run scripts/release.py setup v0.2.0 --digest sha256:... --output wheels
    uv run scripts/release.py notes v0.2.0 --digest sha256:... --breaking breaking.txt --output notes.md
    uv run scripts/release.py index --wheels every-wheel --output site
    uv run scripts/release.py check-index --wheels wheels --index https://.../simple/

Standard library only, and git.
"""

import argparse
import hashlib
import html
import re
import subprocess
import sys
import tomllib
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from collections.abc import Callable, Collection, Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

from product_index import build_wheels

ROOT = Path(__file__).resolve().parent.parent
PRODUCT = ("fcon-sdk", "fcon-server", "fcon-cli")
CONNECTORS = ("fcon-connector-duckdb", "fcon-connector-http", "fcon-connector-postgres")
TEMPLATES = (
    "fcon-template-erp-materials-to-pos",
    "fcon-template-pos-sales-posting",
    "fcon-template-table-to-warehouse",
    "fcon-template-api-to-warehouse",
    "fcon-template-webhook-to-api",
)
RELEASED = (*PRODUCT, *CONNECTORS, *TEMPLATES)
IMAGE = "ghcr.io/feather-tools/fcon"
REPOSITORY = "https://github.com/feather-tools/feather-connect"
PACKAGE_INDEX = "https://feather-tools.github.io/feather-connect/simple/"

SETUP_FILES = ("compose.yaml", "Caddyfile", ".env.example")  # of deploy/, in a release's setup file
BUILT_HERE = "    build:\n      context: ..\n    image: fcon:local\n"  # how deploy/compose.yaml names the image
SERVICES_OF_THE_IMAGE = 3  # the upgrade, the server and the worker
# A setup file is unpacked on its own, not in a checkout: what its texts say about the checkout, and what they say instead.
OUTSIDE_A_CHECKOUT = (
    ("Start it, from the checkout's root:", "Start it, from this folder:"),
    (" up -d --build", " up -d"),
    ("docker compose -f deploy/compose.yaml", "docker compose"),
    ("deploy/", ""),
)

VERSION = re.compile(r"(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)(?P<trial>rc[1-9]\d*)?")  # 0.2.0, or 0.2.0rc1
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
_VERSION_LINE = re.compile(r'^version = "[^"]*"$', re.MULTILINE)
# A dependency on one of the product's packages, with or without a version; not the line that names the package itself.
_NEEDS_THE_PRODUCT = re.compile(rf'(?<!name = )"({"|".join(PRODUCT)})(?:[=>]=[^"]*)?"')
_MERGED = re.compile(r"Merge pull request #(\d+) from ")  # a merge commit's first line, as GitHub writes it
TIMEOUT_S = 60.0  # for each file asked of an index

type Runner = Callable[..., object]


class ReleaseError(Exception):
    """A release that can't be made as asked; its text says what is wrong and what to do."""


@dataclass(frozen=True)
class Change:
    """A merged pull request: its number and its title."""

    number: int
    title: str


def package_folder(root: Path, name: str) -> Path:
    """The folder of the workspace's package `name`: the product's under packages/, the others in a folder of their kind."""
    kind = "connectors" if name in CONNECTORS else "templates" if name in TEMPLATES else ""
    return root / "packages" / kind / name


def version_of(tag: str) -> str:
    """The version a tag names (v0.2.0 names 0.2.0); raises `ReleaseError` for a tag that names none."""
    version = tag.removeprefix("v")
    if version == tag or not VERSION.fullmatch(version):
        raise ReleaseError(f"The tag {tag} names no version. Tag a release v0.2.0, or a trial of it v0.2.0rc1.")
    return version


def is_trial(version: str) -> bool:
    """Whether `version` is a trial release, such as 0.2.0rc1."""
    found = VERSION.fullmatch(version)
    return found is not None and found["trial"] is not None


def package_versions(root: Path) -> dict[str, str]:
    """Each released package's version, as its pyproject.toml gives it."""
    return {
        name: tomllib.loads((package_folder(root, name) / "pyproject.toml").read_text(encoding="utf-8"))["project"][
            "version"
        ]
        for name in RELEASED
    }


def with_version(text: str, version: str, is_product: bool) -> str:
    """A released package's pyproject.toml with `version`, and the product's packages it needs named at it.

    The product's own packages need each other at exactly this version. A connector needs the flow
    library at this version or later, since a worker runs it on the server's (design decision 4).
    """
    needed = "==" if is_product else ">="
    text = _VERSION_LINE.sub(f'version = "{version}"', text, count=1)
    return _NEEDS_THE_PRODUCT.sub(rf'"\1{needed}{version}"', text)


def set_version(root: Path, version: str, run: Runner) -> None:
    """Gives every released package `version`, and brings the lock file along; raises `ReleaseError` for a bad version."""
    if not VERSION.fullmatch(version):
        raise ReleaseError(f"{version} is not a version. Give one such as 0.2.0, or 0.2.0rc1 for a trial.")
    for name in RELEASED:
        path = package_folder(root, name) / "pyproject.toml"
        path.write_text(
            with_version(path.read_text(encoding="utf-8"), version, name in PRODUCT), encoding="utf-8", newline="\n"
        )
    run(["uv", "lock"], cwd=root, check=True)


def check(root: Path, tag: str, published: Iterable[str]) -> str:
    """The version `tag` releases; raises `ReleaseError` when it can't be released.

    `published` are the tags already released. A version is released once, and only when every
    released package has it.
    """
    version = version_of(tag)
    if tag in published:
        raise ReleaseError(f"Version {version} is already published, and a published version never changes. Raise it.")
    others = [f"{name} is at {each}" for name, each in package_versions(root).items() if each != version]
    if others:
        raise ReleaseError(
            f"The tag {tag} is not the code's version: {', '.join(others)}. Raise the version first, in a pull "
            f"request (uv run scripts/release.py set-version {version}), then tag its merge."
        )
    return version


def _git(root: Path, *arguments: str) -> str:
    """What `git <arguments>` prints in `root`."""
    return subprocess.run(["git", *arguments], cwd=root, check=True, capture_output=True, encoding="utf-8").stdout  # noqa: S603, S607  # git, by name, with our own arguments


def previous_release(root: Path, tag: str, published: Collection[str]) -> str | None:
    """The tag of the last normal release that `tag`'s code holds, or None before the first one.

    Only a tag in `published` counts: a tag whose release failed, and was never published, is passed over.
    """
    tags = _git(root, "tag", "--merged", f"{tag}^{{commit}}", "--sort=-version:refname", "v*").split()
    return next(
        (
            each
            for each in tags
            if each != tag and each in published and VERSION.fullmatch(each[1:]) and not is_trial(each[1:])
        ),
        None,
    )


def changes(root: Path, tag: str, published: Collection[str]) -> list[Change] | None:
    """The pull requests merged after the previous normal release and in `tag`, oldest first; None for the first release."""
    previous = previous_release(root, tag, published)
    if previous is None:
        return None
    log = _git(root, "log", "--first-parent", "--merges", "--reverse", "--format=%s%x1f%b%x1e", f"{previous}..{tag}")
    found: list[Change] = []
    for commit in log.split("\x1e"):
        subject, _, body = commit.strip().partition("\x1f")
        if merged := _MERGED.match(subject):
            found.append(Change(int(merged[1]), body.strip().partition("\n")[0] or subject))
    return found


def _listed(merged: Iterable[Change]) -> str:
    """The changes as a list, one line each: a title and its pull request's number, which GitHub links."""
    return "".join(f"- {each.title} (#{each.number})\n" for each in merged)


def notes(version: str, digest: str, merged: Sequence[Change] | None, breaking: frozenset[int]) -> str:
    """A release's notes: what changed, those needing a step of the user's first, then how to get this very image."""
    if merged is None:
        text = "The first release.\n"
    else:
        to_act_on = [each for each in merged if each.number in breaking]
        others = [each for each in merged if each.number not in breaking]
        text = f"## Breaking changes\n\n{_listed(to_act_on)}\n" if to_act_on else ""
        text += f"## Changes\n\n{_listed(others)}" if others else ""
        text = text or "No change since the last release.\n"
    guide = f"{REPOSITORY}/blob/v{version}/docs/deploy.md"
    return (
        f"{text}\n## Install\n\n"
        f"- **On one machine:** download `{setup_name(version)}.zip` below; [the guide]({guide}) says the rest.\n"
        f"- **The image:** `{IMAGE}@{digest}`\n"
        f"- **The packages**, all at {version}: from the index {PACKAGE_INDEX}\n"
    )


def setup_name(version: str) -> str:
    """The name of a release's setup file, without its ending, and of the folder in it."""
    return f"feather-connect-{version}-setup"


def setup_texts(deploy: Path, image: str) -> dict[str, str]:
    """The setup's files by name, running `image` instead of one built from a checkout.

    Raises `ReleaseError` when compose.yaml doesn't name the built image in the three services expected.
    """
    texts = {name: (deploy / name).read_text(encoding="utf-8") for name in SETUP_FILES}
    found = texts["compose.yaml"].count(BUILT_HERE)
    if found != SERVICES_OF_THE_IMAGE:
        raise ReleaseError(
            f"deploy/compose.yaml builds the image in {found} services, not {SERVICES_OF_THE_IMAGE}: "
            "correct BUILT_HERE or SERVICES_OF_THE_IMAGE in scripts/release.py."
        )
    texts["compose.yaml"] = texts["compose.yaml"].replace(BUILT_HERE, f"    image: {image}\n")
    for of_the_checkout, instead in OUTSIDE_A_CHECKOUT:
        texts = {name: text.replace(of_the_checkout, instead) for name, text in texts.items()}
    return texts


def write_setup(root: Path, version: str, image: str, output: Path) -> Path:
    """Writes the release's setup file, a zip of one folder, into `output`, and gives its path."""
    name = setup_name(version)
    output.mkdir(parents=True, exist_ok=True)
    path = output / f"{name}.zip"
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        for file, text in setup_texts(root / "deploy", image).items():
            archive.writestr(f"{name}/{file}", text)
    return path


def _sha256(path: Path) -> str:
    """The file's SHA-256, in hex."""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _project(wheel: Path) -> str:
    """The package a wheel is of, as an index's address takes it: fcon_sdk-0.1.0-... is of fcon-sdk."""
    return wheel.name.split("-", 1)[0].replace("_", "-").lower()


def _page(title: str, links: Iterable[tuple[str, str]]) -> str:
    """A page of a simple package index (PEP 503): a link for each (address, text)."""
    anchors = "".join(f'<a href="{html.escape(address)}">{html.escape(text)}</a><br>\n' for address, text in links)
    return (
        '<!DOCTYPE html>\n<html lang="en">\n<head><meta charset="utf-8">'
        f'<meta name="pypi:repository-version" content="1.0"><title>{html.escape(title)}</title></head>\n'
        f"<body>\n<h1>{html.escape(title)}</h1>\n{anchors}</body>\n</html>\n"
    )


def write_index(wheels: Path, site: Path) -> None:
    """Writes the package index of every wheel in `wheels` into `site`, under simple/, the wheels beside their page.

    Raises `ReleaseError` when there is no wheel: the site is replaced whole, so an empty one would take every
    released version away.
    """
    by_project: dict[str, list[Path]] = {}
    for wheel in sorted(wheels.glob("*.whl")):
        by_project.setdefault(_project(wheel), []).append(wheel)
    if not by_project:
        raise ReleaseError(f"There is no wheel in {wheels}, so the index would be empty. Nothing was written.")
    simple = site / "simple"
    for project, files in by_project.items():
        folder = simple / project
        folder.mkdir(parents=True, exist_ok=True)
        for wheel in files:
            (folder / wheel.name).write_bytes(wheel.read_bytes())
        links = [(f"{wheel.name}#sha256={_sha256(wheel)}", wheel.name) for wheel in files]
        (folder / "index.html").write_text(_page(project, links), encoding="utf-8")
    links = [(f"{project}/", project) for project in by_project]
    (simple / "index.html").write_text(_page("Feather Connect's packages", links), encoding="utf-8")


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    """Follows no redirect, as a server's registry follows none: the redirect is then an error."""

    def redirect_request(self, *_args: object, **_kwargs: object) -> None:
        """No new request for any redirect."""


def _fetched(url: str) -> bytes:
    """What `url` gives, with no redirect followed; raises `ReleaseError` when it can't be had."""
    opener = urllib.request.build_opener(_NoRedirects())
    try:
        with opener.open(url, timeout=TIMEOUT_S) as answer:
            return answer.read()
    except urllib.error.HTTPError as err:
        err.close()
        raise ReleaseError(f"{url} could not be fetched: it answered {err.code}.") from None
    except (urllib.error.URLError, OSError) as err:
        raise ReleaseError(f"{url} could not be fetched: {err}") from None


def check_index(wheels: Path, index: str) -> int:
    """How many wheels of `wheels` the published index lists and gives, byte for byte, with no redirect.

    A server's registry follows none. Raises `ReleaseError` for the first wheel that is missing or differs.
    """
    released = sorted(wheels.glob("*.whl"))
    for wheel in released:
        page_url = urllib.parse.urljoin(index, f"{_project(wheel)}/")
        digest = _sha256(wheel)
        if f'"{wheel.name}#sha256={digest}"' not in _fetched(page_url).decode("utf-8"):
            raise ReleaseError(f"{page_url} does not list {wheel.name} with this release's SHA-256.")
        if hashlib.sha256(_fetched(urllib.parse.urljoin(page_url, wheel.name))).hexdigest() != digest:
            raise ReleaseError(f"{page_url} gives another file than this release's {wheel.name}.")
    return len(released)


def _digest(text: str) -> str:
    """An image's digest given on the command line, checked."""
    if not DIGEST.fullmatch(text):
        raise argparse.ArgumentTypeError(f"{text!r} is not a digest (sha256: and 64 hex digits)")
    return text


def _tags(path: Path) -> frozenset[str]:
    """The tags a file lists, one a line."""
    return frozenset(path.read_text(encoding="utf-8").split())


def _numbers(path: Path) -> frozenset[int]:
    """The pull requests' numbers a file lists, one a line."""
    return frozenset(int(line) for line in path.read_text(encoding="utf-8").split())


def _parser() -> argparse.ArgumentParser:
    """The command line: one command for each step of a release."""
    parser = argparse.ArgumentParser(prog="release.py", description="The steps of a release.")
    parser.add_argument("--root", type=Path, default=ROOT, help="the checkout (default: this one)")
    commands = parser.add_subparsers(dest="command", required=True)
    of_a_tag = argparse.ArgumentParser(add_help=False)
    of_a_tag.add_argument("tag", help="the release's tag, such as v0.2.0")
    of_an_image = argparse.ArgumentParser(add_help=False)
    of_an_image.add_argument("--digest", type=_digest, required=True, help="the released image's digest")
    writes = argparse.ArgumentParser(add_help=False)
    writes.add_argument("--output", type=Path, required=True, help="where the result goes")
    has_wheels = argparse.ArgumentParser(add_help=False)
    has_wheels.add_argument("--wheels", type=Path, required=True, help="the folder of wheels")
    has_published = argparse.ArgumentParser(add_help=False)
    has_published.add_argument(
        "--published", type=Path, required=True, help="a file of the tags already released, one a line"
    )

    one = commands.add_parser("set-version", help="give every released package a version")
    one.add_argument("version")
    one = commands.add_parser("check", parents=[of_a_tag, has_published], help="refuse a tag that can't be released")
    commands.add_parser("build", parents=[writes], help="build the released packages' wheels")
    one = commands.add_parser("setup", parents=[of_a_tag, of_an_image, writes], help="write the setup file")
    one.add_argument("--image", default=IMAGE, help=f"the image's name (default {IMAGE})")
    one = commands.add_parser("notes", parents=[of_a_tag, of_an_image, writes, has_published], help="write the notes")
    one.add_argument("--breaking", type=Path, required=True, help="a file of the breaking pull requests' numbers")
    commands.add_parser("index", parents=[has_wheels, writes], help="write the package index's pages")
    one = commands.add_parser("check-index", parents=[has_wheels], help="compare a published index with the wheels")
    one.add_argument("--index", default=PACKAGE_INDEX, help=f"its address (default {PACKAGE_INDEX})")
    return parser


def _run(args: argparse.Namespace, run: Runner) -> str:
    """Runs the command asked for and gives the line that says what it did."""
    root: Path = args.root
    match args.command:
        case "set-version":
            set_version(root, args.version, run)
            return f"Every released package is at {args.version}."
        case "check":
            return f"{args.tag} can be released: every package is at {check(root, args.tag, _tags(args.published))}."
        case "build":
            build_wheels(root, RELEASED, args.output.absolute(), run)
            return f"Built {len(RELEASED)} packages into {args.output}."
        case "setup":
            image = f"{args.image}@{args.digest}"
            return f"Wrote {write_setup(root, version_of(args.tag), image, args.output)}."
        case "notes":
            merged = changes(root, args.tag, _tags(args.published))
            text = notes(version_of(args.tag), args.digest, merged, _numbers(args.breaking))
            args.output.write_text(text, encoding="utf-8")
            return f"Wrote {args.output}."
        case "index":
            write_index(args.wheels, args.output)
            return f"Wrote the package index into {args.output}."
        case _:  # check-index, the last command there is
            return f"{args.index} gives the {check_index(args.wheels, args.index)} wheels of this release."


def main(argv: Sequence[str], run: Runner = subprocess.run) -> int:
    """Runs one step; 0 when done, 2 on a problem it reports. `run` runs a command: the tests pass their own."""
    args = _parser().parse_args(argv)
    try:
        print(_run(args, run))
    except ReleaseError as err:
        print(f"release.py: {err}", file=sys.stderr)
        return 2
    except subprocess.CalledProcessError as err:
        print(
            f"release.py: `{' '.join(err.cmd)}` failed: {(err.stderr or 'its output is above').strip()}",
            file=sys.stderr,
        )
        return 2
    return 0


if __name__ == "__main__":  # pragma: no cover - the command a person or CI runs; main() is tested
    sys.exit(main(sys.argv[1:]))
