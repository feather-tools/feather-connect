"""Tests of `fcon registry indexes add | remove | list` and `fcon registry limits` (package-registry, design decision 6).

An administrator runs them on the server's machine, like `fcon tokens`: on the database the
settings name, as `system:fcon-registry`. An index's password is asked on a terminal (as `fcon
users add` asks one, tested there), else read as one line of stdin, sealed and never shown; every
refusal goes through the error helper, exit code 2. The first tests fake the registry's service,
so what the command says is checked without a database; the marked ones run on a database of
their own.
"""

import io
from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest

from fcon_cli import registry
from fcon_cli.main import main
from fcon_server.registry.administration import (
    IndexAddressNotAllowedError,
    IndexListedAlreadyError,
    LimitsChange,
    ListedIndex,
    NewIndex,
    NoKeyForPasswordError,
    NoSuchIndexError,
)
from fcon_server.registry.limits import DEFAULTS, Limits
from fcon_server.store.clock import SystemClock
from fcon_server.store.migrate import upgrade
from fcon_server.users.rights import Caller

ENCRYPTION_KEY = "Y2xpLXRlc3Qta2V5LWZvci10aGUtY29ubmVjdGlvbnM="  # a Fernet key
INDEX = "https://packages.example.com/simple/"


def run(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], *argv: str, stdin: io.StringIO | None = None
) -> tuple[int, str, str]:
    monkeypatch.setattr("sys.stdin", stdin or io.StringIO(""))
    code = main(["registry", *argv])
    captured = capsys.readouterr()
    return code, captured.out, captured.err


