"""Writes the source of the documentation site: its pages and its settings, for Zensical to build (issue 233, ADR 0069).

    uv run scripts/docs_site.py build/docs-site    # then docs/site/README.md says how to build and see it

The pages come from three places: those written for the site (docs/site/pages/), the repository's own guides and
READMEs (GUIDES, and every connector's and template's), and a reference made here from the code: the command line's
help, the API's routes and what each connector declares. So a guide is kept once, and the reference can't fall behind.

A link in a page is written to a file of the repository. Here it becomes a link to that file's page, or to GitHub when
the file has none; a link to nothing stops the script. An example a page includes is a file of docs/examples/, which
tests/test_docs_examples.py runs; Zensical reads it from the repository, so it builds from the repository's root.
"""

import argparse
import json
import posixpath
import re
import shutil
import sys
from collections.abc import Iterator, Sequence
from importlib.metadata import EntryPoint, entry_points
from pathlib import Path
from typing import Any, cast

from fastapi import FastAPI

from fcon_cli import main as command_line
from fcon_sdk.kit.package import ConnectorPackage
from fcon_sdk.kit.parts import Operation, Stream
from fcon_server.api.environment import Environment
from fcon_server.api.routes import router

ROOT = Path(__file__).resolve().parent.parent
SITE = "docs/site"  # the site's settings, and the pages written for it
ON_GITHUB = "https://github.com/feather-tools/feather-connect"

# The guides of the repository the site shows: each file, and its page.
GUIDES = {
    "docs/integration-patterns.md": "concepts/integration-patterns.md",
    "docs/deploy.md": "guides/deploy.md",
    "docs/runbook.md": "guides/runbook.md",
    "docs/project-commands.md": "guides/project-commands.md",
    "docs/server-commands.md": "guides/server-commands.md",
    "packages/fcon-sdk/README.md": "reference/flow-library.md",
}
COMMANDS_PAGE = "reference/commands.md"
API_PAGE = "reference/api.md"

MARK = ".made-by-docs-site"  # in each folder this script wrote: only such a folder is replaced

_LINK = re.compile(r"\]\(([^)\s]+)\)")
_FENCE = re.compile(r"\s*(```|~~~)")
_ITEM = re.compile(r"( *)([-*+]|\d+\.) +")

type Menu = list[dict[str, str | Menu]]


class SiteError(Exception):
    """Why the site can't be written: what is wrong, and where."""


def _outside_code(text: str) -> Iterator[tuple[str, bool]]:
    """Each line of a Markdown text, and whether it is prose: False inside a block of code, its fences included."""
    fence = ""
    for line in text.splitlines(keepends=True):
        mark = _FENCE.match(line)
        if mark is None:
            yield line, not fence
            continue
        yield line, False
        if not fence:
            fence = mark[1]
        elif mark[1] == fence:
            fence = ""


def with_site_links(text: str, file: str, page: str, pages: dict[str, str], root: Path) -> str:
    """The text of the repository's `file`, as the site's `page`: each link to a file leads to its page, else to GitHub.

    `pages` gives the page of each file that has one. Raises `SiteError` for a link to a file that isn't there.
    """

    def moved(link: re.Match[str]) -> str:
        """The link as the site needs it; an address, or a place on the same page, stays as it is."""
        target, hash_mark, place = link[1].partition("#")
        if not target or ":" in target:
            return link[0]
        beside = "" if target.startswith("/") else posixpath.dirname(file)  # "/docs/a.md" is from the root
        named = posixpath.normpath(posixpath.join(beside, target.lstrip("/")))
        if named.startswith("..") or not (root / named).exists():
            raise SiteError(f"{file} links to {link[1]}, and there is no {named}. Correct the link.")
        if named in pages:
            target = posixpath.relpath(pages[named], posixpath.dirname(page) or ".")
        else:
            target = f"{ON_GITHUB}/{'tree' if (root / named).is_dir() else 'blob'}/main/{named}"
        return f"]({target}{hash_mark}{place})"

    return "".join(_LINK.sub(moved, line) if prose else line for line, prose in _outside_code(text))


