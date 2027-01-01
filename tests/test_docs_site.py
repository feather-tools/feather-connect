"""Tests of `scripts/docs_site.py`: the documentation site's pages, links, reference and menu (issue 233, ADR 0069)."""

import json
import re
from pathlib import Path

import docs_site
import pytest

from fcon_sdk import Secret, Settings
from fcon_sdk.kit.package import ConnectorPackage

PAGES = {"docs/a.md": "guides/a.md", "docs/b.md": "guides/b.md", "README.md": "index.md"}


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """This repository's site, written once."""
    output = tmp_path_factory.mktemp("docs") / "site"
    assert docs_site.main([str(output)]) == 0
    return output


def moved(text: str, root: Path) -> str:
    """The text of docs/a.md as its page."""
    return docs_site.with_site_links(text, "docs/a.md", "guides/a.md", PAGES, root)


# --- links -------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("link", "becomes"),
    [
        ("b.md", "b.md"),
        ("b.md#a-part", "b.md#a-part"),
        ("../README.md", "../index.md"),
        ("#a-part", "#a-part"),
        ("https://example.com/b.md", "https://example.com/b.md"),
        ("../adr/0001.md#why", "https://github.com/feather-tools/feather-connect/blob/main/adr/0001.md#why"),
        ("../adr/", "https://github.com/feather-tools/feather-connect/tree/main/adr"),
        ("/docs/b.md#a-part", "b.md#a-part"),  # from the repository's root, as GitHub also reads it
        ("/adr/0001.md", "https://github.com/feather-tools/feather-connect/blob/main/adr/0001.md"),
    ],
)
def test_a_link_leads_to_the_files_page_or_to_github(tmp_path: Path, link: str, becomes: str):
    for file in (*PAGES, "adr/0001.md"):
        (tmp_path / file).parent.mkdir(exist_ok=True)
        (tmp_path / file).touch()
    assert moved(f"See [it]({link}).\n", tmp_path) == f"See [it]({becomes}).\n"


def test_a_link_in_a_block_of_code_is_left_as_it_is(tmp_path: Path):
    text = "```\n[it](none.md)\n~~~\n[it](none.md)\n```\n[it](#a-part)\n"
    assert moved(text, tmp_path) == text


@pytest.mark.parametrize("link", ["none.md", "b.md", "../../outside.md"])
def test_a_link_to_nothing_is_refused_naming_the_page_and_the_link(tmp_path: Path, link: str):
    with pytest.raises(docs_site.SiteError, match=re.escape(f"docs/a.md links to {link}")):
        moved(f"[it]({link})", tmp_path)


def test_a_guide_that_moved_is_refused_naming_it(tmp_path: Path):
    with pytest.raises(docs_site.SiteError, match="There is no docs/integration-patterns.md"):
        docs_site.write_site(tmp_path, tmp_path / "site")


# --- lists -------------------------------------------------------------------------------------------


def test_lists_inside_a_list_are_indented_as_the_site_needs():
    text = (
        "To do:\n- **First:** look,\n  then ask:\n  1. Who?\n     ```sh\n     who\n       -a\n     ```\n  2. Why?\n"
        "\n  More of the first.\n\n- Second\n\nAfter.\n"
    )
    assert docs_site.with_site_lists(text) == (
        "To do:\n\n- **First:** look,\n    then ask:\n    1. Who?\n        ```sh\n        who\n          -a\n        ```\n\n"
        "    2. Why?\n\n    More of the first.\n\n- Second\n\nAfter.\n"
    )


def test_an_item_right_after_an_items_second_paragraph_is_still_an_item():
    text = "- One.\n\n  More of one.\n- Two.\n- Three.\n"
    assert docs_site.with_site_lists(text) == "- One.\n\n    More of one.\n\n- Two.\n- Three.\n"


def test_an_item_right_after_an_inner_list_ends_it():
    text = "- One:\n  - a\n  - b\n- Two.\n"
    assert docs_site.with_site_lists(text) == "- One:\n    - a\n    - b\n\n- Two.\n"


# --- the reference -----------------------------------------------------------------------------------


def test_every_command_is_listed_with_its_help():
    page = docs_site.commands_page()
    assert "\n## fcon switch\n\n```text\nusage: fcon switch" in page
    assert "\n### fcon users add\n" in page
    assert "\n#### fcon registry indexes add\n" in page


def test_every_route_of_the_api_is_listed():
    page = docs_site.api_page()
    assert "## GET `/api/v1/status`\n\nThe environment's status.\n\n- **Fields of the answer:** `environment`" in page
    assert "- **Asked in the address:** `flow`, `limit`\n" in page
    assert "## POST `/api/v1/flows/{flow}/runs`" in page


class TillSettings(Settings):
    """A connection's settings of each kind."""

    address: str
    mode: str = "fast"
    note: str | None = None
    token: Secret = Secret("till-token")
    spare: Secret | None = Secret("spare-token")


def test_a_connectors_settings_say_what_must_be_set():
    declared = docs_site.connector_declarations(ConnectorPackage("fcon-connector-till", "Till", TillSettings))
    assert "| `address` | string | yes |" in declared
    assert "| `mode` | string | no: `fast` unless set |" in declared
    assert "| `note` | string | no |" in declared
    assert "| `till-token` | a secret | yes |" in declared
    assert "| `spare-token` | a secret | no |" in declared


def test_a_sign_ins_settings_are_needed_by_the_way_chosen(site: Path):
    page = (site / "docs/reference/connectors/http.md").read_text(encoding="utf-8")
    assert "| `api-key` | a secret | when the way it signs in needs it |" in page
    assert "| `client_auth` | `basic`, `body` | no: `basic` unless set |" in page


# --- the site ----------------------------------------------------------------------------------------


def test_each_connector_and_template_has_a_page_from_its_readme(site: Path):
    postgres = (site / "docs/reference/connectors/postgres.md").read_text(encoding="utf-8")
    assert postgres.startswith("# fcon-connector-postgres\n")
    assert "| `upsert` | Writes rows into a table by its key" in postgres
    template = (site / "docs/reference/templates/table-to-warehouse.md").read_text(encoding="utf-8")
    assert "\n## Table to warehouse\n" in template
    for kind, of in (("connectors", "fcon-connector-"), ("templates", "fcon-template-")):
        packages = {each.name.removeprefix(of) for each in (docs_site.ROOT / "packages" / kind).iterdir()}
        assert {page.stem for page in (site / "docs/reference" / kind).glob("*.md")} == packages


def test_the_menu_lists_every_page_once(site: Path):
    menu = json.loads((site / "mkdocs.yml").read_text(encoding="utf-8").partition("\nnav: ")[2])
    listed = re.findall(r'"([^"]+\.md)"', json.dumps(menu))
    assert sorted(listed) == sorted(page.relative_to(site / "docs").as_posix() for page in site.rglob("*.md"))
    assert menu[:2] == [{"Home": "index.md"}, {"Getting started": "getting-started.md"}]


def test_a_site_written_before_is_replaced(tmp_path: Path):
    docs_site.write_site(docs_site.ROOT, tmp_path)
    (tmp_path / "docs" / "old.md").touch()
    docs_site.write_site(docs_site.ROOT, tmp_path)
    assert not (tmp_path / "docs" / "old.md").exists()


def test_a_folder_with_something_else_in_it_is_left_alone(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    (tmp_path / "mkdocs.yml").touch()  # as in docs/site, the site's own settings
    assert docs_site.main([str(tmp_path)]) == 2
    assert "has something else in it" in capsys.readouterr().err
    assert (tmp_path / "mkdocs.yml").exists()