class FakeRegistry:
    """The registry's administration service, recording each call and answering as told."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, object]] = []
        self.listed: list[ListedIndex] = []
        self.limits = DEFAULTS
        self.refusal: Exception | None = None

    def _called(self, name: str, caller: Caller, argument: object) -> None:
        self.calls.append((name, argument))
        assert caller.context.actor == "system:fcon-registry"
        if self.refusal is not None:
            raise self.refusal

    def add_index(self, _store: object, caller: Caller, new: NewIndex, key: object) -> ListedIndex:
        self._called("add", caller, (new, key is not None))
        return ListedIndex(new.url, new.username, new.password is not None)

    def remove_index(self, _store: object, caller: Caller, url: str) -> None:
        self._called("remove", caller, url)

    def list_indexes(self, _store: object, caller: Caller) -> list[ListedIndex]:
        self._called("list", caller, None)
        return self.listed

    def show_limits(self, _store: object, caller: Caller) -> Limits:
        self._called("show limits", caller, None)
        return self.limits

    def set_limits(self, _store: object, caller: Caller, change: LimitsChange) -> Limits:
        self._called("set limits", caller, change)
        return self.limits


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> FakeRegistry:
    """The registry's service faked in the command's module; a database address that is never reached."""
    service = FakeRegistry()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FCON_DATABASE_URL", "postgresql://fcon@127.0.0.1:1/never-reached")
    monkeypatch.delenv("FCON_ENCRYPTION_KEY", raising=False)

    def open_store(_settings: object) -> object:
        return object()

    monkeypatch.setattr(registry, "open_store", open_store)
    for name in ("add_index", "remove_index", "list_indexes", "show_limits", "set_limits"):
        monkeypatch.setattr(registry, name, getattr(service, name))
    return service


# -- indexes ------------------------------------------------------------------------


def test_add_lists_the_index_and_says_so(
    fake: FakeRegistry, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    code, out, _ = run(monkeypatch, capsys, "indexes", "add", INDEX)

    assert (code, out.splitlines(), fake.calls) == (
        0,
        [
            f"added the package index {INDEX}.",
            "Libraries are fetched from the listed indexes only, in order: list https://pypi.org/simple/ too to keep it.",
        ],
        [("add", (NewIndex(INDEX), False))],
    )


def test_add_reads_the_password_as_one_line_of_stdin(
    fake: FakeRegistry, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    monkeypatch.setenv("FCON_ENCRYPTION_KEY", ENCRYPTION_KEY)

    code, out, _ = run(
        monkeypatch, capsys, "indexes", "add", INDEX, "--username", "ci-reader", "--password",
        stdin=io.StringIO("an-index-password\n"),
    )  # fmt: skip

    assert (code, fake.calls, "an-index-password" in out) == (
        0,
        [("add", (NewIndex(INDEX, "ci-reader", "an-index-password"), True))],
        False,
    )
    assert out.splitlines()[0] == f"added the package index {INDEX}, with the username ci-reader and a password."


def test_add_without_a_password_given_is_refused(
    fake: FakeRegistry, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    code, _, err = run(monkeypatch, capsys, "indexes", "add", INDEX, "--password")

    assert (code, err.splitlines()[0], fake.calls) == (2, "error: no password was given.", [])


@pytest.mark.parametrize(
    ("refusal", "said"),
    [
        (
            IndexAddressNotAllowedError("is not over HTTPS"),
            [
                "error: the package index's address is not over HTTPS.",
                (
                    "  Give the address of the index's simple API, over https, such as https://pypi.org/simple/; "
                    "its username and password with --username and --password."
                ),
            ],
        ),
        (
            IndexListedAlreadyError(INDEX),
            [
                f"error: the package index {INDEX} is listed already.",
                (
                    "  See the list: fcon registry indexes list. To change its username or password, remove it, "
                    "then add it again."
                ),
            ],
        ),
        (
            NoKeyForPasswordError(INDEX),
            [
                f"error: the password of the package index {INDEX} needs FCON_ENCRYPTION_KEY, which is not set.",
                "  Set FCON_ENCRYPTION_KEY as the server has it, then add the index again.",
            ],
        ),
    ],
    ids=["address", "listed-already", "no-key"],
)
def test_a_refused_add_says_what_to_do(
    fake: FakeRegistry,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    refusal: Exception,
    said: list[str],
):
    fake.refusal = refusal

    code, _, err = run(monkeypatch, capsys, "indexes", "add", INDEX)

    assert (code, err.splitlines()) == (2, said)


def test_remove_takes_the_index_off_the_list(
    fake: FakeRegistry, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    code, out, _ = run(monkeypatch, capsys, "indexes", "remove", INDEX)

    assert (code, out, fake.calls) == (0, f"removed the package index {INDEX}.\n", [("remove", INDEX)])


def test_removing_an_address_no_index_can_have_says_why_never_echoing_it(
    fake: FakeRegistry, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    fake.refusal = IndexAddressNotAllowedError("holds a username or password: give them as the index's own")

    code, _, err = run(monkeypatch, capsys, "indexes", "remove", "https://ci:hunter2@packages.example.com/simple/")

    assert (code, "hunter2" in err) == (2, False)
    assert err.startswith("error: the package index's address holds a username or password")


def test_removing_an_index_not_listed_is_refused(
    fake: FakeRegistry, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    fake.refusal = NoSuchIndexError(INDEX)

    code, _, err = run(monkeypatch, capsys, "indexes", "remove", INDEX)

    assert (code, err.splitlines()) == (
        2,
        [f"error: no package index {INDEX} is listed.", "  See the list: fcon registry indexes list"],
    )


def test_the_list_shows_whether_a_password_is_set_never_the_password(
    fake: FakeRegistry, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    fake.listed = [ListedIndex(INDEX, "ci-reader", True), ListedIndex("https://pypi.org/simple/", None, False)]

    code, out, _ = run(monkeypatch, capsys, "indexes", "list")

    assert (code, out.splitlines()) == (
        0,
        [
            "ADDRESS                               USERNAME   PASSWORD",
            "https://packages.example.com/simple/  ci-reader  set",
            "https://pypi.org/simple/              -          not set",
        ],
    )


def test_an_empty_list_says_pypi_is_used(
    fake: FakeRegistry, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    code, out, _ = run(monkeypatch, capsys, "indexes", "list")

    assert (code, out) == (
        0,
        "no package indexes are listed: libraries are fetched from PyPI's, https://pypi.org/simple/.\n",
    )


# -- limits ----------------------------------------------------------------------


LIMITS_SHOWN = [
    "LIMIT                                 NOW     CHANGE WITH",
    "a package file's size                 500 MB  --file-mb",
    "the registry's quota                  10 GB   --quota-gb",
    "publishes an hour, per token or user  20      --publishes-per-hour",
]


def test_limits_with_no_option_shows_them(
    fake: FakeRegistry, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    code, out, _ = run(monkeypatch, capsys, "limits")

    assert (code, out.splitlines(), fake.calls) == (0, LIMITS_SHOWN, [("show limits", None)])


def test_limits_sets_those_given_in_bytes_and_shows_them(
    fake: FakeRegistry, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    fake.limits = Limits(file_bytes=1_500_000_000, quota_bytes=50_000_000_000, publishes_per_hour=20)

    code, out, _ = run(monkeypatch, capsys, "limits", "--file-mb", "1500", "--quota-gb", "50")

    assert (code, fake.calls) == (0, [("set limits", LimitsChange(1_500_000_000, 50_000_000_000, None))])
    assert out.splitlines()[:3] == [
        "set the registry's limits.",
        "LIMIT                                 NOW     CHANGE WITH",
        "a package file's size                 1.5 GB  --file-mb",
    ]


def test_limits_sets_the_publishes_an_hour(
    fake: FakeRegistry, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    run(monkeypatch, capsys, "limits", "--publishes-per-hour", "40")

    assert fake.calls == [("set limits", LimitsChange(publishes_per_hour=40))]


@pytest.mark.parametrize("value", ["0", "-1", "1000001", "ten"])
def test_a_limit_not_a_whole_number_from_1_to_a_million_is_refused(
    fake: FakeRegistry, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], value: str
):
    code, _, err = run(monkeypatch, capsys, "limits", "--file-mb", value)

    assert (code, "not a whole number from 1 to 1000000" in err, fake.calls) == (2, True, [])


# -- on a database ----------------------------------------------------------------


@pytest.fixture
def database(empty_database_url: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[str]:
    """An upgraded database of the test's own, named by FCON_DATABASE_URL, with the secrets key; no .env."""
    upgrade(empty_database_url, SystemClock())
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FCON_DATABASE_URL", empty_database_url)
    monkeypatch.setenv("FCON_ENCRYPTION_KEY", ENCRYPTION_KEY)
    yield empty_database_url