def with_site_lists(text: str) -> str:
    """A Markdown text with each level of a list indented by four spaces, and an empty line before a list.

    GitHub nests a list under its item's text, two or three spaces in, and starts an item right after any
    paragraph. The site's Markdown does neither: it would show an inner item beside the outer one, or as text.
    """
    lines: list[str] = []
    levels: list[int] = []  # for each list the line is in, where the text of its item starts
    move = 0  # how many spaces the line moves right; a block of code moves as its first line does
    in_code = False
    after_paragraph = True  # whether the line follows a paragraph of its own, not the item's first lines
    for line, prose in _outside_code(text):
        depth = len(levels)
        indent = len(line) - len(line.lstrip(" "))
        if line.strip() and not in_code:
            while levels and indent < levels[-1]:
                levels.pop()
            move = 4 * len(levels) - levels[-1] if levels else 0
        if not prose and _FENCE.match(line):
            in_code = not in_code
        item = _ITEM.match(line) if prose else None
        if item is not None:
            ends_inner_list = depth > len(levels) + 1
            if (after_paragraph or ends_inner_list) and lines and lines[-1].strip():
                lines.append("\n")
            levels.append(item.end())
        after_paragraph = item is None and (after_paragraph or not prose or not line.strip() or not levels)
        lines.append(" " * move + line if line.strip() else line)
    return "".join(lines)


def _lowered(text: str) -> str:
    """A Markdown text with each heading one level lower, to follow another text on its page."""
    return "".join(f"#{line}" if prose and line.startswith("#") else line for line, prose in _outside_code(text))


def _cell(text: object) -> str:
    """A text as one cell of a Markdown table."""
    return " ".join(str(text).split()).replace("|", "\\|")


def _table(titles: Sequence[str], rows: Sequence[Sequence[object]]) -> str:
    """A Markdown table, with an empty line after it."""
    lines = [titles, ["---"] * len(titles), *rows]
    return "".join(f"| {' | '.join(map(_cell, line))} |\n" for line in lines) + "\n"


def _code(names: Sequence[str]) -> str:
    """Names as code, with commas between them."""
    return ", ".join(f"`{name}`" for name in names)


# --- the reference -----------------------------------------------------------------------------------


def _subcommands(parser: argparse.ArgumentParser) -> Iterator[argparse.ArgumentParser]:
    """The parser of each command under `parser`, at every depth, in the order the help lists them."""
    for action in parser._actions:  # pyright: ignore[reportPrivateUsage]  # argparse gives its subcommands no other way
        if isinstance(action, argparse._SubParsersAction):  # pyright: ignore[reportPrivateUsage]
            commands: dict[str, argparse.ArgumentParser] = cast(Any, action).choices
            for command in commands.values():
                yield command
                yield from _subcommands(command)


def commands_page() -> str:
    """Every command of the command line, with its own help."""
    parser = command_line._parser()  # pyright: ignore[reportPrivateUsage]  # the one place that declares the commands
    opening = (
        "# Commands\n\n"
        "Every `fcon` command, with the help it prints. What the commands are for, with examples, is in "
        f"[the project commands]({posixpath.relpath(GUIDES['docs/project-commands.md'], 'reference')}) and "
        f"[the server commands]({posixpath.relpath(GUIDES['docs/server-commands.md'], 'reference')}).\n\n"
    )
    sections = [opening]
    for command in _subcommands(parser):
        level = "#" * len(command.prog.split())  # `fcon users` is under the page's title, `fcon users add` under it
        sections.append(f"{level} {command.prog}\n\n```text\n{command.format_help().strip()}\n```\n\n")
    return "".join(sections)


def _answer_fields(schema: dict[str, Any], schemas: dict[str, Any]) -> list[str]:
    """The names of the fields an answer's JSON object has, as far as the code declares them."""
    named = schemas[schema["$ref"].rpartition("/")[2]] if "$ref" in schema else schema
    return list(named.get("properties", {}))


