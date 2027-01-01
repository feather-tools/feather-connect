"""Tests of `scripts/compare_schemas.py [commit]` (issue #266; ADR 0068).

The databases are real ones, made on the test server and dropped; the commit compared with is one of a git
repository of the test's own, since CI's test jobs fetch no history.
"""

import subprocess
from pathlib import Path

import psycopg
import pytest

import compare_schemas
from check_migrations import FOLDER
from fcon_server.store.migrate import MIGRATIONS, STARTING_SCHEMA

SCHEMA = """
CREATE SCHEMA fcon;
CREATE TABLE fcon.shop (id int PRIMARY KEY, name text NOT NULL DEFAULT 'till', note text);
CREATE INDEX shop_name ON fcon.shop (name);
CREATE SEQUENCE fcon.ticket;
CREATE FUNCTION fcon.refuse() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN RETURN NULL; END; $$;
CREATE TRIGGER shop_refuse BEFORE DELETE ON fcon.shop FOR EACH ROW EXECUTE FUNCTION fcon.refuse();
CREATE TABLE fcon.sale (at date NOT NULL) PARTITION BY RANGE (at);
INSERT INTO fcon.shop (id, note) VALUES (1, '');
"""


@pytest.fixture
def listed(empty_database_url: str) -> dict[str, str]:
    """What a small schema is listed as."""
    with psycopg.connect(empty_database_url) as connection:
        connection.execute(SCHEMA.encode())
    return compare_schemas.listing(empty_database_url)


@pytest.mark.database
@pytest.mark.parametrize(
    ("change", "name"),
    [
        ("DROP TABLE fcon.sale", "table sale"),
        ("ALTER TABLE fcon.shop SET (fillfactor = 50)", "table shop"),
        ("ALTER TABLE fcon.shop DROP COLUMN note", "column shop.note"),
        ("ALTER TABLE fcon.shop ALTER COLUMN note TYPE varchar(9)", "column shop.note"),
        ('ALTER TABLE fcon.shop ALTER COLUMN note TYPE text COLLATE "C"', "column shop.note"),
        ("ALTER TABLE fcon.shop ALTER COLUMN note SET NOT NULL", "column shop.note"),
        ("ALTER TABLE fcon.shop ALTER COLUMN note SET DEFAULT 'x'", "column shop.note"),
        ("ALTER TABLE fcon.shop ALTER COLUMN note SET STORAGE EXTERNAL", "column shop.note"),
        ("ALTER TABLE fcon.shop ADD CONSTRAINT shop_id CHECK (id > 0)", "constraint shop.shop_id"),
        ("DROP INDEX fcon.shop_name", "index shop_name"),
        ("DROP TRIGGER shop_refuse ON fcon.shop", "trigger shop.shop_refuse"),
        ("ALTER TABLE fcon.shop DISABLE TRIGGER shop_refuse", "trigger shop.shop_refuse"),
        ("ALTER FUNCTION fcon.refuse() SECURITY DEFINER", "function fcon.refuse()"),
        ("ALTER SEQUENCE fcon.ticket INCREMENT 2", "sequence ticket"),
        ("UPDATE fcon.shop SET name = 'kiosk'", "rows of shop"),
    ],
)
def test_each_kind_of_change_is_a_difference(empty_database_url: str, listed: dict[str, str], change: str, name: str):
    with psycopg.connect(empty_database_url) as connection:
        connection.execute(change.encode())

    changed = compare_schemas.listing(empty_database_url)

    assert name in " ".join(compare_schemas.differences(listed, changed, {}))


def test_the_order_of_columns_and_the_days_of_a_split_table_are_no_difference():
    assert (
        compare_schemas.differences(
            {"column a.x": "int", "column a.y": "int"}, {"column a.y": "int", "column a.x": "int"}, {}
        )
        == []
    )


def test_a_change_on_purpose_is_no_difference_while_it_is_as_it_says():
    before, after = {"column a.x": "int", "column a.y": "int"}, {"column a.y": "bigint"}
    on_purpose = {"column a.x": (None, "unused"), "column a.y": ("bigint", "it grew")}

    assert compare_schemas.differences(before, after, on_purpose) == []


def test_a_change_on_purpose_that_makes_something_else_is_a_difference():
    found = compare_schemas.differences(
        {"column a.x": "int"}, {"column a.x": "text"}, {"column a.x": ("bigint", "it grew")}
    )

    assert found == ["column a.x differs.\n  expected: bigint\n  the starting schema makes: text"]


def test_a_name_on_purpose_that_does_not_differ_is_said():
    found = compare_schemas.differences({"column a.x": "int"}, {"column a.x": "int"}, {"column a.x": (None, "unused")})

    assert found == ["column a.x is in ON_PURPOSE, but it doesn't differ. Take it out."]


# -- the command -------------------------------------------------------------------


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A repository whose branch `base` holds one migration: the starting schema, under the name of an earlier one."""
    folder = tmp_path / FOLDER
    folder.mkdir(parents=True)
    (folder / "20261121T1530Z_first_tables.sql").write_bytes((MIGRATIONS / STARTING_SCHEMA).read_bytes())
    for command in (
        ["init", "-q", "-b", "base"],
        ["add", "."],
        ["-c", "user.name=test", "-c", "user.email=test@example.com", "commit", "-q", "-m", "first"],
    ):
        subprocess.run(["git", "-C", str(tmp_path), *command], check=True, capture_output=True)  # noqa: S607
    return tmp_path


@pytest.mark.database
def test_a_starting_schema_that_makes_the_same_passes(repo: Path, capsys: pytest.CaptureFixture[str]):
    code = compare_schemas.main(["base"], root=repo, on_purpose={})

    assert (code, capsys.readouterr().out.startswith("the same: ")) == (0, True)


@pytest.mark.database
def test_a_starting_schema_that_makes_another_fails(repo: Path, capsys: pytest.CaptureFixture[str]):
    code = compare_schemas.main(["base"], root=repo, on_purpose={"table tenant": (None, "gone")})

    assert (code, "table tenant is in ON_PURPOSE" in capsys.readouterr().err) == (1, True)


def test_a_commit_git_cannot_read_fails_and_says_how_to_fetch_it(repo: Path, capsys: pytest.CaptureFixture[str]):
    code = compare_schemas.main(["nowhere"], root=repo, server_url=lambda: "postgresql://nobody@127.0.0.1:9/x")

    assert (code, "Fetch it first" in capsys.readouterr().err) == (1, True)


def test_no_database_address_fails_and_says_so(repo: Path, capsys: pytest.CaptureFixture[str]):
    code = compare_schemas.main(["base"], root=repo, server_url=lambda: None)

    assert (code, "FCON_DATABASE_URL is not set" in capsys.readouterr().err) == (1, True)