@pytest.mark.database
def test_an_index_added_with_a_password_is_listed_with_it_set(
    database: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    run(
        monkeypatch, capsys, "indexes", "add", INDEX, "--username", "ci-reader", "--password",
        stdin=io.StringIO("an-index-password\n"),
    )  # fmt: skip

    code, out, _ = run(monkeypatch, capsys, "indexes", "list")

    assert (code, out.splitlines()[1].split()) == (0, [INDEX, "ci-reader", "set"])


@pytest.mark.database
def test_the_index_is_added_by_the_registry_command(
    database: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    run(monkeypatch, capsys, "indexes", "add", INDEX)

    with psycopg.connect(database) as connection:
        added = connection.execute("SELECT tenant_id, created_by, url FROM fcon.package_index").fetchall()
    assert added == [("default", "system:fcon-registry", INDEX)]


@pytest.mark.database
def test_an_index_removed_is_off_the_list(
    database: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    run(monkeypatch, capsys, "indexes", "add", INDEX)

    code, _, _ = run(monkeypatch, capsys, "indexes", "remove", INDEX)

    assert (code, run(monkeypatch, capsys, "indexes", "list")[1].startswith("no package indexes are listed")) == (
        0,
        True,
    )


@pytest.mark.database
def test_an_index_listed_twice_is_refused(
    database: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    run(monkeypatch, capsys, "indexes", "add", INDEX)

    code, _, err = run(monkeypatch, capsys, "indexes", "add", INDEX)

    assert (code, err.splitlines()[0]) == (2, f"error: the package index {INDEX} is listed already.")


@pytest.mark.database
def test_limits_set_are_shown_after(database: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]):
    run(monkeypatch, capsys, "limits", "--publishes-per-hour", "40")

    code, out, _ = run(monkeypatch, capsys, "limits")

    assert (code, out.splitlines()[1:]) == (
        0,
        [
            "a package file's size                 500 MB  --file-mb",
            "the registry's quota                  10 GB   --quota-gb",
            "publishes an hour, per token or user  40      --publishes-per-hour",
        ],
    )