def api_page() -> str:
    """Every route of the API, with what its code says of it."""
    app = FastAPI()
    app.include_router(router(Environment("docs", protected=False)))
    described = app.openapi()
    guide = posixpath.relpath(GUIDES["docs/server-commands.md"], "reference")
    opening = (
        "# The API\n\n"
        "Every route of a server's JSON API, as its code describes it. Each request carries a token: "
        f"`Authorization: Bearer <token>` ([how to make one]({guide}#tokens)). What a request's body holds and "
        f"how a request is refused are in [the server commands' guide]({guide}#the-api).\n\n"
    )
    sections = [opening]
    for address, methods in described["paths"].items():
        for method, route in methods.items():
            asked = [each["name"] for each in route.get("parameters", []) if each["in"] == "query"]
            answer = route["responses"].get("200", {}).get("content", {}).get("application/json", {})
            fields = _answer_fields(answer.get("schema", {}), described["components"]["schemas"])
            sections.append(f"## {method.upper()} `{address}`\n\n{route['description']}\n\n")
            sections += [f"- **Asked in the address:** {_code(asked)}\n"] if asked else []
            sections += [f"- **Fields of the answer:** {_code(fields)}\n"] if fields else []
            sections.append("\n")
    return "".join(sections)


def _setting(name: str, schema: dict[str, Any], *, required: bool) -> list[str]:
    """A connection's setting as a row: its name, what it holds, and whether an operator must set it."""
    secret = schema.get("x-fcon-secret")
    kinds = schema.get("type", [])
    kinds = [kinds] if isinstance(kinds, str) else kinds
    if secret is not None:
        holds = "a secret"
    else:
        holds = _code(schema["enum"]) if "enum" in schema else kinds[0]
    default = schema.get("default")
    if required:
        must = "yes"
    elif default is not None:
        must = f"no: `{default}` unless set"
    elif "x-fcon-sign-in" in schema:
        must = "when the way it signs in needs it"
    else:
        must = "yes" if secret is not None and "null" not in kinds else "no"
    return [f"`{secret or name}`", holds, must]


def _parts(parts: Sequence[Stream | Operation]) -> list[list[str]]:
    """A connector's streams or operations as rows: the name, what it does, and its options."""
    return [
        [f"`{part.name}`", (part.made_by.__doc__ or "").partition("\n")[0], _code(part.needs)]
        + [_code([option for option in part.overridable if option not in part.needs])]
        for part in parts
    ]


def connector_declarations(package: ConnectorPackage) -> str:
    """What a connector declares: its connection's settings, its streams and its operations."""
    schema = package.connection_schema()
    settings = [
        _setting(name, each, required=name in schema["required"]) for name, each in schema["properties"].items()
    ]
    options = ["Name", "What it does", "Options it needs", "Other options"]
    return (
        "\n## What the code declares\n\nMade from the connector's code.\n\n"
        "### The connection's settings\n\n"
        + _table(["Setting", "Holds", "Must be set"], settings)
        + "### Streams, which read\n\n"
        + _table(options, _parts(package.streams))
        + "### Operations, which write\n\n"
        + _table(options, _parts(package.operations))
    )


# --- the site ----------------------------------------------------------------------------------------


def _ours(group: str, folder: str, root: Path) -> list[EntryPoint]:
    """The installed packages that offer `group` and whose code is under `folder`, by name; another's is left out."""
    return sorted(
        (each for each in entry_points(group=group) if each.dist and (root / folder / each.dist.name).is_dir()),
        key=lambda each: each.name,
    )


def _title(text: str) -> str:
    """A page's title: its first heading."""
    return next(line.removeprefix("# ").strip() for line in text.splitlines() if line.startswith("# "))


class _Site:
    """The site being written: the page of each of the repository's files, and the pages' texts so far."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.texts: dict[str, str] = {}
        self.names = {"index.md": "Home", "reference/flow-library.md": "The flow library"}  # in the menu, not the title
        self.written = {
            path.relative_to(root).as_posix(): path.relative_to(root / SITE / "pages").as_posix()
            for path in sorted((root / SITE / "pages").rglob("*.md"))
        }
        self.connectors = _ours("fcon.connectors", "packages/connectors", root)
        self.templates = _ours("fcon.templates", "packages/templates", root)
        self.pages = {**self.written, **GUIDES}
        for each in self.connectors:
            self.pages[self._readme("connectors", each)] = f"reference/connectors/{each.name}.md"
        for each in self.templates:
            page = f"reference/templates/{each.name}.md"
            self.pages |= {self._readme("templates", each): page, self._project_readme(each): page}

    @staticmethod
    def _readme(kind: str, each: EntryPoint) -> str:
        """The README of a connector's or a template's package."""
        assert each.dist is not None  # noqa: S101  # _ours gives only those with a distribution
        return f"packages/{kind}/{each.dist.name}/README.md"

    def _project_readme(self, each: EntryPoint) -> str:
        """The README of the project a template copies."""
        package = posixpath.dirname(self._readme("templates", each))
        return f"{package}/src/{each.value.partition(':')[0]}/project/README.md"

    def text(self, file: str) -> str:
        """The repository's `file` as the text of its page, its links and lists as the site needs them."""
        if not (self.root / file).is_file():
            raise SiteError(
                f"There is no {file}, which {Path(__file__).name} takes a page from. Name the new file there."
            )
        text = (self.root / file).read_text(encoding="utf-8")
        return with_site_lists(with_site_links(text, file, self.pages[file], self.pages, self.root))

    def gather(self) -> None:
        """Every page's text."""
        for file in (*self.written, *GUIDES):
            self.texts[self.pages[file]] = self.text(file)
        self.texts[COMMANDS_PAGE] = commands_page()
        self.texts[API_PAGE] = api_page()
        for each in self.connectors:
            package: ConnectorPackage = each.load()
            readme = self._readme("connectors", each)
            self.texts[self.pages[readme]] = self.text(readme) + connector_declarations(package)
            self.names[self.pages[readme]] = package.system
        for each in self.templates:
            readme = self._readme("templates", each)
            project = self.text(self._project_readme(each))
            self.texts[self.pages[readme]] = f"{self.text(readme)}\n{_lowered(project)}"
            self.names[self.pages[readme]] = _title(project)

    def menu(self) -> Menu:
        """The site's menu, each page by its name there, else by its title."""

        def under(*starts: str) -> Menu:
            """The pages whose address starts with one of `starts`, in that order, then by address."""
            return [
                {self.names.get(page) or _title(self.texts[page]): page}
                for start in starts
                for page in sorted(self.texts)
                if page.startswith(start)
            ]

        return [
            *under("index.md", "getting-started.md"),
            {"Concepts": under("concepts/data", "concepts/routes", "concepts/triggers", "concepts/integration")},
            {"Guides": under("guides/deploy", "guides/runbook", "guides/project", "guides/server")},
            {
                "Reference": [
                    *under("reference/flow-library", COMMANDS_PAGE, API_PAGE),
                    {"Connectors": under("reference/connectors/")},
                    {"Templates": under("reference/templates/")},
                ]
            },
        ]


def write_site(root: Path, output: Path) -> int:
    """Writes the site's source into the new folder `output`, replacing one this script wrote; gives how many pages.

    Raises `SiteError` for a link to nothing, and for a folder with something else in it.
    """
    if output.exists() and any(output.iterdir()) and not (output / MARK).is_file():
        raise SiteError(f"{output} has something else in it. Give a new folder.")
    site = _Site(root)
    site.gather()
    if output.exists():
        shutil.rmtree(output)
    output.mkdir(parents=True)
    (output / MARK).touch()
    for page, text in site.texts.items():
        path = output / "docs" / page
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    settings = (root / SITE / "mkdocs.yml").read_text(encoding="utf-8")
    menu = json.dumps(site.menu(), indent=2, ensure_ascii=False)  # JSON is YAML too
    (output / "mkdocs.yml").write_text(f"{settings}nav: {menu}\n", encoding="utf-8")
    return len(site.texts)


def main(arguments: Sequence[str]) -> int:
    """Writes the site's source into the folder named, and says so: exit code 0, or 2 with why not."""
    parser = argparse.ArgumentParser(description="Write the documentation site's source, for Zensical to build.")
    parser.add_argument("output", type=Path, help="the folder to write it into")
    output: Path = parser.parse_args(arguments).output
    try:
        pages = write_site(ROOT, output)
    except SiteError as err:
        print(f"The site was not written: {err}", file=sys.stderr)
        return 2
    print(f"Wrote the site's {pages} pages into {output}.")
    return 0


if __name__ == "__main__":  # pragma: no cover - the command a person or CI runs; main() is tested
    sys.exit(main(sys.argv[1:]))
